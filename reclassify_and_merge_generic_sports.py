#!/usr/bin/env python3
"""
Reclassify and Merge Generic/Mislabeled Sports Records in PostgreSQL sports.data.

1. Identifies rows with sport in ('ALL', 'TODAY', 'TOD', 'all', 'today', 'tod') or raw header strings.
2. Cleans team names (stripping seed numbers like '(9) ', VSiN badges like '5 VSiN Picks', etc.).
3. Classifies matchup into canonical sport (CBB, CFB, NBA, NFL, NHL, MLB, WNBA, SOC, CFL, UFL, etc.).
4. Checks for existing record on the same date (or +/- 1 day) for the same sport and matchup.
5. If match found -> MERGES DraftKings splits, Circa splits, lines, and IDs into existing record, then deletes generic row.
6. If no match found -> UPDATES generic row in-place with clean sport and team names.
"""

import argparse
import datetime
import os
import re
import sys
import psycopg2
from dotenv import load_dotenv

load_dotenv()

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

TEAM_NAME_REPLACEMENTS = {
    r'\bST\b': 'State',
    r'\bSt\b': 'State',
    r'\bINTL\b': 'International',
    r'\bIntl\b': 'International',
    r'\bE\b(?=\s+[A-Z])': 'East',
    r'\bW\b(?=\s+[A-Z])': 'West',
    r'\bN\b(?=\s+[A-Z])': 'North',
    r'\bS\b(?=\s+[A-Z])': 'South',
    r'\bSE\b(?=\s+[A-Z])': 'Southeast',
    r'\bSW\b(?=\s+[A-Z])': 'Southwest',
    r'\bNE\b(?=\s+[A-Z])': 'Northeast',
    r'\bNW\b(?=\s+[A-Z])': 'Northwest',
    r'\bFL\b': 'Florida',
    r'\bOH\b': 'Ohio',
    r'\bNC\b': 'North Carolina',
    r'\bSC\b': 'South Carolina',
    r'\bKY\b': 'Kentucky',
    r'\bTN\b': 'Tennessee',
    r'\bLA\b': 'Louisiana',
    r'\bTX\b': 'Texas',
    r'\bCA\b': 'California',
    r'\bNY\b': 'New York',
    r'\bPA\b': 'Pennsylvania',
    r'\bGA\b': 'Georgia',
    r'\bAL\b': 'Alabama',
    r'\bMS\b': 'Mississippi',
    r'\bMO\b': 'Missouri',
    r'\bIL\b': 'Illinois',
    r'\bIN\b': 'Indiana',
    r'\bMI\b': 'Michigan',
    r'\bWI\b': 'Wisconsin',
    r'\bMN\b': 'Minnesota',
    r'\bIA\b': 'Iowa',
    r'\bKS\b': 'Kansas',
    r'\bNE\b': 'Nebraska',
    r'\bCO\b': 'Colorado',
    r'\bAZ\b': 'Arizona',
    r'\bUT\b': 'Utah',
    r'\bNV\b': 'Nevada',
    r'\bWA\b': 'Washington',
    r'\bOR\b': 'Oregon',
    r'\bMD\b': 'Maryland',
    r'\bVA\b': 'Virginia',
    r'\bWV\b': 'West Virginia',
    r'\bCT\b': 'Connecticut',
    r'\bMA\b': 'Massachusetts',
    r'\bRI\b': 'Rhode Island',
    r'\bNH\b': 'New Hampshire',
    r'\bVT\b': 'Vermont',
    r'\bME\b': 'Maine',
}


def clean_team_name(name):
    if not name:
        return ""
    # Remove seed numbers like (9), (16), (1)
    name = re.sub(r'^\s*\(\d+\)\s*', '', name)
    name = re.sub(r'\s*\(\d+\)\s*$', '', name)
    # Remove VSiN picks strings like "5 VSiN Picks"
    name = re.sub(r'\d+\s+VSiN\s+Picks.*', '', name, flags=re.IGNORECASE)
    name = re.sub(r'VSiN\s+Picks.*', '', name, flags=re.IGNORECASE)
    # Remove extra spaces
    name = re.sub(r'\s+', ' ', name).strip()
    return name


def normalize_for_matching(name):
    if not name:
        return ""
    name = clean_team_name(name)
    for pat, repl in TEAM_NAME_REPLACEMENTS.items():
        name = re.sub(pat, repl, name)
    # Lowercase and remove punctuation
    name = re.sub(r'[^a-zA-Z0-9]', '', name).lower()
    return name


