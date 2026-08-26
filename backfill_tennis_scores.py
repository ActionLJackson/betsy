#!/usr/bin/env python3
"""
Backfill Tennis Scores with Total Games Won (instead of Sets Won).

Tennis betting lines (totals like 21.5, spreads like -3.5 games) require scoring by total
games won across all sets, rather than the number of sets won (e.g. 2-0 or 2-1).

This script:
1. First scans local cached Pikkit response files in pikkit_splits/ to update games without hitting APIs.
2. For remaining games, queries SofaScore API in a throttled, rate-limited way (with jitter and exponential backoff).
3. Updates home_score and away_score in sports.data with total games won.
4. Triggers grade_sports_data_game(id) to recompute cover, cover_t, and cover_ml.
"""

import argparse
import datetime
import glob
import gzip
import json
import os
import random
import re
import sys
import time
from zoneinfo import ZoneInfo

import psycopg2
from curl_cffi import requests as cffi_requests
from dotenv import load_dotenv

from update_game_start_times import (
    DB_DSN,
    get_sofascore_session,
    search_sofascore,
    load_team_translations,
    clean_team_name,
)

load_dotenv()


def clean_words(s):
    if not s:
        return set()
    s = re.sub(r'[^a-zA-Z\s]', '', str(s).lower())
    return set(s.split())


def player_similarity(p1, p2):
    w1 = clean_words(p1)
    w2 = clean_words(p2)
    if not w1 or not w2:
        return 0.0
    intersection = w1 & w2
    return len(intersection) / max(len(w1), len(w2))


def index_pikkit_tennis_events(splits_dir="pikkit_splits"):
    """
    Scans all cached pikkit_events_*.json.gz files and indexes tennis games won.
    Returns: dict mapping pk_id -> { 'home_games': int, 'away_games': int, 'is_final': bool, 'source': str }
    """
    pk_events = {}
    pattern = os.path.join(splits_dir, "pikkit_events_*.json.gz")
    files = sorted(glob.glob(pattern))
    print(f"📦 Indexing local Pikkit cached files ({len(files)} files found)...")

    for f in files:
        try:
            with gzip.open(f, "rt") as fp:
                data = json.load(fp)
                items = data if isinstance(data, list) else data.get("events", [])
                for item in items:
                    v = item.get("value", {})
                    pid = v.get("_id")
                    if not pid:
                        continue
                    ctx = v.get("event_context", {})
                    h_ctx = ctx.get("home", {})
                    a_ctx = ctx.get("away", {})
                    h_scoring = h_ctx.get("scoring")
                    a_scoring = a_ctx.get("scoring")
                    status = (v.get("status") or "").lower()

                    if h_scoring and a_scoring and isinstance(h_scoring, list) and isinstance(a_scoring, list):
                        h_games = sum(int(x) for x in h_scoring if isinstance(x, (int, float)))
                        a_games = sum(int(x) for x in a_scoring if isinstance(x, (int, float)))
                        h_sets = h_ctx.get("score")
                        a_sets = a_ctx.get("score")
                        is_final = status in ("closed", "finished", "final", "completed")
                        pk_events[pid] = {
                            "home_games": float(h_games),
                            "away_games": float(a_games),
                            "home_sets": float(h_sets) if h_sets is not None else None,
                            "away_sets": float(a_sets) if a_sets is not None else None,
                            "is_final": is_final,
                            "source": os.path.basename(f),
                        }
        except Exception:
            pass

    print(f"✅ Indexed {len(pk_events)} scored tennis events from local Pikkit cache.")
    return pk_events


def backfill_tennis_from_pikkit(conn, pk_cache, dry_run=False):
    """
    Updates tennis games in sports.data matching cached Pikkit files.
    """
    cur = conn.cursor()
    cur.execute("""
        SELECT id, date, away_team, home_team, pk_id, away_score, home_score, away_reg_score, home_reg_score, total, close, is_final
        FROM sports.data
        WHERE sport IN ('TEN', 'TENNIS') AND pk_id IS NOT NULL;
    """)
    rows = cur.fetchall()
    
    updated = 0
    for r in rows:
        gid, gdate, away_t, home_t, pk_id, cur_a, cur_h, cur_a_sets, cur_h_sets, tot_line, sp_line, cur_final = r
        if pk_id in pk_cache:
            info = pk_cache[pk_id]
            h_games = info["home_games"]
            a_games = info["away_games"]
            h_sets = info.get("home_sets")
            a_sets = info.get("away_sets")
            is_final = info["is_final"]

            # Update if scores or sets differ
            if cur_h != h_games or cur_a != a_games or cur_h_sets != h_sets or cur_a_sets != a_sets or cur_final != is_final:
                print(f"[Pikkit Match #{gid}] {gdate.strftime('%Y-%m-%d') if gdate else ''} {away_t} vs {home_t}")
                print(f"   Games: Away {a_games} - Home {h_games} (Total: {h_games + a_games} vs {tot_line}) | Sets: Away {a_sets} - Home {h_sets}")
                if not dry_run:
                    cur.execute("""
                        UPDATE sports.data
                        SET home_score = %s, away_score = %s, home_reg_score = %s, away_reg_score = %s, is_final = %s
                        WHERE id = %s;
                    """, (h_games, a_games, h_sets, a_sets, is_final, gid))
                    if is_final:
                        try:
                            cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                        except Exception as e:
                            print(f"   Grade error: {e}")
                    conn.commit()
                updated += 1

    print(f"🎉 Pikkit Backfill Complete: {updated} games updated from local cache.\n")
    return updated


