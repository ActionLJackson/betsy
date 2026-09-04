#!/usr/bin/env python3
"""
Deduplicate sports.data rows by merging unseeded rows (dk_id IS NULL)
into their corresponding DraftKings-seeded target rows (dk_id IS NOT NULL).

Rules:
1. Copy any missing fields (splits, scores, lines, IDs) into the dk_id target row.
2. NEVER overwrite existing non-NULL data on the target row.
3. Remap all foreign keys pointing to the duplicate row before deletion.
4. Delete the unseeded duplicate row.
5. Pass --dry-run to preview changes. Remove --dry-run to execute and commit.
"""

import argparse
import os
import re
import sys
from datetime import datetime
import psycopg2
import psycopg2.extras
from thefuzz import fuzz
from dotenv import load_dotenv

# Load env
script_dir = os.path.dirname(os.path.realpath(__file__))
for env_file in [".env.local", ".env", "env.txt"]:
    path = os.path.join(script_dir, env_file)
    if os.path.exists(path):
        load_dotenv(path)

DB_DSN = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")

# Known foreign key / reference tables that point to sports.data(id)
FK_REFERENCES = [
    ("sports", "health_grades", "sports_data_id"),
    ("sports", "health_grades_gametime", "sports_data_id"),
    ("public", "sports_liveinplayanalysis", "sports_data_id"),
    ("public", "sports_gameanalysissnapshot", "sports_data_id"),
    ("public", "sports_gamedatarefresh", "sports_data_id"),
    ("public", "sports_automatedpickalert", "sports_data_id"),
    ("public", "sports_consensusprediction", "sports_data_id"),
    ("sports", "predictions", "game_id"),
]


def load_team_translations(cur):
    try:
        cur.execute("SELECT UPPER(sport), raw_name, translated_name FROM sports.team_translations;")
        translations = {}
        for sp, raw_n, trans_n in cur.fetchall():
            translations[(sp, raw_n.lower().strip())] = trans_n.strip()
            translations[('', raw_n.lower().strip())] = trans_n.strip()
            if (sp, trans_n.lower().strip()) not in translations:
                translations[(sp, trans_n.lower().strip())] = raw_n.strip()
            if ('', trans_n.lower().strip()) not in translations:
                translations[('', trans_n.lower().strip())] = raw_n.strip()
        return translations
    except Exception:
        return {}


def norm_team(sp, name, translations):
    if not name:
        return ''
    n = name.lower().strip()
    sp_u = (sp or '').upper()
    return translations.get((sp_u, n), translations.get(('', n), n))


def get_mergeable_columns(cur):
    cur.execute("""
        SELECT column_name, data_type 
        FROM information_schema.columns 
        WHERE table_schema = 'sports' AND table_name = 'data'
          AND column_name NOT IN ('id', 'dk_id', 'created_at')
        ORDER BY ordinal_position;
    """)
    return [r[0] for r in cur.fetchall()]


def teams_compatible(t1, t2):
    t1_tokens = set(t1.lower().replace('-', ' ').replace('.', '').split())
    t2_tokens = set(t2.lower().replace('-', ' ').replace('.', '').split())
    
    # Check conflicting geographic modifiers to prevent South Alabama matching Alabama, etc.
    for mod_group in [
        ['south', 'southern', 's'],
        ['north', 'northern', 'n'],
        ['east', 'eastern', 'e'],
        ['west', 'western', 'w'],
    ]:
        has_t1 = any(m in t1_tokens for m in mod_group)
        has_t2 = any(m in t2_tokens for m in mod_group)
        if has_t1 != has_t2:
            return False

    sort_score = fuzz.token_sort_ratio(t1, t2)
    set_score = fuzz.token_set_ratio(t1, t2)
    return set_score >= 75 and sort_score >= 60


