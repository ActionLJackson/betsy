#!/usr/bin/env python3
"""
Betsy Parquet Data Lake Builder & DuckDB Query Engine
----------------------------------------------------
Ingests all cached SharpAPI JSON.GZ betting split lifecycle histories
from cache_sharpapi/, maps them to PostgreSQL sports.data game IDs,
and writes structured, partitioned Parquet datasets:
    data_lake/splits/{sport}/{year}/{game_id}.parquet

Allows blazing fast analytical querying via DuckDB directly over the parquet files.

Usage:
    python3 build_splits_data_lake.py --build
    python3 build_splits_data_lake.py --query "SELECT sport, count(*) FROM 'data_lake/splits/**/*.parquet' GROUP BY sport"
"""

import os
import sys
import glob
import gzip
import json
import re
import argparse
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
import duckdb
import psycopg2

from backfill_sharpapi_splits import (
    MLB_CODE_TO_NICK,
    MLB_CODE_TO_NAME,
    clean_team_name,
    get_db_connection,
    to_percentage_int
)

DEFAULT_CACHE_DIR = "cache_sharpapi"
DEFAULT_LAKE_DIR = "data_lake/splits"


def parse_timestamp(ts_val):
    """Safely parse float epoch timestamp or ISO 8601 string to datetime."""
    if ts_val is None:
        return None
    if isinstance(ts_val, (int, float)):
        try:
            return dt.datetime.fromtimestamp(ts_val, tz=dt.timezone.utc)
        except Exception:
            return None
    if isinstance(ts_val, str):
        try:
            return dt.datetime.fromisoformat(ts_val)
        except Exception:
            return None
    return None


def match_event_to_db_game(cur, event_id, game_date_str, away_raw, home_raw, sport_str):
    """
    Find corresponding game_id in PostgreSQL sports.data.
    First tries direct sharpapi_id match, then falls back to date and team names.
    """
    if event_id and cur:
        base_eid = re.sub(r"_b\d+$", "", event_id)
        cur.execute("""
            SELECT id, date FROM sports.data
            WHERE (sharpapi_id = %s OR sharpapi_id LIKE %s OR sharpapi_id = %s)
              AND date::date = %s::date
            ORDER BY CASE WHEN sharpapi_id = %s THEN 0 ELSE 1 END, id ASC
            LIMIT 1;
        """, (event_id, f"{base_eid}%", base_eid, game_date_str, event_id))
        row = cur.fetchone()
        if row:
            return row[0], row[1]

    norm_sport = sport_str.upper()
    if cur:
        cur.execute(
            "SELECT id, sport, date, away_team, home_team FROM sports.data WHERE date::date = %s::date",
            (game_date_str,)
        )
        rows = cur.fetchall()
        if not rows:
            return None, None

        # Try matching
        for r in rows:
            gid, r_sport, r_date, r_away, r_home = r
            if norm_sport == "MLB":
                a_nick = MLB_CODE_TO_NICK.get(r_away, "")
                h_nick = MLB_CODE_TO_NICK.get(r_home, "")
                if (away_raw in (a_nick, h_nick)) and (home_raw in (a_nick, h_nick)):
                    return gid, r_date
            else:
                c_a = re.sub(r"[^a-z0-9]", "", clean_team_name(r_away).lower())
                c_h = re.sub(r"[^a-z0-9]", "", clean_team_name(r_home).lower())
                if (away_raw in c_a or c_a in away_raw or away_raw in c_h or c_h in away_raw) and \
                   (home_raw in c_a or c_a in home_raw or home_raw in c_h or c_h in home_raw):
                    return gid, r_date

    return None, None


def extract_metadata_from_eid(eid):
    """Extract sport, t1, t2, and date from SharpAPI event ID."""
    m = re.match(r"^([a-z0-9]+)_([a-z0-9]+)_([a-z0-9]+)_(\d{4}-\d{2}-\d{2})", eid)
    if m:
        sport, t1, t2, d_str = m.groups()
        return sport.upper(), t1, t2, d_str
    return "UNKNOWN", "", "", ""


