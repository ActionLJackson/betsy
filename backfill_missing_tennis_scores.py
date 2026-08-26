#!/usr/bin/env python3
"""
Backfill Missing Tennis Scores & Results in PostgreSQL sports.data using SofaScore API.

Iterates over tennis matches missing final scores (July 15 - August 25), fetches
official match outcomes, games won, set scores, and final status from SofaScore,
and runs grade_sports_data_game(id) to compute cover, cover_t, and cover_ml.
"""

import argparse
import datetime
import os
import sys
import time
from zoneinfo import ZoneInfo

import psycopg2
from dotenv import load_dotenv

from update_game_start_times import (
    DB_DSN,
    get_sofascore_session,
    search_sofascore,
    load_team_translations,
)

load_dotenv()


def backfill_tennis_range(start_date, end_date, delay=1.1, limit=None, dry_run=False):
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = False
    cur = conn.cursor()

    translations = load_team_translations(conn, "TEN")

    query = """
        SELECT id, home_team, away_team, date, is_final, home_score, away_score, home_reg_score, away_reg_score
        FROM sports.data
        WHERE UPPER(sport) IN ('TEN', 'TENNIS')
          AND date::date >= %s AND date::date <= %s
          AND (is_final IS NOT TRUE OR cover_ml IS NULL OR home_score IS NULL)
        ORDER BY date ASC, id ASC;
    """
    cur.execute(query, (start_date, end_date))
    missing_games = cur.fetchall()

    if limit:
        missing_games = missing_games[:int(limit)]

    print(f"🎾 Found {len(missing_games)} tennis games missing final scores between {start_date} and {end_date}.")

    session = get_sofascore_session()
    matched = 0
    updated = 0
    failed = 0

    for idx, (gid, home, away, gdate, cur_final, cur_h_score, cur_a_score, cur_h_sets, cur_a_sets) in enumerate(missing_games, 1):
        target_d = gdate.date() if isinstance(gdate, datetime.datetime) else gdate
        print(f"[{idx}/{len(missing_games)}] ID {gid} ({target_d}): {away} @ {home}...")

        try:
            res = search_sofascore(session, home, away, "TEN", target_d, translations=translations)
        except Exception as e:
            print(f"   ⚠️ Search error: {e}")
            res = None

        if res and res.get("is_final"):
            h_games = res.get("home_score")
            a_games = res.get("away_score")
            h_sets = res.get("home_reg_score")
            a_sets = res.get("away_reg_score")
            is_final = bool(res.get("is_final"))

            # Determine cover_ml based on sets won
            cover_ml = None
            if h_sets is not None and a_sets is not None:
                if h_sets > a_sets:
                    cover_ml = 1
                elif a_sets > h_sets:
                    cover_ml = -1
                else:
                    cover_ml = 0
            elif h_games is not None and a_games is not None:
                if h_games > a_games:
                    cover_ml = 1
                elif a_games > h_games:
                    cover_ml = -1
                else:
                    cover_ml = 0

            print(f"   🎯 Found SofaScore Result: Sets=({a_sets}-{h_sets}), Games=({a_games}-{h_games}), Winner={'Home' if cover_ml==1 else 'Away' if cover_ml==-1 else 'Push'}")

            if not dry_run:
                try:
                    cur.execute("""
                        UPDATE sports.data
                        SET home_score = %s,
                            away_score = %s,
                            home_reg_score = %s,
                            away_reg_score = %s,
                            is_final = %s,
                            cover_ml = %s,
                            modified_at = NOW()
                        WHERE id = %s;
                    """, (h_games, a_games, h_sets, a_sets, is_final, cover_ml, gid))
                    
                    # Grade game
                    try:
                        cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                    except Exception:
                        pass

                    conn.commit()
                    updated += 1
                except Exception as db_err:
                    conn.rollback()
                    print(f"   ❌ DB error: {db_err}")
            else:
                updated += 1
            matched += 1
        else:
            print(f"   ❌ No final match found.")
            failed += 1

        time.sleep(delay)

    cur.close()
    conn.close()

    print("\n" + "=" * 50)
    print(f"Tennis Backfill Finished:")
    print(f"  Total Checked: {len(missing_games)}")
    print(f"  Matched & Scored: {matched}")
    print(f"  Updated: {updated}")
    print(f"  Not Found: {failed}")
    print("=" * 50)


def main():
    parser = argparse.ArgumentParser(description="Backfill missing tennis scores from SofaScore.")
    parser.add_argument("--start", default="2026-07-15", help="Start date YYYY-MM-DD (default: 2026-07-15)")
    parser.add_argument("--end", default="2026-08-25", help="End date YYYY-MM-DD (default: 2026-08-25)")
    parser.add_argument("--delay", type=float, default=1.1, help="Delay between queries in seconds (default: 1.1)")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of games")
    parser.add_argument("--dry-run", action="store_true", help="Preview mode")
    args = parser.parse_args()

    s_date = datetime.date.fromisoformat(args.start)
    e_date = datetime.date.fromisoformat(args.end)

    backfill_tennis_range(s_date, e_date, delay=args.delay, limit=args.limit, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
