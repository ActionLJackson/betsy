#!/usr/bin/env python3
"""
run_weekly_nfl_cycle.py

Automated weekly pipeline for NFL games:
1. Calculates current NFL week, Thursday date, Sunday date, and Monday date.
2. Runs DraftKings & Circa NFL monitors to insert/refresh upcoming matchups in sports.data.
3. Fetches Pikkit NFL public betting splits and imports them to Postgres (pikkit_splits/import_to_pgsql.py).
4. Runs update_game_start_times.py using ESPN API to accurately set kickoff times.
5. Runs monitor_sbd_all.py with a 7-day lookahead window (10080 minutes) to fill SBD splits.
6. Summarizes the state of all 4 sportsbooks (DK, Circa, Pikkit, SBD) for Thursday and Sunday.

Recommended Cron (Tuesday early morning, e.g. 5:00 AM EDT / 09:00 UTC):
0 9 * * 2 /home/ubuntu/git/betsy/.venv/bin/python /home/ubuntu/git/betsy/run_weekly_nfl_cycle.py >> /home/ubuntu/git/betsy/weekly_nfl.log 2>&1
"""

import os
import sys
import argparse
import subprocess
import datetime
from datetime import date, timedelta
from zoneinfo import ZoneInfo
import psycopg2
from dotenv import load_dotenv

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
load_dotenv(os.path.join(REPO_DIR, '.env.local'))
load_dotenv(os.path.join(REPO_DIR, '.env'))

DB_DSN = os.environ.get(
    'DATABASE_URL',
    'dbname=sports user=postgres host=localhost port=5432'
)


