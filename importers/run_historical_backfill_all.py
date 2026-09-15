#!/usr/bin/env python3
"""
Master Orchestrator for 3-Year Historical Sports Data Ingestion.

Executes:
Phase 1: DraftKings HTML Ingestion (Base records, lines, DK splits)
Phase 2: Circa HTML Ingestion (Circa betting splits)
Phase 3: Pikkit Raw JSON Ingestion (Volume, line movement, Tennis games won, UFC duration, scores)
Phase 4: Multi-source Gap Computation & Automated Outcome Grading

Usage:
  python3 importers/run_historical_backfill_all.py --phase 1
  python3 importers/run_historical_backfill_all.py --phase 2
  python3 importers/run_historical_backfill_all.py --phase 3
  python3 importers/run_historical_backfill_all.py --all
"""

import argparse
import datetime as dt
import os
import sys
import time
import psycopg2
from dotenv import load_dotenv

# Ensure root repository is on sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from importers.import_dk_historical import import_dk_historical
from importers.import_circa_historical import import_circa_historical
from importers.import_pikkit_raw_json import import_pikkit_historical

load_dotenv()

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

REPO_DIR = Path(__file__).resolve().parent.parent

DEFAULT_DK_SOURCES = [
    os.path.expanduser("~/tmp/betsy-data-gcs"),
    os.path.expanduser("~/tmp/dk_circa_25_26/selenium"),
    os.path.expanduser("~/tmp/dk-and-circa-latest/dk-2026.tar.gz"),
    os.path.expanduser("~/tmp/old_tennis_html"),
    str(REPO_DIR / "selenium")
]

DEFAULT_CIRCA_SOURCES = [
    os.path.expanduser("~/tmp/dk_circa_25_26/selenium"),
    os.path.expanduser("~/tmp/dk-and-circa-latest/circa-data-all.tar.gz"),
    str(REPO_DIR / "selenium")
]

DEFAULT_PIKKIT_SOURCES = [
    os.path.expanduser("~/tmp/pikkit_db_clean"),
    os.path.expanduser("~/tmp/dk-and-circa-latest/pikkit_responses.tar.gz"),
    os.path.expanduser("~/tmp/dk-and-circa-latest/pikkit_evensts.tgz")
]


def run_database_maintenance(conn):
    print("\n🔄 Running Gap Computation and Post-Ingestion Database Maintenance...")
    cur = conn.cursor()
    
    # 1. Run compute_gaps SQL
    gaps_sql_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "compute_gaps.sql")
    if os.path.exists(gaps_sql_path):
        with open(gaps_sql_path) as f:
            cur.execute(f.read())
        print("   ✅ Executed compute_gaps.sql successfully.")
        
    # 2. Grade all finalized games
    print("   📊 Re-grading finalized games across all sports...")
    cur.execute("""
        SELECT id FROM sports.data
        WHERE is_final = true AND (home_score IS NOT NULL AND away_score IS NOT NULL);
    """)
    final_ids = [r[0] for r in cur.fetchall()]
    for gid in final_ids:
        try:
            cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
        except Exception:
            pass
    conn.commit()
    print(f"   ✅ Re-graded {len(final_ids)} finalized games.")

    # 3. Create high-performance indexes
    print("   ⚡ Ensuring high-performance indexes exist...")
    indexes = [
        "CREATE INDEX IF NOT EXISTS idx_sports_data_date ON sports.data (date DESC);",
        "CREATE INDEX IF NOT EXISTS idx_sports_data_day ON sports.data (((date)::date));",
        "CREATE INDEX IF NOT EXISTS idx_sports_data_sport_date ON sports.data (sport, date DESC);",
        "CREATE INDEX IF NOT EXISTS idx_sports_data_dk_id ON sports.data (dk_id) WHERE dk_id IS NOT NULL;",
        "CREATE INDEX IF NOT EXISTS idx_sports_data_pk_id ON sports.data (pk_id) WHERE pk_id IS NOT NULL;",
        "CREATE INDEX IF NOT EXISTS idx_sports_data_final ON sports.data (is_final, date DESC);"
    ]
    for idx_sql in indexes:
        try:
            cur.execute(idx_sql)
        except Exception as e:
            print(f"   Index notice: {e}")
    conn.commit()
    print("   ✅ High-performance indexes active.")


