#!/usr/bin/env python3
"""
archive_unlinked_tennis.py

Moves tennis games from sports.data that do not have a pk_id to the sports.tennis archive table.
Table sports.tennis mirrors the exact schema of sports.data.
Games with a pk_id remain in sports.data where live scoring and finalization are handled via Pikkit.
"""

import argparse
import sys
import psycopg2
import psycopg2.extras


def get_db_connection():
    return psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")


def ensure_tennis_table(conn):
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS sports.tennis (
                LIKE sports.data INCLUDING ALL
            );
        """)
    conn.commit()


def archive_unlinked_tennis(conn=None, dry_run=False, verbose=True):
    close_conn = False
    if conn is None:
        conn = get_db_connection()
        close_conn = True

    try:
        ensure_tennis_table(conn)

        with conn.cursor() as cur:
            cur.execute("""
                SELECT COUNT(*) FROM sports.data
                WHERE sport IN ('TEN', 'TENNIS')
                  AND (pk_id IS NULL OR trim(pk_id) = '');
            """)
            count_to_move = cur.fetchone()[0]

            if count_to_move == 0:
                if verbose:
                    print("🎾 [archive_tennis] No unlinked tennis games found in sports.data.")
                return 0

            if verbose:
                print(f"🎾 [archive_tennis] Found {count_to_move} tennis games lacking pk_id in sports.data.")

            if dry_run:
                if verbose:
                    print("🎾 [archive_tennis] Dry run mode: skipping move.")
                return count_to_move

            cur.execute("""
                WITH moved AS (
                    DELETE FROM sports.data
                    WHERE sport IN ('TEN', 'TENNIS')
                      AND (pk_id IS NULL OR trim(pk_id) = '')
                    RETURNING *
                )
                INSERT INTO sports.tennis AS t
                SELECT * FROM moved
                ON CONFLICT (home_team, away_team, date) DO UPDATE SET
                    tickets_dk = COALESCE(EXCLUDED.tickets_dk, t.tickets_dk),
                    tickets_dk_t = COALESCE(EXCLUDED.tickets_dk_t, t.tickets_dk_t),
                    tickets_dk_ml = COALESCE(EXCLUDED.tickets_dk_ml, t.tickets_dk_ml),
                    cash_dk = COALESCE(EXCLUDED.cash_dk, t.cash_dk),
                    cash_dk_t = COALESCE(EXCLUDED.cash_dk_t, t.cash_dk_t),
                    cash_dk_ml = COALESCE(EXCLUDED.cash_dk_ml, t.cash_dk_ml),
                    tickets_circa = COALESCE(EXCLUDED.tickets_circa, t.tickets_circa),
                    tickets_circa_t = COALESCE(EXCLUDED.tickets_circa_t, t.tickets_circa_t),
                    tickets_circa_ml = COALESCE(EXCLUDED.tickets_circa_ml, t.tickets_circa_ml),
                    cash_circa = COALESCE(EXCLUDED.cash_circa, t.cash_circa),
                    cash_circa_t = COALESCE(EXCLUDED.cash_circa_t, t.cash_circa_t),
                    cash_circa_ml = COALESCE(EXCLUDED.cash_circa_ml, t.cash_circa_ml),
                    tickets_sbd = COALESCE(EXCLUDED.tickets_sbd, t.tickets_sbd),
                    cash_sbd = COALESCE(EXCLUDED.cash_sbd, t.cash_sbd),
                    dk_id = COALESCE(EXCLUDED.dk_id, t.dk_id),
                    sbd_id = COALESCE(EXCLUDED.sbd_id, t.sbd_id),
                    home_score = COALESCE(EXCLUDED.home_score, t.home_score),
                    away_score = COALESCE(EXCLUDED.away_score, t.away_score),
                    is_final = COALESCE(EXCLUDED.is_final, t.is_final),
                    status = COALESCE(EXCLUDED.status, t.status),
                    status_updated_at = COALESCE(EXCLUDED.status_updated_at, t.status_updated_at),
                    modified_at = NOW();
            """)
            moved_count = cur.rowcount
            conn.commit()

            if verbose:
                print(f"🎾 [archive_tennis] Successfully archived {moved_count} tennis games to sports.tennis.")
            return moved_count
    finally:
        if close_conn:
            conn.close()


def main():
    parser = argparse.ArgumentParser(description="Archive tennis games without pk_id to sports.tennis table.")
    parser.add_argument("--dry-run", action="store_true", help="Count candidates without moving them.")
    args = parser.parse_args()

    archive_unlinked_tennis(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