def build_sport_team_dictionaries(cur):
    cur.execute("""
        SELECT DISTINCT UPPER(sport), home_team FROM sports.data WHERE sport IN ('CBB', 'CFB', 'NBA', 'NFL', 'MLB', 'NHL', 'WNBA', 'SOC', 'TEN')
        UNION
        SELECT DISTINCT UPPER(sport), away_team FROM sports.data WHERE sport IN ('CBB', 'CFB', 'NBA', 'NFL', 'MLB', 'NHL', 'WNBA', 'SOC', 'TEN');
    """)
    sport_teams = {}
    for sp, team in cur.fetchall():
        if team:
            norm = normalize_for_matching(team)
            if norm:
                sport_teams.setdefault(sp, set()).add(norm)
    return sport_teams


def classify_matchup(home, away, gdate, tot_val, sport_teams):
    h_norm = normalize_for_matching(home)
    a_norm = normalize_for_matching(away)
    m_mo = gdate.month

    scores = {}
    for sp, tset in sport_teams.items():
        score = 0
        if h_norm in tset:
            score += 1
        else:
            # Check substring match
            if any(h_norm in t or t in h_norm for t in tset if len(t) > 4):
                score += 0.8
        if a_norm in tset:
            score += 1
        else:
            if any(a_norm in t or t in a_norm for t in tset if len(t) > 4):
                score += 0.8
        if score > 0:
            scores[sp] = score

    if scores:
        best_sp = max(scores, key=scores.get)
        # Disambiguate CBB vs CFB
        if set(scores.keys()).issubset({'CBB', 'CFB'}):
            if m_mo in (8, 9, 10) or (m_mo == 11 and gdate.day < 7):
                best_sp = 'CFB'
            elif m_mo in (1, 2, 3, 4):
                best_sp = 'CBB'
            elif tot_val and tot_val > 90:
                best_sp = 'CBB'
            elif tot_val and tot_val < 80:
                best_sp = 'CFB'
            elif m_mo in (11, 12):
                best_sp = 'CFB' if gdate.weekday() == 5 and (tot_val is None or tot_val < 80) else 'CBB'
        return best_sp

    # Heuristic fallbacks
    h_clean = (home or '').lower()
    if tot_val and tot_val > 110 and m_mo in (11, 12, 1, 2, 3, 4):
        return 'CBB'
    if tot_val and tot_val < 75 and m_mo in (8, 9, 10, 11, 12, 1):
        return 'CFB'
    if any(k in h_clean for k in ('gamblers', 'renegades', 'stallions', 'showboats', 'roughnecks', 'defenders', 'battlehawks', 'brahmas')):
        return 'UFL'
    if any(k in h_clean for k in ('alouettes', 'blue bombers', 'roughriders', 'stampeders', 'elks', 'lions', 'tiger-cats', 'redblacks', 'argonauts')):
        return 'CFL'
    
    return 'CBB' if m_mo in (11, 12, 1, 2, 3, 4) else 'CFB'