def backfill_tennis_from_sofascore(conn, days=30, limit=None, delay=1.3, dry_run=False, start_date=None, all_games=False):
    """
    Queries SofaScore API in a throttled, rate-limited way for Tennis matches.
    """
    cur = conn.cursor()
    
    where_clauses = ["sport IN ('TEN', 'TENNIS')"]
    params = []

    if start_date:
        where_clauses.append("date >= %s")
        params.append(start_date)
    elif not all_games and days:
        cutoff = datetime.date.today() - datetime.timedelta(days=int(days))
        where_clauses.append("date >= %s")
        params.append(cutoff)

    # Focus on games that need scoring update (e.g., currently sets won where home_score <= 3 and away_score <= 3)
    # or all finalized games
    query = f"""
        SELECT id, date, away_team, home_team, away_score, home_score, total, close, is_final
        FROM sports.data
        WHERE {' AND '.join(where_clauses)}
        ORDER BY date DESC;
    """
    cur.execute(query, params)
    rows = cur.fetchall()

    if limit:
        rows = rows[:int(limit)]

    print(f"🎾 SofaScore Backfill: Found {len(rows)} tennis games in scope.")
    session = get_sofascore_session()
    translations = load_team_translations(conn)

    success_cnt = 0
    skip_cnt = 0
    not_found_cnt = 0

    for i, r in enumerate(rows, 1):
        gid, gdate, away_t, home_t, cur_a, cur_h, tot_line, sp_line, cur_final = r
        if not gdate:
            continue
        target_date = gdate.date()

        # Check if already games won (e.g. home_score + away_score > 6, typical tennis match is >= 12 games)
        if cur_h is not None and cur_a is not None and (cur_h + cur_a) > 6:
            # Already scored in games
            skip_cnt += 1
            continue

        print(f"\n[{i}/{len(rows)}] Checking #{gid}: {away_t} vs {home_t} ({target_date}) [Current DB: {cur_a}-{cur_h}]")

        # Throttled request with exponential backoff on 429/403
        max_retries = 3
        res = None
        for attempt in range(max_retries):
            try:
                # Add random jitter to delay
                jittered_delay = delay + random.uniform(0.1, 0.4)
                time.sleep(jittered_delay)
                res = search_sofascore(session, home_t, away_t, "TEN", target_date, translations=translations)
                break
            except Exception as exc:
                err_str = str(exc)
                if "429" in err_str or "403" in err_str:
                    wait_sec = (attempt + 1) * 15
                    print(f"   ⚠️ Rate limited (HTTP {err_str}). Sleeping {wait_sec}s...")
                    time.sleep(wait_sec)
                else:
                    print(f"   ⚠️ Request error: {exc}")
                    break

        if not res:
            print(f"   ❌ Not found on SofaScore.")
            not_found_cnt += 1
            continue

        h_games = res.get("home_score")
        a_games = res.get("away_score")
        h_sets = res.get("home_reg_score")
        a_sets = res.get("away_reg_score")
        is_final = res.get("is_final")
        sofa_h = res.get("home")
        sofa_a = res.get("away")

        if h_games is None or a_games is None:
            print(f"   ❌ No score found in SofaScore event data.")
            not_found_cnt += 1
            continue

        print(f"   🎯 Found SofaScore Event: {sofa_h} vs {sofa_a} | Final: {is_final}")
        print(f"   📊 Games Won: Away {a_games} - Home {h_games} (Total: {h_games + a_games} games vs Total Line {tot_line}) | Sets: Away {a_sets} - Home {h_sets}")

        if not dry_run:
            try:
                cur.execute("""
                    UPDATE sports.data
                    SET home_score = %s, away_score = %s, home_reg_score = %s, away_reg_score = %s, is_final = %s
                    WHERE id = %s;
                """, (h_games, a_games, h_sets, a_sets, is_final, gid))
                if is_final:
                    try:
                        cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                    except Exception as ge:
                        print(f"   Grading error: {ge}")
                conn.commit()
                success_cnt += 1
            except Exception as db_err:
                conn.rollback()
                print(f"   Database error updating game {gid}: {db_err}")
        else:
            success_cnt += 1

    print("\n" + "=" * 60)
    print(f"🏁 SofaScore Tennis Backfill Finished:")
    print(f"   - Successfully Scored & Graded: {success_cnt}")
    print(f"   - Already Scored in Games (Skipped): {skip_cnt}")
    print(f"   - Not Found / In-Progress: {not_found_cnt}")
    print("=" * 60)


def main():
    parser = argparse.ArgumentParser(description="Backfill Tennis Scores with Games Won")
    parser.add_argument("--days", type=int, default=30, help="Lookback window in days (default: 30)")
    parser.add_argument("--all", action="store_true", help="Process all tennis games in DB regardless of date")
    parser.add_argument("--start-date", type=str, help="Start date (YYYY-MM-DD)")
    parser.add_argument("--limit", type=int, help="Limit number of games to process")
    parser.add_argument("--delay", type=float, default=1.3, help="Seconds delay between SofaScore queries (default: 1.3)")
    parser.add_argument("--dry-run", action="store_true", help="Preview updates without committing to DB")
    parser.add_argument("--skip-sofascore", action="store_true", help="Only run Pikkit local cache pass")
    args = parser.parse_args()

    conn = psycopg2.connect(DB_DSN)
    try:
        # Step 1: Pikkit Cache Pass
        pk_cache = index_pikkit_tennis_events()
        if pk_cache:
            backfill_tennis_from_pikkit(conn, pk_cache, dry_run=args.dry_run)

        # Step 2: Throttled SofaScore Pass
        if not args.skip_sofascore:
            st_date = datetime.date.fromisoformat(args.start_date) if args.start_date else None
            backfill_tennis_from_sofascore(
                conn,
                days=args.days,
                limit=args.limit,
                delay=args.delay,
                dry_run=args.dry_run,
                start_date=st_date,
                all_games=args.all
            )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
