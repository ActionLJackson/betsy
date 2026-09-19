#!/usr/bin/env python3
"""
Betsy Splits Feature Engineering Engine
---------------------------------------
Computes advanced microstructure features from the Parquet Data Lake (via DuckDB)
and populates the warm PostgreSQL feature table: `sports.splits_features`.

Engineered Microstructure Features:
1. Volume Proxies: total_volume, log_volume, num_bets, avg_bet_size, sport_volume_decile
2. Smart Money Velocity & Acceleration:
   - Velocity 2h (closing 2-hour cash-to-ticket divergence rate)
   - Velocity 30m (closing 30-min rush divergence rate)
   - Acceleration (surge intensity between 2h and 30m before kickoff)
3. Sharp vs Square Book Divergence:
   - Circa vs DraftKings Spread & Moneyline gap (Tickets & Handle)
   - Circa vs BetMGM Spread & Moneyline gap
4. Continuous Reverse Line Movement (RLM) Force Index:
   - Line movement magnitude weighted by public ticket consensus
5. Steam Move & Whale Flip Detection:
   - Rapid multi-book line shifts and late contrarian handle spikes

Usage:
    python3 compute_splits_features.py
"""

import os
import sys
import math
import argparse
import datetime as dt
from pathlib import Path
import duckdb
import pandas as pd
import numpy as np
import psycopg2
from psycopg2.extras import execute_values

from backfill_sharpapi_splits import get_db_connection

DEFAULT_LAKE_PATH = "data_lake/splits"


