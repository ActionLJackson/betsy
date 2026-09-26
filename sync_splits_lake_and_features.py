#!/usr/bin/env python3
"""
Betsy Splits Lake & Feature Synchronizer
----------------------------------------
Automates the end-to-end lifecycle for games that have a SharpAPI event ID:
1. Finds games in `sports.data` where `sharpapi_id IS NOT NULL` and `date <= CURRENT_TIMESTAMP`
   (or `is_final = True`).
2. Calls `/splits/history?event_id={sharpapi_id}` to download and cache complete time-series snapshots
   into `cache_sharpapi/splits_history_{safe_eid}.json.gz`.
3. Converts snapshots into partitioned Parquet files in the Data Lake:
   `data_lake/splits/{sport}/{year}/{game_id}.parquet`.
4. Executes DuckDB analytical queries over the game's Parquet file to compute microstructure features:
   - Volume Proxies: total_volume, log_volume, num_bets, avg_bet_size, sport_volume_decile
   - Smart Money Velocities: 2h velocity, 30m velocity, acceleration
   - Divergence: Circa vs DraftKings / BetMGM spread & moneyline gaps
   - Continuous RLM Force Index: (Delta Line) * (Dog Tickets - 50)
   - Whale Flips & Steam Move detection
5. Batch UPSERTs features into the warm `sports.splits_features` PostgreSQL table.

Usage:
    python3 sync_splits_lake_and_features.py [--today] [--days N] [--sport SPORT] [--force]
"""

import os
import sys
import re
import time
import gzip
import json
import argparse
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
import psycopg2

from backfill_sharpapi_splits import (
    load_api_key,
    get_db_connection,
    cache_json_gz,
    fetch_closing_splits_for_eid,
    to_percentage_int
)
from build_splits_data_lake import process_cache_file
from compute_splits_features import (
    create_feature_table_if_not_exists,
    compute_features_from_lake,
    enrich_with_db_volume,
    upsert_splits_features
)

API_BASE_URL = "https://api.sharpapi.io/api/v1"
NY_TZ = ZoneInfo("America/New_York")
DEFAULT_CACHE_DIR = "cache_sharpapi"
DEFAULT_LAKE_DIR = "data_lake/splits"


