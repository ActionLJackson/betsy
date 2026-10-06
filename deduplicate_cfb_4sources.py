#!/usr/bin/env python3
"""
deduplicate_cfb_4sources.py

Deduplicates and unifies College Football (CFB) games across all 4 sources:
1. DraftKings (splits, lines, juice, date-formatted dk_id)
2. Circa (splits, juice)
3. Pikkit (splits, volume, line movement from local cache pikkit_splits/ncaafb.csv)
4. SportsBettingDime (splits, lines, sbd_id)

Preserves all data, cleans team names (removes rankings like '(#15)'),
remaps temp.picks and child foreign keys, and removes duplicate rows.
"""

import argparse
import csv
import datetime
import os
import re
import sys
from collections import defaultdict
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

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

# Child tables referencing sports.data(id)
FK_REFERENCES = [
    ("temp", "picks", "sports_data_id"),
    ("sports", "health_grades", "sports_data_id"),
    ("sports", "health_grades_gametime", "sports_data_id"),
    ("public", "sports_liveinplayanalysis", "sports_data_id"),
    ("public", "sports_gameanalysissnapshot", "sports_data_id"),
    ("public", "sports_gamedatarefresh", "sports_data_id"),
    ("public", "sports_automatedpickalert", "sports_data_id"),
    ("public", "sports_consensusprediction", "sports_data_id"),
    ("sports", "predictions", "game_id"),
]


def load_cfb_resources(cur):
    """Load team translations and alias mappings."""
    cur.execute("SELECT raw_name, translated_name FROM sports.team_translations WHERE sport = 'CFB';")
    db_trans = {}
    for r, t in cur.fetchall():
        db_trans[r.lower().strip()] = t.strip()
        db_trans[t.lower().strip()] = t.strip()

    try:
        from cfb_team_map import CFB_CUSTOM_MAP
    except ImportError:
        CFB_CUSTOM_MAP = {}

    alias_to_code = {}
    for code, aliases in CFB_CUSTOM_MAP.items():
        all_a = set([code.lower()] + [a.lower().strip() for a in aliases])
        for a1 in list(all_a):
            for a2 in list(all_a):
                if a1 != a2 and len(a1) >= 3 and len(a2) >= 3 and not (' ' in a1 and ' ' in a2):
                    all_a.add(f"{a1} {a2}")
        for a in all_a:
            alias_to_code[a] = code
            clean_a = re.sub(r'[^a-z0-9]', '', a)
            if clean_a:
                alias_to_code[clean_a] = code

    return db_trans, alias_to_code


EXPANSIONS = {
    'st': 'state', 'st.': 'state',
    'w': 'western', 'w.': 'western',
    'e': 'eastern', 'e.': 'eastern',
    'n': 'northern', 'n.': 'northern',
    's': 'southern', 's.': 'southern',
    'so': 'southern', 'so.': 'southern',
    'c': 'central', 'c.': 'central',
    'mid': 'middle', 'mid.': 'middle',
    'fl': 'florida', 'fl.': 'florida',
    'ga': 'georgia', 'ga.': 'georgia',
    'tenn': 'tennessee', 'tenn.': 'tennessee',
    'mass': 'massachusetts', 'mass.': 'massachusetts',
    'conn': 'connecticut', 'conn.': 'connecticut',
    'app': 'appalachian', 'app.': 'appalachian',
    'wash': 'washington', 'wash.': 'washington',
    'mich': 'michigan', 'mich.': 'michigan',
    'wisc': 'wisconsin', 'wis': 'wisconsin', 'wis.': 'wisconsin',
    'minn': 'minnesota', 'minn.': 'minnesota',
    'neb': 'nebraska', 'neb.': 'nebraska',
    'okla': 'oklahoma', 'okla.': 'oklahoma',
    'ore': 'oregon', 'ore.': 'oregon',
    'penn': 'pennsylvania', 'penn.': 'pennsylvania',
    'upenn': 'pennsylvania',
    'colo': 'colorado', 'colo.': 'colorado',
    'ariz': 'arizona', 'ariz.': 'arizona',
    'cal': 'california', 'cal.': 'california',
    'la': 'louisiana', 'la.': 'louisiana',
    'va': 'virginia', 'va.': 'virginia',
    'nc': 'north carolina', 'nc.': 'north carolina',
    'sc': 'south carolina', 'sc.': 'south carolina',
    'intl': 'international', 'intl.': 'international',
    'ccsu': 'central connecticut state',
    'mtsu': 'middle tennessee state',
    'utrgv': 'ut rio grande valley',
    'utep': 'texas el paso',
    'utsa': 'texas san antonio',
    'ucf': 'central florida',
    'usf': 'south florida',
    'fau': 'florida atlantic',
    'fiu': 'florida international',
    'smu': 'southern methodist',
    'tcu': 'texas christian',
    'byu': 'brigham young',
    'lsu': 'louisiana state',
    'ualbany': 'albany',
}