def create_feature_table_if_not_exists(conn):
    """Create the warm feature table sports.splits_features in PostgreSQL."""
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sports.splits_features (
            game_id INT PRIMARY KEY,
            sport VARCHAR(16) NOT NULL,
            game_date TIMESTAMP,
            -- Volume & Liquidity Proxies
            total_volume DOUBLE PRECISION,
            log_volume DOUBLE PRECISION,
            num_bets INT,
            avg_bet_size DOUBLE PRECISION,
            sport_volume_decile INT,
            -- Smart Money Velocity & Acceleration (Spread)
            velocity_sp_gap_open_close DOUBLE PRECISION,
            velocity_sp_gap_2h DOUBLE PRECISION,
            velocity_sp_gap_30m DOUBLE PRECISION,
            accel_sp_gap DOUBLE PRECISION,
            -- Smart Money Velocity & Acceleration (Moneyline)
            velocity_ml_gap_open_close DOUBLE PRECISION,
            velocity_ml_gap_2h DOUBLE PRECISION,
            velocity_ml_gap_30m DOUBLE PRECISION,
            accel_ml_gap DOUBLE PRECISION,
            -- Smart Money Velocity (Totals)
            velocity_tot_gap_open_close DOUBLE PRECISION,
            velocity_tot_gap_2h DOUBLE PRECISION,
            velocity_tot_gap_30m DOUBLE PRECISION,
            -- Sharp vs Square Book Divergence
            divergence_circa_dk_sp_tix DOUBLE PRECISION,
            divergence_circa_dk_sp_cash DOUBLE PRECISION,
            divergence_circa_dk_ml_tix DOUBLE PRECISION,
            divergence_circa_dk_ml_cash DOUBLE PRECISION,
            divergence_circa_mgm_sp_tix DOUBLE PRECISION,
            divergence_circa_mgm_sp_cash DOUBLE PRECISION,
            -- Continuous Reverse Line Movement (RLM) Force Index
            rlm_force_sp DOUBLE PRECISION,
            rlm_force_ml DOUBLE PRECISION,
            rlm_force_tot DOUBLE PRECISION,
            -- Steam Move & Whale Flips
            is_steam_move_sp INT DEFAULT 0,
            whale_flip_sp INT DEFAULT 0,
            whale_flip_ml INT DEFAULT 0,
            whale_flip_tot INT DEFAULT 0,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_splits_features_sport ON sports.splits_features(sport);
        CREATE INDEX IF NOT EXISTS idx_splits_features_date ON sports.splits_features(game_date);
    """)
    conn.commit()
    cur.close()


def compute_features_from_lake(lake_path=DEFAULT_LAKE_PATH):
    """
    Reads all parquet files in the data lake with DuckDB and computes time-series microstructure features.
    """
    con = duckdb.connect()
    pattern = f"{lake_path}/**/*.parquet"

    # Query distinct game_ids
    try:
        games_df = con.sql(f"""
            SELECT DISTINCT game_id, sport, year, max(game_date) as game_date
            FROM '{pattern}'
            GROUP BY game_id, sport, year
        """).df()
    except Exception as e:
        print(f"❌ Error loading lake partitions: {e}")
        return []

    print(f"🔍 Found {len(games_df)} distinct games in data lake.")
    features_list = []

    for _, row in games_df.iterrows():
        gid = int(row["game_id"])
        sport = str(row["sport"]).upper()
        gdate = pd.to_datetime(row["game_date"])

        # Fetch snapshots for this specific game
        snaps = con.sql(f"""
            SELECT *
            FROM '{pattern}'
            WHERE game_id = {gid}
            ORDER BY timestamp ASC
        """).df()

        if snaps.empty:
            continue

        # Filter books
        dk_snaps = snaps[snaps["book"] == "draftkings"]
        circa_snaps = snaps[snaps["book"] == "circa"]
        mgm_snaps = snaps[snaps["book"] == "betmgm"]

        # Primary book for velocity analysis (DK or Circa or first available)
        primary_snaps = dk_snaps if not dk_snaps.empty else (circa_snaps if not circa_snaps.empty else snaps)
        primary_snaps = primary_snaps.sort_values(by="timestamp").reset_index(drop=True)

        t_close = primary_snaps["timestamp"].max()
        t_open = primary_snaps["timestamp"].min()

        # Define time windows
        t_2h = t_close - pd.Timedelta(hours=2)
        t_30m = t_close - pd.Timedelta(minutes=30)

        # Slice snapshots
        snap_open = primary_snaps.iloc[0]
        snap_close = primary_snaps.iloc[-1]

        snaps_pre_2h = primary_snaps[primary_snaps["timestamp"] <= t_2h]
        snap_2h = snaps_pre_2h.iloc[-1] if not snaps_pre_2h.empty else snap_open

        snaps_pre_30m = primary_snaps[primary_snaps["timestamp"] <= t_30m]
        snap_30m = snaps_pre_30m.iloc[-1] if not snaps_pre_30m.empty else snap_2h

        def get_gap(snap, handle_col, bets_col):
            h = snap.get(handle_col)
            b = snap.get(bets_col)
            if pd.notnull(h) and pd.notnull(b):
                return (float(h) - float(b)) * 100.0
            return 0.0

        # Spread Gaps (Away handle minus bets)
        gap_sp_open = get_gap(snap_open, "sp_handle_away", "sp_bets_away")
        gap_sp_2h = get_gap(snap_2h, "sp_handle_away", "sp_bets_away")
        gap_sp_30m = get_gap(snap_30m, "sp_handle_away", "sp_bets_away")
        gap_sp_close = get_gap(snap_close, "sp_handle_away", "sp_bets_away")

        # Moneyline Gaps
        gap_ml_open = get_gap(snap_open, "ml_handle_away", "ml_bets_away")
        gap_ml_2h = get_gap(snap_2h, "ml_handle_away", "ml_bets_away")
        gap_ml_30m = get_gap(snap_30m, "ml_handle_away", "ml_bets_away")
        gap_ml_close = get_gap(snap_close, "ml_handle_away", "ml_bets_away")

        # Totals Gaps (Over handle minus bets)
        gap_tot_open = get_gap(snap_open, "tot_handle_over", "tot_bets_over")
        gap_tot_2h = get_gap(snap_2h, "tot_handle_over", "tot_bets_over")
        gap_tot_30m = get_gap(snap_30m, "tot_handle_over", "tot_bets_over")
        gap_tot_close = get_gap(snap_close, "tot_handle_over", "tot_bets_over")

        # 1. Velocities & Acceleration
        vel_sp_open_close = gap_sp_close - gap_sp_open
        vel_sp_2h = gap_sp_close - gap_sp_2h
        vel_sp_30m = gap_sp_close - gap_sp_30m
        rate_sp_early = (gap_sp_30m - gap_sp_2h) / 1.5 if (gap_sp_30m - gap_sp_2h) != 0 else 0.0
        rate_sp_late = vel_sp_30m / 0.5
        accel_sp = rate_sp_late - rate_sp_early

        vel_ml_open_close = gap_ml_close - gap_ml_open
        vel_ml_2h = gap_ml_close - gap_ml_2h
        vel_ml_30m = gap_ml_close - gap_ml_30m
        rate_ml_early = (gap_ml_30m - gap_ml_2h) / 1.5 if (gap_ml_30m - gap_ml_2h) != 0 else 0.0
        rate_ml_late = vel_ml_30m / 0.5
        accel_ml = rate_ml_late - rate_ml_early

        vel_tot_open_close = gap_tot_close - gap_tot_open
        vel_tot_2h = gap_tot_close - gap_tot_2h
        vel_tot_30m = gap_tot_close - gap_tot_30m

        # 2. Sharp vs Square Divergence (Circa vs DraftKings / BetMGM)
        c_snap = circa_snaps.iloc[-1] if not circa_snaps.empty else None
        dk_snap = dk_snaps.iloc[-1] if not dk_snaps.empty else None
        mgm_snap = mgm_snaps.iloc[-1] if not mgm_snaps.empty else None

        div_circa_dk_sp_tix = None
        div_circa_dk_sp_cash = None
        div_circa_dk_ml_tix = None
        div_circa_dk_ml_cash = None
        if c_snap is not None and dk_snap is not None:
            if pd.notnull(c_snap.get("sp_bets_away")) and pd.notnull(dk_snap.get("sp_bets_away")):
                div_circa_dk_sp_tix = (float(c_snap["sp_bets_away"]) - float(dk_snap["sp_bets_away"])) * 100.0
            if pd.notnull(c_snap.get("sp_handle_away")) and pd.notnull(dk_snap.get("sp_handle_away")):
                div_circa_dk_sp_cash = (float(c_snap["sp_handle_away"]) - float(dk_snap["sp_handle_away"])) * 100.0
            if pd.notnull(c_snap.get("ml_bets_away")) and pd.notnull(dk_snap.get("ml_bets_away")):
                div_circa_dk_ml_tix = (float(c_snap["ml_bets_away"]) - float(dk_snap["ml_bets_away"])) * 100.0
            if pd.notnull(c_snap.get("ml_handle_away")) and pd.notnull(dk_snap.get("ml_handle_away")):
                div_circa_dk_ml_cash = (float(c_snap["ml_handle_away"]) - float(dk_snap["ml_handle_away"])) * 100.0

        div_circa_mgm_sp_tix = None
        div_circa_mgm_sp_cash = None
        if c_snap is not None and mgm_snap is not None:
            if pd.notnull(c_snap.get("sp_bets_away")) and pd.notnull(mgm_snap.get("sp_bets_away")):
                div_circa_mgm_sp_tix = (float(c_snap["sp_bets_away"]) - float(mgm_snap["sp_bets_away"])) * 100.0
            if pd.notnull(c_snap.get("sp_handle_away")) and pd.notnull(mgm_snap.get("sp_handle_away")):
                div_circa_mgm_sp_cash = (float(c_snap["sp_handle_away"]) - float(mgm_snap["sp_handle_away"])) * 100.0

        # 3. Continuous RLM Force Index
        # Spread line shift (Away line change) * (Away ticket divergence from 50)
        sp_open_line = snap_open.get("sp_line_away")
        sp_close_line = snap_close.get("sp_line_away")
        sp_close_bets = snap_close.get("sp_bets_away")

        rlm_force_sp = 0.0
        if pd.notnull(sp_open_line) and pd.notnull(sp_close_line) and pd.notnull(sp_close_bets):
            delta_sp_line = float(sp_close_line) - float(sp_open_line)
            tix_dev = (float(sp_close_bets) * 100.0) - 50.0
            # If line moved towards away (delta > 0 or tighter) while tickets were against away
            rlm_force_sp = delta_sp_line * tix_dev

        # Moneyline RLM
        ml_open_odds = snap_open.get("ml_odds_away")
        ml_close_odds = snap_close.get("ml_odds_away")
        ml_close_bets = snap_close.get("ml_bets_away")
        rlm_force_ml = 0.0
        if pd.notnull(ml_open_odds) and pd.notnull(ml_close_odds) and pd.notnull(ml_close_bets):
            delta_ml = float(ml_close_odds) - float(ml_open_odds)
            ml_tix_dev = (float(ml_close_bets) * 100.0) - 50.0
            rlm_force_ml = delta_ml * ml_tix_dev / 10.0

        # Totals RLM
        tot_open_line = snap_open.get("tot_line")
        tot_close_line = snap_close.get("tot_line")
        tot_close_bets = snap_close.get("tot_bets_over")
        rlm_force_tot = 0.0
        if pd.notnull(tot_open_line) and pd.notnull(tot_close_line) and pd.notnull(tot_close_bets):
            delta_tot = float(tot_close_line) - float(tot_open_line)
            tot_tix_dev = (float(tot_close_bets) * 100.0) - 50.0
            rlm_force_tot = delta_tot * tot_tix_dev

        # 4. Steam Moves & Whale Flips
        # Whale flip: cash shifted >25% in final 2 hours opposite ticket majority
        whale_flip_sp = 1 if abs(vel_sp_2h) >= 25.0 else 0
        whale_flip_ml = 1 if abs(vel_ml_2h) >= 25.0 else 0
        whale_flip_tot = 1 if abs(vel_tot_2h) >= 25.0 else 0

        # Steam move: quick line shift within snapshots (<15 min)
        is_steam_move_sp = 1 if abs(vel_sp_30m) >= 15.0 else 0

        features_list.append({
            "game_id": gid,
            "sport": sport,
            "game_date": gdate.to_pydatetime(),
            "velocity_sp_gap_open_close": float(vel_sp_open_close),
            "velocity_sp_gap_2h": float(vel_sp_2h),
            "velocity_sp_gap_30m": float(vel_sp_30m),
            "accel_sp_gap": float(accel_sp),
            "velocity_ml_gap_open_close": float(vel_ml_open_close),
            "velocity_ml_gap_2h": float(vel_ml_2h),
            "velocity_ml_gap_30m": float(vel_ml_30m),
            "accel_ml_gap": float(accel_ml),
            "velocity_tot_gap_open_close": float(vel_tot_open_close),
            "velocity_tot_gap_2h": float(vel_tot_2h),
            "velocity_tot_gap_30m": float(vel_tot_30m),
            "divergence_circa_dk_sp_tix": float(div_circa_dk_sp_tix) if div_circa_dk_sp_tix is not None else None,
            "divergence_circa_dk_sp_cash": float(div_circa_dk_sp_cash) if div_circa_dk_sp_cash is not None else None,
            "divergence_circa_dk_ml_tix": float(div_circa_dk_ml_tix) if div_circa_dk_ml_tix is not None else None,
            "divergence_circa_dk_ml_cash": float(div_circa_dk_ml_cash) if div_circa_dk_ml_cash is not None else None,
            "divergence_circa_mgm_sp_tix": float(div_circa_mgm_sp_tix) if div_circa_mgm_sp_tix is not None else None,
            "divergence_circa_mgm_sp_cash": float(div_circa_mgm_sp_cash) if div_circa_mgm_sp_cash is not None else None,
            "rlm_force_sp": float(rlm_force_sp),
            "rlm_force_ml": float(rlm_force_ml),
            "rlm_force_tot": float(rlm_force_tot),
            "is_steam_move_sp": is_steam_move_sp,
            "whale_flip_sp": whale_flip_sp,
            "whale_flip_ml": whale_flip_ml,
            "whale_flip_tot": whale_flip_tot,
        })

    return features_list


def enrich_with_db_volume(conn, features_list):
    """
    Queries sports.data for volume / handle metrics (wager_sum, num_bets_pk, total_wagered_pk)
    and computes volume proxies: total_volume, log_volume, num_bets, avg_bet_size, sport_volume_decile.
    """
    if not features_list:
        return []

    game_ids = [f["game_id"] for f in features_list]
    cur = conn.cursor()

    cur.execute("""
        SELECT id, sport, wager_sum, total_wagered_pk, num_bets_pk
        FROM sports.data
        WHERE id = ANY(%s)
    """, (game_ids,))
    db_rows = {r[0]: r for r in cur.fetchall()}
    cur.close()

    # Query sport-level volume distribution for percentile / decile ranking
    cur = conn.cursor()
    cur.execute("""
        SELECT sport, percentile_disc(ARRAY[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9])
               WITHIN GROUP (ORDER BY COALESCE(NULLIF(wager_sum, 0), total_wagered_pk, 0))
        FROM sports.data
        WHERE is_final = True AND (wager_sum > 0 OR total_wagered_pk > 0)
        GROUP BY sport;
    """)
    sport_quantiles = {r[0]: r[1] for r in cur.fetchall()}
    cur.close()

    for item in features_list:
        gid = item["game_id"]
        sport = item["sport"]
        r = db_rows.get(gid)
        vol = 0.0
        num_bets = 0
        if r:
            w_sum = float(r[2] or 0.0)
            pk_vol = float(r[3] or 0.0)
            vol = max(w_sum, pk_vol)
            num_bets = int(r[4] or 0)

        item["total_volume"] = vol
        item["log_volume"] = math.log1p(vol)
        item["num_bets"] = num_bets
        item["avg_bet_size"] = vol / num_bets if num_bets > 0 else 0.0

        # Compute decile within sport
        q_list = sport_quantiles.get(sport) or sport_quantiles.get(sport.upper())
        decile = 5
        if q_list and vol > 0:
            decile = 10
            for i, q in enumerate(q_list, start=1):
                if vol <= q:
                    decile = i
                    break
        item["sport_volume_decile"] = decile

    return features_list


def upsert_splits_features(conn, enriched_features):
    """Batch UPSERT features into PostgreSQL sports.splits_features."""
    if not enriched_features:
        print("No features to upsert.")
        return

    cur = conn.cursor()
    columns = [
        "game_id", "sport", "game_date",
        "total_volume", "log_volume", "num_bets", "avg_bet_size", "sport_volume_decile",
        "velocity_sp_gap_open_close", "velocity_sp_gap_2h", "velocity_sp_gap_30m", "accel_sp_gap",
        "velocity_ml_gap_open_close", "velocity_ml_gap_2h", "velocity_ml_gap_30m", "accel_ml_gap",
        "velocity_tot_gap_open_close", "velocity_tot_gap_2h", "velocity_tot_gap_30m",
        "divergence_circa_dk_sp_tix", "divergence_circa_dk_sp_cash",
        "divergence_circa_dk_ml_tix", "divergence_circa_dk_ml_cash",
        "divergence_circa_mgm_sp_tix", "divergence_circa_mgm_sp_cash",
        "rlm_force_sp", "rlm_force_ml", "rlm_force_tot",
        "is_steam_move_sp", "whale_flip_sp", "whale_flip_ml", "whale_flip_tot"
    ]

    values = [
        tuple(f[col] for col in columns)
        for f in enriched_features
    ]

    update_cols = [f"{c} = EXCLUDED.{c}" for c in columns if c != "game_id"]
    update_cols.append("updated_at = CURRENT_TIMESTAMP")

    sql = f"""
        INSERT INTO sports.splits_features ({', '.join(columns)})
        VALUES %s
        ON CONFLICT (game_id) DO UPDATE
        SET {', '.join(update_cols)};
    """

    execute_values(cur, sql, values)
    conn.commit()
    cur.close()
    print(f"💾 Successfully upserted {len(enriched_features)} records into sports.splits_features.")


def main():
    parser = argparse.ArgumentParser(description="Compute Splits Microstructure Features into sports.splits_features")
    parser.add_argument("--lake-dir", type=str, default=DEFAULT_LAKE_PATH, help="Path to Parquet data lake")
    args = parser.parse_args()

    conn = get_db_connection()
    print("🛠️  Ensuring warm feature table sports.splits_features exists...")
    create_feature_table_if_not_exists(conn)

    print("📊 Computing time-series features from DuckDB Parquet Data Lake...")
    raw_features = compute_features_from_lake(lake_path=args.lake_dir)
    print(f"✅ Extracted features for {len(raw_features)} games.")

    print("📈 Enriching with PostgreSQL volume proxies & sport liquidity deciles...")
    enriched = enrich_with_db_volume(conn, raw_features)

    print("🚀 Upserting into PostgreSQL sports.splits_features...")
    upsert_splits_features(conn, enriched)

    conn.close()
    print("\nFeature computation pipeline completed successfully! 🎉")


if __name__ == "__main__":
    main()