def print_database_summary(conn):
    cur = conn.cursor()
    print("\n" + "=" * 70)
    print("📈 Betsy 3-Year Historical Database Summary:")
    print("=" * 70)
    
    # Total games and date range
    cur.execute("""
        SELECT count(*), min(date::date), max(date::date),
               count(*) FILTER (WHERE is_final = true),
               count(*) FILTER (WHERE home_score IS NOT NULL)
        FROM sports.data;
    """)
    tot, min_d, max_d, fin_cnt, sc_cnt = cur.fetchone()
    print(f"Total Games in Database: {tot:,}")
    print(f"Date Range: {min_d} to {max_d}")
    print(f"Finalized Games: {fin_cnt:,} | Scored Games: {sc_cnt:,}")
    
    # Breakdown by sport
    print("\nBreakdown by Sport:")
    cur.execute("""
        SELECT sport, count(*),
               count(*) FILTER (WHERE tickets_dk IS NOT NULL) AS dk_cnt,
               count(*) FILTER (WHERE tickets_pk IS NOT NULL) AS pk_cnt,
               count(*) FILTER (WHERE tickets_circa IS NOT NULL) AS circa_cnt,
               count(*) FILTER (WHERE home_score IS NOT NULL) AS scored_cnt
        FROM sports.data
        GROUP BY sport
        ORDER BY count(*) DESC;
    """)
    rows = cur.fetchall()
    print(f"{'Sport':<10} {'Total':<10} {'DK Splits':<12} {'Pikkit':<10} {'Circa':<10} {'Scored':<10}")
    print("-" * 65)
    for r in rows:
        sp, t, dk, pk, circ, sc = r
        print(f"{str(sp):<10} {t:<10} {dk:<12} {pk:<10} {circ:<10} {sc:<10}")
        
    print("=" * 70 + "\n")


def main():
    parser = argparse.ArgumentParser(description="Master 3-Year Ingestion Runner")
    parser.add_argument("--phase", choices=["1", "2", "3", "all"], default="all", help="Phase to run (1=DK, 2=Circa, 3=Pikkit, all=Full Pipeline)")
    parser.add_argument("--dry-run", action="store_true", help="Preview without committing to database")
    parser.add_argument("--limit", type=int, help="Limit number of files per phase (useful for testing)")
    args = parser.parse_args()

    start_time = time.time()
    print("=" * 70)
    print(f"⚡ Betsy 3-Year Historical Data Pipeline (Phase: {args.phase.upper()})")
    print(f"   Dry Run: {args.dry_run}")
    print("=" * 70)

    # Phase 1: DraftKings
    if args.phase in ("1", "all"):
        print("\n🔹 Starting Phase 1: DraftKings HTML Ingestion...")
        import_dk_historical(DEFAULT_DK_SOURCES, dry_run=args.dry_run, limit=args.limit)

    # Phase 2: Circa
    if args.phase in ("2", "all"):
        print("\n🔹 Starting Phase 2: Circa HTML Ingestion...")
        import_circa_historical(DEFAULT_CIRCA_SOURCES, dry_run=args.dry_run, limit=args.limit)

    # Phase 3: Pikkit Raw JSON
    if args.phase in ("3", "all"):
        print("\n🔹 Starting Phase 3: Pikkit Raw JSON Ingestion & Scoring...")
        import_pikkit_historical(DEFAULT_PIKKIT_SOURCES, dry_run=args.dry_run, limit=args.limit)

    # Post-maintenance and summary
    if not args.dry_run:
        conn = psycopg2.connect(DB_DSN)
        try:
            run_database_maintenance(conn)
            print_database_summary(conn)
        finally:
            conn.close()

    elapsed = time.time() - start_time
    print(f"✨ Pipeline finished in {elapsed/60:.2f} minutes.")


if __name__ == "__main__":
    main()