def clean_team_name_raw(name):
    if not name:
        return ""
    clean = re.sub(r'\(#\d+\)', '', name).strip()
    clean = re.sub(r'\[.*?\]', '', clean).strip()
    clean = re.sub(r'^\d+\s+', '', clean).strip()  # Strip leading rank e.g. "6 Ohio State"
    clean = re.sub(r'\b(college|university)\b', '', clean, flags=re.IGNORECASE)
    clean = re.sub(r'\(ohio\)', '', clean, flags=re.IGNORECASE)
    clean = re.sub(r'\(oh\)', '', clean, flags=re.IGNORECASE)
    # If "Miami Ohio" -> "Miami" (Miami of Ohio)
    clean = re.sub(r'\bmiami\s+ohio\b', 'miami', clean, flags=re.IGNORECASE)
    clean = re.sub(r'\s+', ' ', clean)
    return clean.strip()



def get_canonical_code(name, db_trans, alias_to_code):
    if not name:
        return None
    clean = clean_team_name_raw(name).lower()
    if clean in db_trans:
        clean = db_trans[clean].lower()
    if clean in alias_to_code:
        return alias_to_code[clean]
    clean_k = re.sub(r'[^a-z0-9]', '', clean)
    if clean_k in alias_to_code:
        return alias_to_code[clean_k]

    # Try token expansions
    tokens = clean.split()
    norm_tokens = []
    for t in tokens:
        norm_tokens.append(EXPANSIONS.get(t, t))
    clean_norm = " ".join(norm_tokens)
    if clean_norm in alias_to_code:
        return alias_to_code[clean_norm]
    clean_norm_k = re.sub(r'[^a-z0-9]', '', clean_norm)
    if clean_norm_k in alias_to_code:
        return alias_to_code[clean_norm_k]

    return None


def normalize_fallback(name, db_trans):
    clean = clean_team_name_raw(name).lower()
    if clean in db_trans:
        clean = db_trans[clean].lower()
    tokens = clean.split()
    norm_tokens = []
    for t in tokens:
        norm_tokens.append(EXPANSIONS.get(t, t))
    return " ".join(norm_tokens)



def teams_match(t1, t2, db_trans, alias_to_code):
    c1 = get_canonical_code(t1, db_trans, alias_to_code)
    c2 = get_canonical_code(t2, db_trans, alias_to_code)
    if c1 and c2:
        return c1 == c2

    n1 = normalize_fallback(t1, db_trans)
    n2 = normalize_fallback(t2, db_trans)
    if n1 == n2:
        return True

    t1_tokens = set(n1.split())
    t2_tokens = set(n2.split())
    for mod_group in [
        ['southern', 'south'],
        ['northern', 'north'],
        ['eastern', 'east'],
        ['western', 'west'],
    ]:
        has_1 = any(m in t1_tokens for m in mod_group)
        has_2 = any(m in t2_tokens for m in mod_group)
        if has_1 != has_2:
            return False

    return fuzz.token_set_ratio(n1, n2) >= 75 and fuzz.token_sort_ratio(n1, n2) >= 55


def clean_display_team_name(name):
    """Clean ranking or bracket artifacts from team name for display."""
    if not name:
        return name
    clean = re.sub(r'\(#\d+\)', '', name).strip()
    clean = re.sub(r'\[.*?\]', '', clean).strip()
    clean = re.sub(r'\s+', ' ', clean)
    return clean


def get_all_columns(cur):
    cur.execute("""
        SELECT column_name 
        FROM information_schema.columns 
        WHERE table_schema = 'sports' AND table_name = 'data'
          AND column_name NOT IN ('id', 'created_at')
        ORDER BY ordinal_position;
    """)
    return [r[0] for r in cur.fetchall()]