def process_cache_file(filepath, cur=None, target_gid=None, target_game_datetime=None):
    """
    Reads a single .json.gz cache file, matches to DB, and returns flat DataFrame.
    If target_gid is provided, uses it directly instead of heuristic re-matching.
    """
    try:
        with gzip.open(filepath, "rt", encoding="utf-8") as f:
            payload = json.load(f)
    except Exception as e:
        print(f"⚠️ Error reading {filepath}: {e}")
        return None, None, None, None

    eid = payload.get("event_id") or ""
    records = payload.get("data") or []
    if not records or not eid:
        return None, None, None, None

    sport_code, t1, t2, date_str = extract_metadata_from_eid(eid)

    if target_gid is not None:
        gid = target_gid
        game_datetime = target_game_datetime
        if game_datetime is None:
            try:
                game_datetime = dt.datetime.strptime(date_str, "%Y-%m-%d")
            except Exception:
                game_datetime = dt.datetime.now()
    else:
        gid, game_datetime = match_event_to_db_game(cur, eid, date_str, t1, t2, sport_code)

    # If no match found in DB, generate synthetic/fallback ID using date and teams
    if not gid:
        gid = abs(hash(eid)) % 10000000
        game_datetime = dt.datetime.strptime(date_str, "%Y-%m-%d")

    year = game_datetime.year

    flat_records = []
    for r in records:
        ts = parse_timestamp(r.get("ts") or r.get("timestamp"))
        book = (r.get("book") or r.get("sportsbook") or "").lower().strip()

        sp = r.get("spread") or {}
        tot = r.get("total") or {}
        ml = r.get("moneyline") or {}

        # Spread metrics
        sp_bets = sp.get("bets_pct") or {}
        sp_handle = sp.get("handle_pct") or {}
        sp_line_home = sp.get("home_line") or sp.get("line")
        sp_line_away = sp.get("away_line")

        # Total metrics
        tot_bets = tot.get("bets_pct") or {}
        tot_handle = tot.get("handle_pct") or {}
        tot_line = tot.get("line")

        # Moneyline metrics
        ml_bets = ml.get("bets_pct") or {}
        ml_handle = ml.get("handle_pct") or {}
        ml_odds_home = ml.get("home_odds") or ml.get("home_line")
        ml_odds_away = ml.get("away_odds") or ml.get("away_line")

        flat_records.append({
            "game_id": int(gid),
            "event_id": eid,
            "sport": sport_code,
            "year": int(year),
            "game_date": game_datetime,
            "timestamp": ts,
            "book": book,
            "sp_line_home": float(sp_line_home) if sp_line_home is not None else None,
            "sp_line_away": float(sp_line_away) if sp_line_away is not None else None,
            "sp_bets_away": float(sp_bets.get("away")) if isinstance(sp_bets, dict) and sp_bets.get("away") is not None else None,
            "sp_bets_home": float(sp_bets.get("home")) if isinstance(sp_bets, dict) and sp_bets.get("home") is not None else None,
            "sp_handle_away": float(sp_handle.get("away")) if isinstance(sp_handle, dict) and sp_handle.get("away") is not None else None,
            "sp_handle_home": float(sp_handle.get("home")) if isinstance(sp_handle, dict) and sp_handle.get("home") is not None else None,
            "tot_line": float(tot_line) if tot_line is not None else None,
            "tot_bets_over": float(tot_bets.get("over")) if isinstance(tot_bets, dict) and tot_bets.get("over") is not None else None,
            "tot_bets_under": float(tot_bets.get("under")) if isinstance(tot_bets, dict) and tot_bets.get("under") is not None else None,
            "tot_handle_over": float(tot_handle.get("over")) if isinstance(tot_handle, dict) and tot_handle.get("over") is not None else None,
            "tot_handle_under": float(tot_handle.get("under")) if isinstance(tot_handle, dict) and tot_handle.get("under") is not None else None,
            "ml_odds_home": float(ml_odds_home) if ml_odds_home is not None else None,
            "ml_odds_away": float(ml_odds_away) if ml_odds_away is not None else None,
            "ml_bets_away": float(ml_bets.get("away")) if isinstance(ml_bets, dict) and ml_bets.get("away") is not None else None,
            "ml_bets_home": float(ml_bets.get("home")) if isinstance(ml_bets, dict) and ml_bets.get("home") is not None else None,
            "ml_handle_away": float(ml_handle.get("away")) if isinstance(ml_handle, dict) and ml_handle.get("away") is not None else None,
            "ml_handle_home": float(ml_handle.get("home")) if isinstance(ml_handle, dict) and ml_handle.get("home") is not None else None,
        })

    if not flat_records:
        return None, None, None, None

    df = pd.DataFrame(flat_records)
    # Sort chronologically
    df = df.sort_values(by=["timestamp", "book"]).reset_index(drop=True)
    return df, sport_code, year, gid