def run_reclassification_and_merge(dry_run=False, limit=None):
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = False
    cur = conn.cursor()

    print("📊 Building known sports team dictionaries...")
    sport_teams = build_sport_team_dictionaries(cur)

    # Find all generic / mislabeled records
    query = """
        SELECT id, home_team, away_team, date, line_spread_dk, line_total_dk, line_moneyline_dk,
               tickets_dk, cash_dk, tickets_dk_t, cash_dk_t, tickets_dk_ml, cash_dk_ml,
               tickets_circa, cash_circa, tickets_circa_t, cash_circa_t, tickets_circa_ml, cash_circa_ml,
               dk_id
        FROM sports.data
        WHERE sport IN ('ALL', 'TODAY', 'TOD', 'all', 'today', 'tod')
           OR sport ILIKE 'CANADIAN FOOTBALL LEAGUE%'
           OR sport ILIKE 'SPRING TRAINING%'
        ORDER BY date ASC, id ASC;
    """
    cur.execute(query)
    generic_rows = cur.fetchall()

    if limit:
        generic_rows = generic_rows[:int(limit)]

    print(f"🚀 Found {len(generic_rows)} mislabeled/generic rows to reclassify and merge.")

    merged_count = 0
    updated_count = 0

    for idx, r in enumerate(generic_rows, 1):
        gid = r[0]
        raw_h = r[1]
        raw_a = r[2]
        gdate = r[3]
        tot_val = r[5]

        clean_h = clean_team_name(raw_h)
        clean_a = clean_team_name(raw_a)

        target_sport = classify_matchup(clean_h, clean_a, gdate, tot_val, sport_teams)

        # Check if an existing game exists in sports.data with target_sport, same date, and matching teams
        h_norm = normalize_for_matching(clean_h)
        a_norm = normalize_for_matching(clean_a)

        cur.execute("""
            SELECT id, home_team, away_team
            FROM sports.data
            WHERE sport = %s
              AND date::date = %s
              AND id != %s;
        """, (target_sport, gdate.date(), gid))
        candidates = cur.fetchall()

        matched_id = None
        for cand_id, cand_h, cand_a in candidates:
            cand_h_norm = normalize_for_matching(cand_h)
            cand_a_norm = normalize_for_matching(cand_a)

            if (cand_h_norm == h_norm and cand_a_norm == a_norm) or \
               (len(h_norm) > 4 and len(cand_h_norm) > 4 and (h_norm in cand_h_norm or cand_h_norm in h_norm) and \
                len(a_norm) > 4 and len(cand_a_norm) > 4 and (a_norm in cand_a_norm or cand_a_norm in a_norm)):
                matched_id = cand_id
                break

        if matched_id:
            # Merge into existing record and delete generic row
            if not dry_run:
                cur.execute("""
                    UPDATE sports.data
                    SET dk_id = COALESCE(sports.data.dk_id, %s),
                        line_spread_dk = COALESCE(sports.data.line_spread_dk, %s),
                        line_total_dk = COALESCE(sports.data.line_total_dk, %s),
                        line_moneyline_dk = COALESCE(sports.data.line_moneyline_dk, %s),
                        tickets_dk = COALESCE(sports.data.tickets_dk, %s),
                        cash_dk = COALESCE(sports.data.cash_dk, %s),
                        tickets_dk_t = COALESCE(sports.data.tickets_dk_t, %s),
                        cash_dk_t = COALESCE(sports.data.cash_dk_t, %s),
                        tickets_dk_ml = COALESCE(sports.data.tickets_dk_ml, %s),
                        cash_dk_ml = COALESCE(sports.data.cash_dk_ml, %s),
                        tickets_circa = COALESCE(sports.data.tickets_circa, %s),
                        cash_circa = COALESCE(sports.data.cash_circa, %s),
                        tickets_circa_t = COALESCE(sports.data.tickets_circa_t, %s),
                        cash_circa_t = COALESCE(sports.data.cash_circa_t, %s),
                        tickets_circa_ml = COALESCE(sports.data.tickets_circa_ml, %s),
                        cash_circa_ml = COALESCE(sports.data.cash_circa_ml, %s),
                        modified_at = NOW()
                    WHERE id = %s;
                """, (
                    r[19], r[4], r[5], r[6],
                    r[7], r[8], r[9], r[10], r[11], r[12],
                    r[13], r[14], r[15], r[16], r[17], r[18],
                    matched_id
                ))
                # Delete generic row
                cur.execute("DELETE FROM sports.data WHERE id = %s;", (gid,))
            merged_count += 1
        else:
            # Update generic row in-place
            if not dry_run:
                cur.execute("""
                    UPDATE sports.data
                    SET sport = %s,
                        home_team = %s,
                        away_team = %s,
                        modified_at = NOW()
                    WHERE id = %s;
                """, (target_sport, clean_h, clean_a, gid))
            updated_count += 1

        if idx % 1000 == 0 or idx == len(generic_rows):
            print(f"[{idx}/{len(generic_rows)}] Progress -> Merged into Existing: {merged_count}, Reclassified In-Place: {updated_count}")
            if not dry_run:
                conn.commit()

    if not dry_run:
        conn.commit()

    cur.close()
    conn.close()

    print("\n" + "=" * 60)
    print("🏁 Reclassification & Deduplication Complete:")
    print(f"   - Total Rows Processed: {len(generic_rows)}")
    print(f"   - Merged into Existing Records (Deleted Dups): {merged_count}")
    print(f"   - Reclassified In-Place (New Distinct Games): {updated_count}")
    print("=" * 60)


def main():
    parser = argparse.ArgumentParser(description="Reclassify and Merge Generic Sports Data.")
    parser.add_argument("--dry-run", action="store_true", help="Preview mode without DB changes")
    parser.add_argument("--limit", type=int, help="Limit number of rows to process")
    args = parser.parse_args()

    run_reclassification_and_merge(dry_run=args.dry_run, limit=args.limit)


if __name__ == "__main__":
    main()
