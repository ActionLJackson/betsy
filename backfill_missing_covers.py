#!/usr/bin/env python3
"""
backfill_missing_covers.py

Overnight recovery & grading job (scheduled for 3:30 AM EST):
1. Finds all distinct dates over the past 14 days that have either:
   - Past games still marked is_final = FALSE, or
   - Finished games (is_final = TRUE) with missing cover, cover_ml, or cover_t.
2. Runs update_live_scores for each affected date (with ESPN groups=50 for CBB/WCBB,
   groups=80,81 for CFB, plus Pikkit fallback) to backfill final scores.
3. Invokes grade_sports_data_game(id) across all finished games with scores to
   ensure cover, cover_ml, and cover_t are populated.
4. Grades any finished specialist/VSiN picks in temp.picks.
"""

import argparse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import psycopg2

from update_live_scores import (
    DB_DSN,
    update_live_scores,
    grade_ungraded_finished_games,
)


def run_backfill(days=14, dry_run=False):
    now_est = datetime.now(ZoneInfo("America/New_York"))
    cutoff_date = (now_est - timedelta(days=days)).date()
    print(f"=== Starting Missing Cover / Cover_ML Backfill ({now_est.strftime('%Y-%m-%d %I:%M:%S %p %Z')}) ===", flush=True)

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    # 1. Identify dates in the window that have unfinalized past games
    cur.execute(
        """
        SELECT DISTINCT date::date AS g_date
        FROM sports.data
        WHERE date::date >= %s
          AND date < (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '3 hours'
          AND (is_final IS NOT TRUE OR home_score IS NULL OR away_score IS NULL)
          AND UPPER(sport) NOT IN ('BOX', 'BOXING', 'NAS', 'NASCAR', 'PGA', 'GOLF', 'F1')
        ORDER BY g_date DESC;
        """,
        (cutoff_date,),
    )
    unfinalized_dates = [r[0] for r in cur.fetchall() if r[0] is not None]
    print(f"Found {len(unfinalized_dates)} date(s) with unfinalized past games: {[str(d) for d in unfinalized_dates]}", flush=True)

    for target_dt in unfinalized_dates:
        print(f"\n--- Backfilling final scores for {target_dt} ---", flush=True)
        try:
            update_live_scores(
                sport="ALL",
                target_date=target_dt,
                force=False,
                only_started=False,
                dry_run=dry_run,
                no_agy=True,
            )
        except Exception as exc:
            print(f"⚠️ Error updating scores for {target_dt}: {exc}", flush=True)

    # 2. Grade all finished games across the entire window that have missing cover_ml, cover, or cover_t
    if not dry_run:
        cur.execute(
            """
            SELECT id, grade_sports_data_game(id)
            FROM sports.data
            WHERE date::date >= %s
              AND is_final IS TRUE
              AND home_score IS NOT NULL
              AND away_score IS NOT NULL
              AND (
                  cover_ml IS NULL
                  OR (cover IS NULL AND (
                      COALESCE(close_spread_pk, line_spread_dk, line_spread_mgm, close) IS NOT NULL
                      OR UPPER(COALESCE(sport, '')) IN ('UFC', 'MMA')
                  ))
                  OR (cover_t IS NULL AND COALESCE(close_total_pk, line_total_dk, line_total_mgm, close_t) > 0)
              );
            """,
            (cutoff_date,),
        )
        graded_rows = cur.fetchall()
        print(f"\n📊 Graded {len(graded_rows)} finished game(s) across the last {days} days.", flush=True)

        all_window_dates = [cutoff_date + timedelta(days=i) for i in range(days + 1)]
        grade_ungraded_finished_games(conn=conn, target_dates=all_window_dates)

    cur.close()
    conn.close()
    print("=== Missing Cover / Cover_ML Backfill Complete ===", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Backfill missing final scores, cover, and cover_ml")
    parser.add_argument("--days", type=int, default=14, help="Number of days back to scan (default: 14)")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without writing to DB")
    args = parser.parse_args()
    run_backfill(days=args.days, dry_run=args.dry_run)