def sync_games_to_lake_and_features(target_date=None, lookback_days=7, sport_filter=None, force=False):
    """
    Main synchronization pipeline.
    Finds games with sharpapi_id, fetches history, builds parquet lake, and upserts warm features.
    """
    api_key = load_api_key()
    if not api_key:
        print("❌ Error: SHARP_API_KEY could not be loaded from environment or .env.local.")
        sys.exit(1)

    cache_dir = Path(DEFAULT_CACHE_DIR)
    lake_dir = Path(DEFAULT_LAKE_DIR)
    cache_dir.mkdir(parents=True, exist_ok=True)
    lake_dir.mkdir(parents=True, exist_ok=True)

    conn = get_db_connection()
    create_feature_table_if_not_exists(conn)
    cur = conn.cursor()

    where_clauses = [
        "d.sharpapi_id IS NOT NULL",
        "UPPER(d.sport) IN ('MLB', 'CFB', 'NCAAF', 'NFL', 'WNBA', 'NBA', 'NHL', 'UFC')",
        "(d.tickets_dk IS NOT NULL OR d.cash_dk IS NOT NULL OR d.tickets_circa IS NOT NULL OR d.cash_circa IS NOT NULL OR d.tickets_mgm IS NOT NULL OR d.cash_mgm IS NOT NULL)",
        "(d.is_final IS TRUE OR d.status IN ('inprogress', 'halftime', 'finished', 'closed') OR d.date <= CURRENT_TIMESTAMP + INTERVAL '120 minutes')"
    ]
    params = []

    if target_date:
        where_clauses.append("d.date::date = %s::date")
        params.append(target_date)
    elif lookback_days:
        where_clauses.append("d.date >= CURRENT_DATE - INTERVAL '%s days'")
        params.append(int(lookback_days))

    if sport_filter:
        where_clauses.append("(UPPER(d.sport) = %s OR LEFT(UPPER(d.sport), 3) = LEFT(%s, 3))")
        params.extend([sport_filter.upper(), sport_filter.upper()])

    if not force:
        # Exclude games that already have up-to-date features
        where_clauses.append("""
            d.id NOT IN (
                SELECT game_id FROM sports.splits_features
                WHERE updated_at >= CURRENT_TIMESTAMP - INTERVAL '12 hours'
            )
        """)

    query = f"""
        SELECT d.id, d.sport, d.date, d.away_team, d.home_team, d.sharpapi_id
        FROM sports.data d
        WHERE {' AND '.join(where_clauses)}
        ORDER BY d.date DESC, d.id DESC;
    """

    cur.execute(query, params)
    games = cur.fetchall()
    print(f"🔍 Found {len(games)} candidate games with SharpAPI ID & splits ready for lake/feature sync.")

    if not games:
        print("All candidate games are already up-to-date in sports.splits_features.")
        cur.close()
        conn.close()
        return

    headers = {"X-API-Key": api_key}
    synced_count = 0

    def query_eid_history(target_eid):
        """Fetch history snapshots for a target event ID with rate limit protection and cursor pagination."""
        records = []
        cur_cursor = None
        for _ in range(15):
            q_params = {"event_id": target_eid, "limit": 100}
            if cur_cursor:
                q_params["cursor"] = cur_cursor
            try:
                resp = requests.get(f"{API_BASE_URL}/splits/history", headers=headers, params=q_params, timeout=12)
                remaining = resp.headers.get("X-Ratelimit-Remaining")
                if remaining and int(remaining) < 5:
                    print(f"  ⚠️ Low SharpAPI Rate Limit remaining ({remaining}). Throttling 2s...")
                    time.sleep(2)

                if resp.status_code != 200:
                    break
                payload = resp.json()
                items = payload.get("data") or []
                if not items:
                    break
                records.extend(items)
                meta = payload.get("meta") or {}
                if meta.get("has_more") and meta.get("next_cursor"):
                    cur_cursor = meta.get("next_cursor")
                else:
                    break
            except Exception as e:
                print(f"  ⚠️ Error querying history for {target_eid}: {e}")
                break
        return records

    for g in games:
        gid, sport, game_date, away, home, eid = g
        date_str = game_date.strftime("%Y-%m-%d %I:%M %p")
        print(f"\n⚡ Processing #{gid} [{sport}] {away} @ {home} ({date_str}) | EID: {eid}...")

        safe_eid = re.sub(r"[^A-Za-z0-9_\-\.]", "_", str(eid))
        cache_file = cache_dir / f"splits_history_{safe_eid}.json.gz"

        all_records = []
        is_negative_cache = False
        if cache_file.exists():
            try:
                with gzip.open(cache_file, "rt", encoding="utf-8") as f:
                    payload = json.load(f)
                    rec_count = payload.get("record_count", 0)
                    cached_at_str = payload.get("cached_at")

                    if rec_count == 0:
                        # Negative cache entry: check TTL (12 hours)
                        if cached_at_str:
                            try:
                                cached_at_dt = dt.datetime.fromisoformat(cached_at_str)
                                if dt.datetime.now(dt.timezone.utc) - cached_at_dt < dt.timedelta(hours=12):
                                    is_negative_cache = True
                                    print(f"  📂 Negative cache hit (no history in SharpAPI within TTL). Skipping.")
                            except Exception:
                                pass
                    else:
                        all_records = payload.get("data") or []
                        print(f"  📂 Loaded {len(all_records)} snapshots from existing disk cache.")
            except Exception:
                all_records = []

        if is_negative_cache:
            continue

        if not all_records:
            # Pass 1: Query exact EID
            all_records = query_eid_history(eid)

            # Pass 2: If no records, try base EID without bookmaker suffix (_b1, _b2, etc.)
            base_eid = re.sub(r"_b\d+$", "", str(eid))
            if not all_records and base_eid != str(eid):
                print(f"  🔍 Suffix fallback: querying base event ID '{base_eid}'...")
                base_records = query_eid_history(base_eid)
                if base_records:
                    all_records = base_records
                    print(f"  ✅ Recovered {len(all_records)} snapshots using base event ID '{base_eid}'!")

            if all_records:
                payload = {
                    "event_id": eid,
                    "cached_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "record_count": len(all_records),
                    "data": all_records
                }
                cache_json_gz(str(cache_dir), f"splits_history_{safe_eid}.json.gz", payload)
                print(f"  💾 Cached {len(all_records)} history snapshots to {cache_file.name}.")
            else:
                # Write negative cache entry to avoid querying SharpAPI on every monitor cycle
                empty_payload = {
                    "event_id": eid,
                    "cached_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "record_count": 0,
                    "data": []
                }
                cache_json_gz(str(cache_dir), f"splits_history_{safe_eid}.json.gz", empty_payload)
                print(f"  ⚠️ No splits history available in SharpAPI for {eid}. Cached negative result.")

        if not all_records:
            continue

        # 2. Build / Update Parquet Lake Partition with explicit PostgreSQL game ID
        df, s_code, year, g_id = process_cache_file(
            str(cache_file), cur=cur, target_gid=gid, target_game_datetime=game_date
        )
        if df is not None and not df.empty:
            sport_dir = lake_dir / sport.lower() / str(year)
            sport_dir.mkdir(parents=True, exist_ok=True)
            parquet_file = sport_dir / f"{gid}.parquet"
            df.to_parquet(parquet_file, engine="pyarrow", index=False, compression="snappy")
            print(f"  📊 Parquet lake partition written: {parquet_file} ({len(df)} snapshots)")
            synced_count += 1

    try:
        cur.close()
    except Exception:
        pass

    # 3. Compute microstructure features directly from Data Lake & upsert to sports.splits_features
    if synced_count > 0 or force:
        print("\n📈 Computing microstructure features from Parquet Lake (DuckDB)...")
        features = compute_features_from_lake(lake_path=str(lake_dir))
        try:
            test_cur = conn.cursor()
            test_cur.execute("SELECT 1")
            test_cur.close()
        except Exception:
            conn = get_db_connection()
        enriched = enrich_with_db_volume(conn, features)
        upsert_splits_features(conn, enriched)
        print(f"🎉 Pipeline successfully synced {synced_count} games into Parquet Lake and sports.splits_features!")

    try:
        conn.close()
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description="Synchronize SharpAPI splits history into Parquet Lake & sports.splits_features")
    parser.add_argument("--today", action="store_true", help="Sync today's games")
    parser.add_argument("--date", type=str, default=None, help="Target specific date (YYYY-MM-DD)")
    parser.add_argument("--days", type=int, default=7, help="Lookback window in days (default: 7)")
    parser.add_argument("--sport", type=str, default=None, help="Filter by sport (MLB, CFB, NFL, etc.)")
    parser.add_argument("--force", action="store_true", help="Force resync even if already in sports.splits_features")

    args = parser.parse_args()

    target_date = dt.datetime.now(NY_TZ).strftime("%Y-%m-%d") if args.today else args.date
    sync_games_to_lake_and_features(
        target_date=target_date,
        lookback_days=args.days,
        sport_filter=args.sport,
        force=args.force
    )


if __name__ == "__main__":
    main()