def build_data_lake(cache_dir=DEFAULT_CACHE_DIR, lake_dir=DEFAULT_LAKE_DIR):
    """
    Main ingestion pipeline:
    Parses all cached json.gz files into data_lake/splits/{sport}/{year}/{game_id}.parquet.
    """
    cache_path = Path(cache_dir)
    target_lake = Path(lake_dir)
    target_lake.mkdir(parents=True, exist_ok=True)

    files = sorted(list(cache_path.glob("splits_history_*.json.gz")))
    print(f"📦 Scanning {len(files)} cached history files from {cache_path}...")

    conn = get_db_connection()
    cur = conn.cursor()

    lake_files_written = 0
    total_snapshots_written = 0

    for f in files:
        df, sport, year, gid = process_cache_file(f, cur)
        if df is None or df.empty:
            continue

        sport_dir = target_lake / sport.lower() / str(year)
        sport_dir.mkdir(parents=True, exist_ok=True)
        parquet_file = sport_dir / f"{gid}.parquet"

        # Write to Parquet using DuckDB or PyArrow
        df.to_parquet(parquet_file, engine="pyarrow", index=False, compression="snappy")
        lake_files_written += 1
        total_snapshots_written += len(df)
        print(f"  ✅ Written {parquet_file} ({len(df)} snapshots for Game #{gid} [{sport}])")

    cur.close()
    conn.close()

    print("\n" + "=" * 60)
    print("Parquet Data Lake Build Complete:")
    print(f"  • Parquet Partitions Written : {lake_files_written}")
    print(f"  • Total Snapshots Lake-Stored: {total_snapshots_written}")
    print(f"  • Location                   : {target_lake.resolve()}")
    print("=" * 60)


def execute_lake_query(query_sql):
    """Run an arbitrary SQL query over the Parquet Lake via DuckDB."""
    con = duckdb.connect()
    try:
        res = con.sql(query_sql).df()
        print(res.to_string())
        return res
    except Exception as e:
        print(f"❌ DuckDB Error: {e}")
        return None


def main():
    parser = argparse.ArgumentParser(description="Betsy Parquet Data Lake Builder & DuckDB Engine")
    parser.add_argument("--build", action="store_true", help="Build/rebuild parquet lake from cache")
    parser.add_argument("--cache-dir", type=str, default=DEFAULT_CACHE_DIR, help="Path to cache directory")
    parser.add_argument("--lake-dir", type=str, default=DEFAULT_LAKE_DIR, help="Path to data lake directory")
    parser.add_argument("--query", type=str, default=None, help="Execute SQL query with DuckDB")

    args = parser.parse_args()

    if args.query:
        execute_lake_query(args.query)
    elif args.build:
        build_data_lake(cache_dir=args.cache_dir, lake_dir=args.lake_dir)
    else:
        # Default action is build
        build_data_lake(cache_dir=args.cache_dir, lake_dir=args.lake_dir)


if __name__ == "__main__":
    main()