def find_duplicate_pairs(cur, sport_filter=None, min_year=2024):
    translations = load_team_translations(cur)

    if not sport_filter or sport_filter.upper() == "ALL":
        cur.execute("""
            SELECT DISTINCT sport 
            FROM sports.data 
            WHERE sport IS NOT NULL 
              AND date >= %s::date 
              AND (dk_id IS NOT NULL AND dk_id <> '')
            ORDER BY sport;
        """, (f"{min_year}-01-01",))
        sports = [r[0] for r in cur.fetchall()]
        all_pairs = []
        seen_d_ids = set()
        for sp in sports:
            sp_pairs = find_duplicate_pairs(cur, sport_filter=sp, min_year=min_year)
            for p in sp_pairs:
                if p["dup_id"] not in seen_d_ids:
                    seen_d_ids.add(p["dup_id"])
                    all_pairs.append(p)
        return all_pairs
    
    query = """
        SELECT s1.id, s1.sport, s1.date, s1.home_team, s1.away_team, s1.dk_id, s1.pk_id, s1.rot,
               s2.id, s2.sport, s2.date, s2.home_team, s2.away_team, s2.dk_id, s2.pk_id, s2.rot
        FROM sports.data s1
        JOIN sports.data s2 ON s1.sport = s2.sport
                           AND s2.date >= s1.date - INTERVAL '1 day'
                           AND s2.date <= s1.date + INTERVAL '1 day'
                           AND s1.id != s2.id
        WHERE (s1.dk_id IS NOT NULL AND s1.dk_id <> '')
          AND (s2.dk_id IS NULL OR s2.dk_id = '')
          AND s1.sport = %s
          AND s1.date >= %s::date
        ORDER BY s1.date ASC, s1.id ASC
    """
    params = [sport_filter, f"{min_year}-01-01"]
    
    cur.execute(query, tuple(params))
    raw_pairs = cur.fetchall()

    confirmed_pairs = []
    seen_d_ids = set()

    for r in raw_pairs:
        t_id, t_sp, t_dt, t_h, t_a, t_dk, t_pk, t_rot, d_id, d_sp, d_dt, d_h, d_a, d_dk, d_pk, d_rot = r
        if d_id in seen_d_ids:
            continue

        # If both rows have rotation numbers and they differ, they are distinct games
        if t_rot and d_rot and t_rot != d_rot:
            continue

        # For daily sports (MLB, NBA, NHL, CBB), prevent matching consecutive-day series games
        if t_sp in ['MLB', 'NBA', 'NHL', 'CBB', 'College Baseball'] and t_dt and d_dt:
            if t_dt.date() != d_dt.date() and abs((t_dt - d_dt).total_seconds()) > 28800:
                continue

        th_norm = norm_team(t_sp, t_h, translations)
        ta_norm = norm_team(t_sp, t_a, translations)
        dh_norm = norm_team(d_sp, d_h, translations)
        da_norm = norm_team(d_sp, d_a, translations)

        # Check baseball doubleheaders
        if 'mlb' in (t_sp or '').lower():
            gm_t = '[gm' in (t_h + t_a).lower()
            gm_d = '[gm' in (d_h + d_a).lower()
            if gm_t != gm_d:
                continue

        if teams_compatible(th_norm, dh_norm) and teams_compatible(ta_norm, da_norm):
            seen_d_ids.add(d_id)
            confirmed_pairs.append({
                "target_id": t_id,
                "dup_id": d_id,
                "sport": t_sp,
                "target_date": t_dt,
                "dup_date": d_dt,
                "target_matchup": f"{t_a} @ {t_h}",
                "dup_matchup": f"{d_a} @ {d_h}",
                "target_dk": t_dk,
                "reason": "verified team matchup"
            })

    return confirmed_pairs


