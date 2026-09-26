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
                INSERT INTO sports.tennis
                SELECT * FROM moved
                ON CONFLICT (id) DO UPDATE SET
                    modified_at = EXCLUDED.modified_at;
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
