#!/usr/bin/env python3
"""
run_cfb_maintenance.py

Post-Ingestion Maintenance & Metric Recount for College Football (CFB):
1. Runs compute_gaps.sql to update consensus gaps and ratios.
2. Grades finalized games with scores using grade_sports_data_game(id).
3. Generates complete season-by-season count & missing audit table.
"""

import os
import psycopg2
from dotenv import load_dotenv

load_dotenv()
DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"


def run_maintenance():
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    print("🔄 1. Running compute_gaps.sql...")
    gaps_sql_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "compute_gaps.sql")
    if os.path.exists(gaps_sql_path):
        with open(gaps_sql_path) as f:
            cur.execute(f.read())
        print("   ✅ Executed compute_gaps.sql successfully.")

    print("\n📊 2. Re-grading finalized CFB games with scores...")
    cur.execute("""
        SELECT id FROM sports.data
        WHERE sport = 'CFB' AND is_final = true AND home_score IS NOT NULL AND away_score IS NOT NULL;
    """)
    final_ids = [r[0] for r in cur.fetchall()]
    graded = 0
    for gid in final_ids:
        try:
            cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
            graded += 1
        except Exception:
            pass
    print(f"   ✅ Graded {graded} finalized CFB games.")

    print("\n🏈 3. Generating Comprehensive CFB Multi-Season Audit...")
    cur.execute("""
        SELECT 
            CASE 
                WHEN EXTRACT(MONTH FROM date) >= 8 THEN EXTRACT(YEAR FROM date)
                ELSE EXTRACT(YEAR FROM date) - 1
            END as season,
            COUNT(*) as total_games,
            COUNT(CASE WHEN tickets_dk IS NOT NULL OR cash_dk IS NOT NULL OR dk_id IS NOT NULL THEN 1 END) as has_dk,
            COUNT(CASE WHEN tickets_circa IS NOT NULL OR cash_circa IS NOT NULL THEN 1 END) as has_circa,
            COUNT(CASE WHEN tickets_pk IS NOT NULL OR cash_pk IS NOT NULL OR pk_id IS NOT NULL THEN 1 END) as has_pk,
            COUNT(CASE WHEN (tickets_dk IS NOT NULL OR cash_dk IS NOT NULL OR dk_id IS NOT NULL)
                        AND (tickets_circa IS NOT NULL OR cash_circa IS NOT NULL) THEN 1 END) as has_dk_and_circa,
            COUNT(CASE WHEN (tickets_dk IS NOT NULL OR cash_dk IS NOT NULL OR dk_id IS NOT NULL)
                        AND (tickets_pk IS NOT NULL OR cash_pk IS NOT NULL OR pk_id IS NOT NULL) THEN 1 END) as has_dk_and_pk,
            COUNT(CASE WHEN (tickets_circa IS NOT NULL OR cash_circa IS NOT NULL)
                        AND (tickets_pk IS NOT NULL OR cash_pk IS NOT NULL OR pk_id IS NOT NULL) THEN 1 END) as has_circa_and_pk,
            COUNT(CASE WHEN (tickets_dk IS NOT NULL OR cash_dk IS NOT NULL OR dk_id IS NOT NULL)
                        AND (tickets_circa IS NOT NULL OR cash_circa IS NOT NULL)
                        AND (tickets_pk IS NOT NULL OR cash_pk IS NOT NULL OR pk_id IS NOT NULL) THEN 1 END) as has_all_three,
            COUNT(CASE WHEN tickets_dk IS NULL AND cash_dk IS NULL AND dk_id IS NULL THEN 1 END) as missing_dk,
            COUNT(CASE WHEN tickets_circa IS NULL AND cash_circa IS NULL THEN 1 END) as missing_circa,
            COUNT(CASE WHEN tickets_pk IS NULL AND cash_pk IS NULL AND pk_id IS NULL THEN 1 END) as missing_pk
        FROM sports.data
        WHERE sport = 'CFB' AND date >= '2023-08-01'
        GROUP BY season
        ORDER BY season;
    """)
    rows = cur.fetchall()

    print("\n" + "=" * 110)
    print(f"{'Season':<8} | {'Total':<6} | {'DK':<6} | {'Circa':<6} | {'Pikkit':<6} | {'DK+Circa':<9} | {'DK+PK':<6} | {'All 3':<6} | {'Miss DK':<8} | {'Miss Circa':<11} | {'Miss PK':<8}")
    print("-" * 110)
    tot_games = tot_dk = tot_circa = tot_pk = tot_dk_circa = tot_dk_pk = tot_all3 = tot_mdk = tot_mcirca = tot_mpk = 0

    for r in rows:
        season = int(r[0])
        total, dk, circa, pk, dk_circa, dk_pk, circa_pk, all3, mdk, mcirca, mpk = r[1:]
        tot_games += total
        tot_dk += dk
        tot_circa += circa
        tot_pk += pk
        tot_dk_circa += dk_circa
        tot_dk_pk += dk_pk
        tot_all3 += all3
        tot_mdk += mdk
        tot_mcirca += mcirca
        tot_mpk += mpk
        print(f"{season:<8} | {total:<6} | {dk:<6} | {circa:<6} | {pk:<6} | {dk_circa:<9} | {dk_pk:<6} | {all3:<6} | {mdk:<8} | {mcirca:<11} | {mpk:<8}")

    print("-" * 110)
    print(f"{'TOTAL':<8} | {tot_games:<6} | {tot_dk:<6} | {tot_circa:<6} | {tot_pk:<6} | {tot_dk_circa:<9} | {tot_dk_pk:<6} | {tot_all3:<6} | {tot_mdk:<8} | {tot_mcirca:<11} | {tot_mpk:<8}")
    print("=" * 110)


if __name__ == "__main__":
    run_maintenance()
