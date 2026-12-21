#!/usr/bin/env python3
"""
archive_unlinked_tennis.py

Moves tennis games from sports.data that do not have a pk_id to the sports.tennis archive table.
Table sports.tennis mirrors the exact schema of sports.data.
Games with a pk_id remain in sports.data where live scoring and finalization are handled via Pikkit.
"""

import argparse
import os
import sys
import psycopg2
import psycopg2.extras


def get_db_connection():
    dsn = (
        os.environ.get("SPORTS_DB_DSN")
        or os.environ.get("DATABASE_URL")
        or "dbname='sports' user='postgres' host='localhost' port='5432'"
    )
    return psycopg2.connect(dsn)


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
                    tickets_pp = COALESCE(EXCLUDED.tickets_pp, t.tickets_pp),
                    cash_pp = COALESCE(EXCLUDED.cash_pp, t.cash_pp),
                    tickets_pp_t = COALESCE(EXCLUDED.tickets_pp_t, t.tickets_pp_t),
                    cash_pp_t = COALESCE(EXCLUDED.cash_pp_t, t.cash_pp_t),
                    tickets_pp_ml = COALESCE(EXCLUDED.tickets_pp_ml, t.tickets_pp_ml),
                    cash_pp_ml = COALESCE(EXCLUDED.cash_pp_ml, t.cash_pp_ml),
                    action_id = COALESCE(EXCLUDED.action_id, t.action_id),
                    tickets_a = COALESCE(EXCLUDED.tickets_a, t.tickets_a),
                    cash_a = COALESCE(EXCLUDED.cash_a, t.cash_a),
                    gap_a = COALESCE(EXCLUDED.gap_a, t.gap_a),
                    tickets_a_t = COALESCE(EXCLUDED.tickets_a_t, t.tickets_a_t),
                    cash_a_t = COALESCE(EXCLUDED.cash_a_t, t.cash_a_t),
                    tickets_a_ml = COALESCE(EXCLUDED.tickets_a_ml, t.tickets_a_ml),
                    cash_a_ml = COALESCE(EXCLUDED.cash_a_ml, t.cash_a_ml),
                    dk_id = COALESCE(EXCLUDED.dk_id, t.dk_id),
                    sbd_id = COALESCE(EXCLUDED.sbd_id, t.sbd_id),
                    home_score = COALESCE(EXCLUDED.home_score, t.home_score),
                    away_score = COALESCE(EXCLUDED.away_score, t.away_score),
                    is_final = COALESCE(EXCLUDED.is_final, t.is_final),
                    is_neutral_site = COALESCE(EXCLUDED.is_neutral_site, t.is_neutral_site),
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


def find_archived_tennis_candidates(cur, game_date, days=1):
    """
    Returns unlinked archived tennis games within +/- `days` of game_date as
    (id, home_team, away_team, date, dk_id) tuples, closest date first.
    """
    cur.execute("""
        SELECT id, home_team, away_team, date, dk_id
        FROM sports.tennis
        WHERE date::date BETWEEN %s::date - %s AND %s::date + %s
          AND (pk_id IS NULL OR trim(pk_id) = '')
        ORDER BY ABS(date::date - %s::date) ASC, id ASC
    """, (game_date, days, game_date, days, game_date))
    return cur.fetchall()


def _shared_columns(cur):
    cur.execute("""
        SELECT d.column_name
        FROM information_schema.columns d
        JOIN information_schema.columns t
          ON t.table_schema = 'sports' AND t.table_name = 'tennis' AND t.column_name = d.column_name
        WHERE d.table_schema = 'sports' AND d.table_name = 'data'
        ORDER BY d.ordinal_position
    """)
    return [r[0] for r in cur.fetchall()]


def restore_archived_tennis_game(cur, tennis_id):
    """
    Moves one archived game from sports.tennis back into sports.data (single atomic statement),
    keeping its original id. Used when Pikkit finds a matching event so pk_id can be filled in.
    If an equivalent (home_team, away_team, date) row already exists in sports.data, the archive
    row is dropped and the existing sports.data row is returned instead.

    Returns (id, home_team, away_team, date) of the sports.data row, or None on failure.
    """
    conn = cur.connection
    use_savepoint = not conn.autocommit
    try:
        if use_savepoint:
            cur.execute("SAVEPOINT restore_archived_tennis")
        cols = ", ".join(f'"{c}"' for c in _shared_columns(cur))
        cur.execute(f"""
            WITH moved AS (
                DELETE FROM sports.tennis WHERE id = %s RETURNING *
            )
            INSERT INTO sports.data ({cols})
            SELECT {cols} FROM moved
            ON CONFLICT (home_team, away_team, date) DO UPDATE SET modified_at = NOW()
            RETURNING id, home_team, away_team, date
        """, (tennis_id,))
        row = cur.fetchone()
        if use_savepoint:
            cur.execute("RELEASE SAVEPOINT restore_archived_tennis")
        return row
    except Exception as exc:
        if use_savepoint:
            cur.execute("ROLLBACK TO SAVEPOINT restore_archived_tennis")
        print(f"🎾 [archive_tennis] Failed to restore archived tennis game {tennis_id}: {exc}")
        return None


def main():
    parser = argparse.ArgumentParser(description="Archive tennis games without pk_id to sports.tennis table.")
    parser.add_argument("--dry-run", action="store_true", help="Count candidates without moving them.")
    args = parser.parse_args()

    archive_unlinked_tennis(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