def load_cached_pikkit_csv(filepath="pikkit_splits/ncaafb.csv"):
    if not os.path.exists(filepath):
        print(f"Warning: {filepath} not found.")
        return []
    with open(filepath, "r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def deduplicate_cfb(target_date="2026-09-19", dry_run=False):
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = False
    cur = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)

    db_trans, alias_to_code = load_cfb_resources(cur)
    all_columns = get_all_columns(cur)
    pikkit_rows = load_cached_pikkit_csv(os.path.join(script_dir, "pikkit_splits/ncaafb.csv"))

    print(f"🏈 Starting CFB deduplication & 4-source unification for {target_date}")
    print(f"   Mode: {'DRY RUN (preview only)' if dry_run else 'LIVE EXECUTION'}")
    print(f"   Found {len(pikkit_rows)} cached Pikkit events in ncaafb.csv")

    cur.execute("""
        SELECT *
        FROM sports.data
        WHERE sport = 'CFB' AND date::date = %s::date
        ORDER BY id ASC;
    """, (target_date,))
    db_rows = cur.fetchall()
    print(f"   Initial sports.data CFB rows for {target_date}: {len(db_rows)}")

    # 1. Cluster rows into physical games
    clusters = []
    for r in db_rows:
        matched_cluster = None
        for cluster in clusters:
            for m in cluster:
                # Rule 1: Same non-empty sbd_id
                if r['sbd_id'] and m['sbd_id'] and r['sbd_id'] == m['sbd_id']:
                    matched_cluster = cluster
                    break
                # Rule 2: Same non-empty pk_id
                if r['pk_id'] and m['pk_id'] and r['pk_id'] == m['pk_id']:
                    matched_cluster = cluster
                    break
                # Rule 3: Same non-empty dk_id
                if r['dk_id'] and m['dk_id'] and r['dk_id'] == m['dk_id']:
                    matched_cluster = cluster
                    break
                # Rule 4: Matchup matches
                if teams_match(r['home_team'], m['home_team'], db_trans, alias_to_code) and \
                   teams_match(r['away_team'], m['away_team'], db_trans, alias_to_code):
                    matched_cluster = cluster
                    break
            if matched_cluster:
                break
        if matched_cluster:
            matched_cluster.append(r)
        else:
            clusters.append([r])

    print(f"   Clustered into {len(clusters)} physical games.")
    dup_clusters = [c for c in clusters if len(c) > 1]
    print(f"   Found {len(dup_clusters)} clusters containing duplicate rows to merge.")

    total_merged = 0
    total_deleted = 0
    total_picks_remapped = 0

    for idx, cluster in enumerate(clusters):
        # Choose master row
        # Scoring preference:
        # +100 if has pk_id
        # +50 if has date-formatted dk_id (YYYYMMDDCFB...)
        # +30 if has tickets_dk or tickets_circa
        # +20 if has sbd_id
        # +10 if time != 00:00:00
        # -20 if team name contains (#ranking)
        def score_row(row):
            s = 0
            if row['pk_id']: s += 100
            if row['dk_id'] and re.match(r'^\d{8}CFB', str(row['dk_id'])): s += 50
            if row['tickets_dk'] is not None or row['cash_dk'] is not None: s += 30
            if row['tickets_circa'] is not None: s += 30
            if row['sbd_id']: s += 20
            if row['date'] and row['date'].time() != datetime.time(0, 0): s += 10
            if '(#' in str(row['home_team']) or '(#' in str(row['away_team']): s -= 20
            # Tie breaker: lower ID
            s -= (row['id'] / 10000000.0)
            return s

        sorted_rows = sorted(cluster, key=score_row, reverse=True)
        master = dict(sorted_rows[0])
        master_id = master['id']
        duplicates = sorted_rows[1:]

        updates = {}
        # Clean master team names
        clean_home = clean_display_team_name(master['home_team'])
        clean_away = clean_display_team_name(master['away_team'])
        if clean_home != master['home_team']:
            updates['home_team'] = clean_home
            master['home_team'] = clean_home
        if clean_away != master['away_team']:
            updates['away_team'] = clean_away
            master['away_team'] = clean_away

        # Merge fields from duplicates
        dup_ids = []
        for dup in duplicates:
            d_id = dup['id']
            dup_ids.append(d_id)

            for col in all_columns:
                m_val = master.get(col)
                d_val = dup.get(col)

                is_m_empty = (m_val is None) or (isinstance(m_val, str) and m_val.strip() == "")
                is_d_present = (d_val is not None) and not (isinstance(d_val, str) and d_val.strip() == "")

                if is_m_empty and is_d_present:
                    updates[col] = d_val
                    master[col] = d_val

            # Special case: upgrade numeric dk_id to date-formatted dk_id
            if dup.get('dk_id') and re.match(r'^\d{8}CFB', str(dup['dk_id'])):
                if not master.get('dk_id') or not re.match(r'^\d{8}CFB', str(master['dk_id'])):
                    updates['dk_id'] = dup['dk_id']
                    master['dk_id'] = dup['dk_id']

            # Special case: use real kickoff time if master had 00:00:00
            m_dt = master.get('date')
            d_dt = dup.get('date')
            if m_dt and d_dt and m_dt.time() == datetime.time(0, 0) and d_dt.time() != datetime.time(0, 0):
                updates['date'] = d_dt
                master['date'] = d_dt

        # Check if any cached Pikkit data matches this game
        if pikkit_rows:
            matched_pk = None
            for pr in pikkit_rows:
                if master.get('pk_id') and master['pk_id'] == pr['event_id']:
                    matched_pk = pr
                    break
                if teams_match(master['home_team'], pr['home_team'], db_trans, alias_to_code) and \
                   teams_match(master['away_team'], pr['road_team'], db_trans, alias_to_code):
                    matched_pk = pr
                    break

            if matched_pk:
                pk_updates = {
                    'pk_id': matched_pk['event_id'],
                    'tickets_pk': int(matched_pk['home_spread_bet_pct']) if matched_pk.get('home_spread_bet_pct') else None,
                    'cash_pk': int(matched_pk['home_spread_handle_pct']) if matched_pk.get('home_spread_handle_pct') else None,
                    'tickets_pk_ml': int(matched_pk['home_bet_pct']) if matched_pk.get('home_bet_pct') else None,
                    'cash_pk_ml': int(matched_pk['home_handle_pct']) if matched_pk.get('home_handle_pct') else None,
                    'tickets_pk_t': int(matched_pk['over_total_bet_pct']) if matched_pk.get('over_total_bet_pct') else None,
                    'cash_pk_t': int(matched_pk['over_total_handle_pct']) if matched_pk.get('over_total_handle_pct') else None,
                    'total_wagered_pk': float(matched_pk['total_wagered']) if matched_pk.get('total_wagered') else None,
                    'num_bets_pk': int(matched_pk['num_picks']) if matched_pk.get('num_picks') else None,
                    'close_spread_pk': float(matched_pk['spread']) if matched_pk.get('spread') else None,
                    'close_total_pk': float(matched_pk['total_line']) if matched_pk.get('total_line') else None,
                    'close_ml_pk': float(matched_pk['moneyline_home_line']) if matched_pk.get('moneyline_home_line') else None,
                    'lm_spread_change_pk': round(float(matched_pk['lm_spread_change']) * 100.0, 1) if matched_pk.get('lm_spread_change') else None,
                    'lm_total_change_pk': round(float(matched_pk['lm_total_change']) * 100.0, 1) if matched_pk.get('lm_total_change') else None,
                    'lm_ml_change_pk': round(float(matched_pk['lm_ml_change']) * 100.0, 1) if matched_pk.get('lm_ml_change') else None,
                }
                for k, v in pk_updates.items():
                    if v is not None and (master.get(k) is None or master.get(k) != v):
                        updates[k] = v
                        master[k] = v

        if dup_ids or updates:
            up_str = f"updates={list(updates.keys())}" if updates else "no new fields"
            dup_str = f"merging {len(dup_ids)} duplicates ({dup_ids})" if dup_ids else "no duplicates"
            print(f"[{idx+1}/{len(clusters)}] Master #{master_id}: {master['away_team']} @ {master['home_team']} -> {dup_str} | {up_str}")

        if not dry_run:
            # 1. Apply updates to master
            if updates:
                set_clauses = [f"{col} = %({col})s" for col in updates.keys()]
                sql = f"UPDATE sports.data SET {', '.join(set_clauses)}, modified_at = NOW() WHERE id = %(master_id)s"
                params = dict(updates)
                params['master_id'] = master_id
                cur.execute(sql, params)

            # 2. Re-point child references and delete duplicates
            if dup_ids:
                for schema, table, col in FK_REFERENCES:
                    sp_name = f"sp_{table}_{master_id}".replace(".", "_")
                    cur.execute(f"SAVEPOINT {sp_name};")
                    try:
                        cur.execute(
                            f"UPDATE {schema}.{table} SET {col} = %s WHERE {col} = ANY(%s);",
                            (master_id, dup_ids)
                        )
                        cur.execute(f"RELEASE SAVEPOINT {sp_name};")
                    except Exception:
                        cur.execute(f"ROLLBACK TO SAVEPOINT {sp_name};")
                        for dup_id in dup_ids:
                            sp_sub = f"sp_{table}_{dup_id}".replace(".", "_")
                            cur.execute(f"SAVEPOINT {sp_sub};")
                            try:
                                cur.execute(
                                    f"UPDATE {schema}.{table} SET {col} = %s WHERE {col} = %s;",
                                    (master_id, dup_id)
                                )
                                cur.execute(f"RELEASE SAVEPOINT {sp_sub};")
                            except Exception:
                                cur.execute(f"ROLLBACK TO SAVEPOINT {sp_sub};")
                                cur.execute(
                                    f"DELETE FROM {schema}.{table} WHERE {col} = %s;",
                                    (dup_id,)
                                )

                # Clear unique constraints on dup rows before deletion
                cur.execute(
                    "UPDATE sports.data SET rot = NULL, pk_id = NULL, dk_id = NULL, sbd_id = NULL, date = '1970-01-01 00:00:00' WHERE id = ANY(%s);",
                    (dup_ids,)
                )
                cur.execute("DELETE FROM sports.data WHERE id = ANY(%s);", (dup_ids,))


        if dup_ids:
            total_deleted += len(dup_ids)
            total_merged += 1

    if not dry_run:

        conn.commit()
        print(f"\n✅ CFB deduplication committed successfully!")
        print(f"   Total master games merged: {total_merged}")
        print(f"   Total duplicate rows deleted: {total_deleted}")

        # Run compute_gaps.sql
        print("\n🔄 Recomputing consensus gaps (compute_gaps.sql)...")
        gaps_path = os.path.join(script_dir, "compute_gaps.sql")
        if os.path.exists(gaps_path):
            with open(gaps_path, "r", encoding="utf-8") as f:
                cur.execute(f.read())
            conn.commit()
            print("   ✅ Consensus gaps recomputed.")
    else:
        print(f"\n[DRY RUN] Preview complete. {total_deleted} rows would be deleted across {total_merged} merged clusters.")

    # Final stats
    cur.execute("""
        SELECT 
            COUNT(*) as total_games,
            COUNT(CASE WHEN tickets_dk IS NOT NULL OR cash_dk IS NOT NULL OR dk_id IS NOT NULL THEN 1 END) as has_dk,
            COUNT(CASE WHEN tickets_circa IS NOT NULL OR cash_circa IS NOT NULL THEN 1 END) as has_circa,
            COUNT(CASE WHEN tickets_sbd IS NOT NULL OR cash_sbd IS NOT NULL OR sbd_id IS NOT NULL THEN 1 END) as has_sbd,
            COUNT(CASE WHEN tickets_pk IS NOT NULL OR cash_pk IS NOT NULL OR pk_id IS NOT NULL THEN 1 END) as has_pk,
            COUNT(CASE WHEN (tickets_dk IS NOT NULL OR cash_dk IS NOT NULL OR dk_id IS NOT NULL)
                        AND (tickets_circa IS NOT NULL OR cash_circa IS NOT NULL)
                        AND (tickets_sbd IS NOT NULL OR cash_sbd IS NOT NULL OR sbd_id IS NOT NULL)
                        AND (tickets_pk IS NOT NULL OR cash_pk IS NOT NULL OR pk_id IS NOT NULL) THEN 1 END) as has_all_4
        FROM sports.data
        WHERE sport = 'CFB' AND date::date = %s::date;
    """, (target_date,))
    stats = cur.fetchone()
    print("\n" + "=" * 80)
    print(f"📊 CFB Board Status for {target_date} after deduplication:")
    print(f"   Total Games : {stats['total_games']}")
    print(f"   Has DK      : {stats['has_dk']}")
    print(f"   Has Circa   : {stats['has_circa']}")
    print(f"   Has SBD     : {stats['has_sbd']}")
    print(f"   Has Pikkit  : {stats['has_pk']}")
    print(f"   Has ALL 4   : {stats['has_all_4']}")
    print("=" * 80)

    cur.close()
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Deduplicate CFB board into 4-source unified records")
    parser.add_argument("--date", default="2026-09-19", help="Target date (default: 2026-09-19)")
    parser.add_argument("--dry-run", action="store_true", help="Preview merges without modifying database")
    args = parser.parse_args()

    deduplicate_cfb(target_date=args.date, dry_run=args.dry_run)