def merge_and_deduplicate(conn, pairs, columns, commit=False, verbose=False):
    cur = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
    
    total_merged = 0
    total_fields_copied = 0
    sports_stats = {}

    for pair in pairs:
        t_id = pair["target_id"]
        d_id = pair["dup_id"]
        sport = pair["sport"]

        # Fetch both rows in full
        cur.execute("SELECT * FROM sports.data WHERE id = %s", (t_id,))
        target_row = cur.fetchone()
        cur.execute("SELECT * FROM sports.data WHERE id = %s", (d_id,))
        dup_row = cur.fetchone()

        if not target_row or not dup_row:
            continue

        # Determine which fields to copy into target (NEVER overwrite existing non-null)
        updates = {}
        for col in columns:
            t_val = target_row[col]
            d_val = dup_row[col]

            # Consider None or empty string as missing
            is_t_empty = (t_val is None) or (isinstance(t_val, str) and t_val.strip() == "")
            is_d_present = (d_val is not None) and not (isinstance(d_val, str) and d_val.strip() == "")

            if is_t_empty and is_d_present:
                updates[col] = d_val

        # Always ensure date uses real start time if target had 00:00:00 placeholder
        t_dt = target_row["date"]
        d_dt = dup_row["date"]
        if t_dt and d_dt and t_dt.hour == 0 and t_dt.minute == 0 and (d_dt.hour != 0 or d_dt.minute != 0):
            updates["date"] = d_dt

        copied_count = len(updates)
        total_fields_copied += copied_count
        total_merged += 1
        sports_stats[sport] = sports_stats.get(sport, 0) + 1

        copied_field_names = list(updates.keys())
        if verbose or len(copied_field_names) > 0:
            fields_str = f"copied {copied_count} fields ({', '.join(copied_field_names[:5])}{'...' if len(copied_field_names) > 5 else ''})" if copied_count else "no missing fields to copy"
            print(f"[{sport}] Target #{t_id} ({pair['target_matchup']}) <- Dup #{d_id} ({pair['dup_matchup']}): {fields_str}")

        if commit:
            # 1. Remap foreign keys / referencing child tables FIRST
            for schema, table, col in FK_REFERENCES:
                try:
                    cur.execute(f"UPDATE {schema}.{table} SET {col} = %s WHERE {col} = %s", (t_id, d_id))
                except Exception:
                    # If unique constraint conflict on target, delete the orphan row
                    cur.execute(f"DELETE FROM {schema}.{table} WHERE {col} = %s", (d_id,))

            # 2. Clear unique fields on duplicate row to prevent unique_rot_date or game_date conflicts
            cur.execute("UPDATE sports.data SET rot = NULL, pk_id = NULL, date = '1970-01-01 00:00:00' WHERE id = %s", (d_id,))

            # 3. If updates includes 'rot' and/or 'date', verify it doesn't collide with another existing row
            if "rot" in updates or "date" in updates:
                new_rot = updates.get("rot", target_row["rot"])
                new_date = updates.get("date", target_row["date"])
                if new_rot is not None and new_date is not None:
                    cur.execute("""
                        SELECT id FROM sports.data 
                        WHERE rot = %s AND date = %s AND id NOT IN (%s, %s)
                        LIMIT 1;
                    """, (new_rot, new_date, t_id, d_id))
                    if cur.fetchone():
                        updates.pop("rot", None)

            if "date" in updates:
                new_date = updates["date"]
                cur.execute("""
                    SELECT id FROM sports.data 
                    WHERE home_team = %s AND away_team = %s AND date = %s AND id NOT IN (%s, %s)
                    LIMIT 1;
                """, (target_row["home_team"], target_row["away_team"], new_date, t_id, d_id))
                if cur.fetchone():
                    updates.pop("date", None)

            # 4. Update target row if there are missing fields to copy
            if updates:
                set_clauses = [f"{col} = %s" for col in updates.keys()]
                sql = f"UPDATE sports.data SET {', '.join(set_clauses)} WHERE id = %s"
                cur.execute(sql, list(updates.values()) + [t_id])

            # 5. Delete unseeded duplicate row
            cur.execute("DELETE FROM sports.data WHERE id = %s", (d_id,))

    return total_merged, total_fields_copied, sports_stats


def main():
    parser = argparse.ArgumentParser(description="Merge unseeded duplicate rows into DraftKings-seeded target rows in sports.data")
    parser.add_argument("--dry-run", action="store_true", help="Preview merges and changes without committing to DB")
    parser.add_argument("--commit", action="store_true", help=argparse.SUPPRESS)  # Supported for backwards compatibility
    parser.add_argument("--sport", default="all", help="Filter by sport abbreviation (e.g. CFB, CBB, MLB, all)")
    parser.add_argument("--min-year", type=int, default=2024, help="Earliest year to inspect (default 2024)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Show all merged pairs even if 0 fields copied")
    args = parser.parse_args()

    # If --dry-run is passed, run in dry-run mode. Otherwise, execute and commit changes.
    is_dry_run = args.dry_run
    should_commit = not is_dry_run

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = False
    
    try:
        cur = conn.cursor()
        columns = get_mergeable_columns(cur)
        print(f"Found {len(columns)} mergeable columns in sports.data.")
        print(f"Scanning for duplicates (sport={args.sport}, min_year={args.min_year})...")
        
        pairs = find_duplicate_pairs(cur, sport_filter=args.sport, min_year=args.min_year)
        print(f"\nFound {len(pairs)} confirmed duplicate pairs where target has dk_id and duplicate has NULL dk_id.\n")

        if not pairs:
            print("No duplicates found. Database is clean!")
            return 0

        mode_str = "DRY-RUN MODE (No changes made)" if is_dry_run else "COMMIT MODE (Applying changes to database)"
        print(f"=== {mode_str} ===")

        total_merged, total_fields_copied, sports_stats = merge_and_deduplicate(
            conn, pairs, columns, commit=should_commit, verbose=args.verbose
        )

        if should_commit:
            conn.commit()
            print("\n✅ Transaction committed successfully.")
        else:
            conn.rollback()
            print("\n🔍 Dry-run complete. Transaction rolled back.")

        print("\n=== Summary ===")
        print(f"Total duplicate rows {'merged & deleted' if should_commit else 'identified'}: {total_merged}")
        print(f"Total missing fields {'copied' if should_commit else 'eligible to copy'}: {total_fields_copied}")
        print(f"Breakdown by sport: {dict(sorted(sports_stats.items()))}")
        if is_dry_run:
            print("\nTo apply these merges to the database, remove --dry-run:")
            print(f"  ./deduplicate_sports_data.py --sport {args.sport}")

        return 0

    except Exception as e:
        conn.rollback()
        print(f"\n❌ Error during deduplication: {e}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