def get_nfl_week_dates(dt=None):
    """
    Returns (week_num, thu_date, sun_date) for the active NFL week for a given date (defaults to today).
    NFL week runs from Tuesday morning through the following Monday night.
    """
    if dt is None:
        dt = datetime.datetime.now(ZoneInfo('America/New_York')).date()
    elif isinstance(dt, datetime.datetime):
        dt = dt.date()
    # Labor Day is the first Monday in September of this NFL season
    season_year = dt.year if dt.month >= 8 else dt.year - 1
    d_sept1 = date(season_year, 9, 1)
    days_to_monday = (0 - d_sept1.weekday()) % 7
    labor_day = d_sept1 + timedelta(days=days_to_monday)

    if dt <= labor_day + timedelta(days=7):
        week_num = 1
    else:
        diff = (dt - labor_day).days
        week_num = min(1 + ((diff - 1) // 7), 18)

    thu_date = labor_day + timedelta(days=3 + 7 * (week_num - 1))
    sun_date = labor_day + timedelta(days=6 + 7 * (week_num - 1))
    mon_date = sun_date + timedelta(days=1)
    return week_num, thu_date, sun_date, mon_date


def run_subcommand(cmd, desc):
    print(f"\n==================================================")
    print(f"[Weekly NFL] {desc}")
    print(f"Command: {' '.join(cmd)}")
    print(f"==================================================")
    try:
        res = subprocess.run(cmd, cwd=REPO_DIR, check=False)
        if res.returncode != 0:
            print(f"[Weekly NFL] WARNING: Step exited with returncode {res.returncode}")
        else:
            print(f"[Weekly NFL] Finished successfully: {desc}")
    except Exception as exc:
        print(f"[Weekly NFL] ERROR executing {desc}: {exc}")


def print_nfl_summary(dates):
    try:
        conn = psycopg2.connect(DB_DSN)
        cur = conn.cursor()
        date_strs = [d.isoformat() if hasattr(d, 'isoformat') else str(d) for d in dates]
        cur.execute("""
            SELECT
                d.id,
                d.date,
                d.away_team,
                d.home_team,
                (CASE WHEN d.tickets_dk IS NOT NULL OR d.cash_dk IS NOT NULL THEN 1 ELSE 0 END) as has_dk,
                (CASE WHEN d.tickets_circa IS NOT NULL OR d.cash_circa IS NOT NULL THEN 1 ELSE 0 END) as has_circa,
                (CASE WHEN d.tickets_pk IS NOT NULL OR d.cash_pk IS NOT NULL THEN 1 ELSE 0 END) as has_pikkit,
                (CASE WHEN d.tickets_sbd IS NOT NULL OR d.cash_sbd IS NOT NULL THEN 1 ELSE 0 END) as has_sbd
            FROM sports.data d
            WHERE d.date::date = ANY(%s::date[])
              AND UPPER(d.sport) = 'NFL'
            ORDER BY d.date ASC, d.id ASC;
        """, (date_strs,))
        rows = cur.fetchall()
        cur.close()
        conn.close()

        print(f"\n==================================================")
        print(f"📊 NFL Game Status Summary for {', '.join(date_strs)}:")
        print(f"Total Games in Database: {len(rows)}")
        print(f"--------------------------------------------------")
        print(f"{'Date / Time (EST)':<20} | {'Matchup':<30} | {'DK':<3} | {'Circa':<5} | {'Pikkit':<6} | {'SBD':<4}")
        print(f"--------------------------------------------------")
        for r in rows:
            gid, dt_val, away, home, dk, circa, pk, sbd = r
            dt_str = dt_val.strftime('%Y-%m-%d %H:%M') if dt_val else '0000-00-00 00:00'
            matchup = f"{away} @ {home}"
            dk_str = '✓' if dk else '-'
            circa_str = '✓' if circa else '-'
            pk_str = '✓' if pk else '-'
            sbd_str = '✓' if sbd else '-'
            print(f"{dt_str:<20} | {matchup:<30} | {dk_str:<3} | {circa_str:<5} | {pk_str:<6} | {sbd_str:<4}")
        print(f"==================================================\n")
    except Exception as exc:
        print(f"[Weekly NFL] Could not query summary: {exc}")


def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="Run weekly NFL data cycle and start-time synchronization.")
    parser.add_argument("--week", type=int, help="Override NFL week number (e.g. 2)")
    parser.add_argument("--skip-monitors", action="store_true", help="Skip running DK & Circa monitors")
    parser.add_argument("--skip-pikkit", action="store_true", help="Skip fetching & importing Pikkit splits")
    parser.add_argument("--skip-start-times", action="store_true", help="Skip updating start times from ESPN")
    parser.add_argument("--skip-sbd", action="store_true", help="Skip running SBD monitor")
    args = parser.parse_args()

    python_bin = sys.executable

    now_est = datetime.datetime.now(ZoneInfo('America/New_York'))
    week_num, thu_date, sun_date, mon_date = get_nfl_week_dates(now_est.date())
    if args.week:
        week_num = args.week
        # Recompute Thursday and Sunday for the overridden week
        season_year = now_est.year if now_est.month >= 8 else now_est.year - 1
        d_sept1 = date(season_year, 9, 1)
        labor_day = d_sept1 + timedelta(days=(0 - d_sept1.weekday()) % 7)
        thu_date = labor_day + timedelta(days=3 + 7 * (week_num - 1))
        sun_date = labor_day + timedelta(days=6 + 7 * (week_num - 1))
        mon_date = sun_date + timedelta(days=1)

    target_dates = [thu_date, sun_date, mon_date]

    print(f"🏈 Starting Betsy Weekly NFL Pipeline")
    print(f"Active NFL Week: {week_num}")
    print(f"Target Dates: Thursday {thu_date}, Sunday {sun_date}, Monday {mon_date}\n")

    # 1. DraftKings & Circa NFL Monitors
    if not args.skip_monitors:
        run_subcommand([python_bin, "monitor_dk_nfl.py", "print"], "1. DraftKings NFL Monitor")
        run_subcommand([python_bin, "monitor_circa_nfl.py", "print"], "2. Circa NFL Monitor")

    # 2. Pikkit League Fetch & Postgres Import
    if not args.skip_pikkit:
        run_subcommand(
            [python_bin, "pikkit_get_league.py", "--sport", "nfl", "--week", str(week_num), "--import_db", "--refresh_events", "--force"],
            f"3. Pikkit NFL Week {week_num} Fetch & Import"
        )

    # 3. Update Kickoff Start Times via ESPN API
    if not args.skip_start_times:
        dates_arg = f"{thu_date.isoformat()},{sun_date.isoformat()},{mon_date.isoformat()}"
        run_subcommand(
            [python_bin, "update_game_start_times.py", "--sport", "NFL", "--date", dates_arg],
            f"4. ESPN Kickoff Start Times Sync ({dates_arg})"
        )

    # 4. SportsBettingDime 7-day Monitor
    if not args.skip_sbd:
        run_subcommand(
            [python_bin, "monitor_sbd_all.py", "--sport", "NFL", "--within-minutes", "10080"],
            "5. SportsBettingDime 7-Day Consensus Monitor"
        )

    # 5. Print comprehensive verification summary
    print_nfl_summary(target_dates)
    print("✅ Weekly NFL Cycle complete!")


if __name__ == "__main__":
    main()
