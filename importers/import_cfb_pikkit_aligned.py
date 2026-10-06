#!/usr/bin/env python3
"""
importers/import_cfb_pikkit_aligned.py

Full Alignment & Ingestion Pipeline for College Football (CFB) Pikkit Splits & Scores.
Integrates cfb_team_map normalization so team name variations, mascots, abbreviations,
and ranked prefixes cleanly match and enrich sports.data.

Sources:
- pikkit_splits/
- pikkit_db/clean/
- ~/tmp/pikkit_db_clean/
- ~/tmp/pikkit_ncaafb.csv
"""

import argparse
import csv
import datetime as dt
import gzip
import json
import os
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo
import psycopg2
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))

from cfb_team_map import CFB_CUSTOM_MAP
from importers.import_pikkit_raw_json import parse_pikkit_json_generic, parse_single_pikkit_dict

load_dotenv()
DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

ALIAS_LIST = []
for code, aliases in CFB_CUSTOM_MAP.items():
    for a in aliases:
        ALIAS_LIST.append((a.upper(), code))
ALIAS_LIST.sort(key=lambda x: len(x[0]), reverse=True)


def normalize_cfb_team_text(text):
    if not text:
        return ""
    s = text.upper().strip()
    s = re.sub(r'^\(\d+\)\s*', '', s)
    s = re.sub(r'^\#\d+\s*', '', s)
    s = re.sub(r'\b\d+\s+PRO\s+PICKS?.*$', '', s, flags=re.IGNORECASE)
    s = re.sub(r'[^A-Z0-9\s]', ' ', s)
    s = ' '.join(s.split())
    return s


def get_cfb_team_code(text):
    s = normalize_cfb_team_text(text)
    if not s:
        return None
    for a, code in ALIAS_LIST:
        if s == a:
            return code
    for a, code in ALIAS_LIST:
        if len(a) >= 3 and (s.startswith(a + ' ') or f' {a} ' in f' {s} ' or s.endswith(' ' + a)):
            if a in ('TIGERS', 'BULLDOGS', 'WILDCATS', 'COUGARS', 'EAGLES', 'PANTHERS',
                     'AGGIES', 'OWLS', 'CARDINALS', 'BEARS', 'HAWKS', 'HUSKIES', 'RAMS',
                     'LIONS', 'RED WOLVES', 'MONARCHS', 'KNIGHTS', 'FALCONS', 'BOBCATS', 'TROJANS'):
                continue
            return code
    return s


def cfb_teams_match(t1, t2):
    if not t1 or not t2:
        return False
    c1 = get_cfb_team_code(t1)
    c2 = get_cfb_team_code(t2)
    if c1 and c2 and c1 == c2:
        return True
    n1 = normalize_cfb_team_text(t1)
    n2 = normalize_cfb_team_text(t2)
    if n1 and n2 and (n1 in n2 or n2 in n1):
        return True
    return False


def collect_cfb_pikkit_files(dirs):
    """Collects all unique CFB Pikkit JSON files across directories."""
    file_map = {}
    print(f"📂 Scanning directories for CFB Pikkit files: {dirs}...")

    for d in dirs:
        p_dir = Path(d).expanduser()
        if not p_dir.exists():
            continue
        for root, _, files in os.walk(p_dir):
            for f in files:
                if (f.endswith('.json') or f.endswith('.json.gz')) and not f.startswith('.'):
                    full_p = os.path.join(root, f)
                    key = f.replace('.json.gz', '').replace('.json', '')
                    mtime = os.path.getmtime(full_p)
                    if key not in file_map or mtime > file_map[key]['mtime']:
                        file_map[key] = {
                            'path': full_p,
                            'mtime': mtime
                        }

    print(f"✅ Found {len(file_map)} unique Pikkit JSON files in total.")
    return file_map


def parse_cfb_pikkit_csv(csv_path):
    """Parses ~/tmp/pikkit_ncaafb.csv rows into standardized records."""
    if not os.path.exists(csv_path):
        return []
    records = []
    print(f"📄 Parsing CFB Pikkit CSV: {csv_path}...")
    with open(csv_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for r in reader:
            pid = r.get('event_id')
            d_str = r.get('date')
            home = r.get('home_team')
            away = r.get('road_team')
            if not pid or not d_str or not home or not away:
                continue

            try:
                gdate = dt.datetime.strptime(d_str[:19], "%Y-%m-%d %H:%M:%S")
            except Exception:
                try:
                    gdate = dt.datetime.strptime(d_str[:10], "%Y-%m-%d")
                except Exception:
                    continue

            def safe_float(v):
                try:
                    return float(v) if v not in (None, '', 'None') else None
                except Exception:
                    return None

            def safe_int(v):
                try:
                    return int(round(float(v))) if v not in (None, '', 'None') else None
                except Exception:
                    return None

            def safe_pct(v):
                f = safe_float(v)
                return int(round(f * 100)) if f is not None else None

            home_score = safe_float(r.get('home_points'))
            away_score = safe_float(r.get('road_points'))

            records.append({
                'pk_id': pid,
                'sport': 'CFB',
                'game_date': gdate,
                'home_team': home,
                'away_team': away,
                'is_final': home_score is not None and away_score is not None,
                'home_score': home_score,
                'away_score': away_score,
                'home_reg_score': home_score,
                'away_reg_score': away_score,
                'is_overtime': False,
                'tickets_pk': safe_pct(r.get('home_spread_bet_pct')),
                'cash_pk': safe_pct(r.get('home_spread_handle_pct')),
                'tickets_pk_t': safe_pct(r.get('over_total_bet_pct')),
                'cash_pk_t': safe_pct(r.get('over_total_handle_pct')),
                'tickets_pk_ml': safe_pct(r.get('home_bet_pct')),
                'cash_pk_ml': safe_pct(r.get('home_handle_pct')),
                'total_wagered_pk': safe_float(r.get('total_wagered')),
                'num_bets_pk': safe_int(r.get('num_picks')),
                'close_spread_pk': safe_float(r.get('spread')),
                'close_total_pk': safe_float(r.get('total_line')),
                'close_ml_pk': safe_float(r.get('moneyline_home_line')),
                # Pikkit LM fractions -> percent (1 decimal), the unit sports.data stores
                'lm_spread_change_pk': (round(safe_float(r.get('lm_spread_change')) * 100.0, 1) if safe_float(r.get('lm_spread_change')) is not None else None),
                'lm_total_change_pk': (round(safe_float(r.get('lm_total_change')) * 100.0, 1) if safe_float(r.get('lm_total_change')) is not None else None),
                'lm_ml_change_pk': (round(safe_float(r.get('lm_ml_change')) * 100.0, 1) if safe_float(r.get('lm_ml_change')) is not None else None),
            })
    print(f"✅ Parsed {len(records)} records from CSV.")
    return records


def run_cfb_pikkit_aligned_ingestion(dry_run=False):
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    dirs = [
        REPO_DIR / "pikkit_splits",
        REPO_DIR / "pikkit_db/clean",
        os.path.expanduser("~/tmp/pikkit_db_clean")
    ]

    file_map = collect_cfb_pikkit_files(dirs)

    # 1. Parse JSON files
    json_records = []
    for key, item in file_map.items():
        fp = item['path']
        try:
            if fp.endswith('.gz'):
                with gzip.open(fp, 'rt', encoding='utf-8') as f:
                    raw_data = json.load(f)
            else:
                with open(fp, 'r', encoding='utf-8') as f:
                    raw_data = json.load(f)
        except Exception:
            continue

        for parsed in parse_pikkit_json_generic(raw_data):
            if parsed and parsed.get('sport') == 'CFB':
                json_records.append(parsed)

    print(f"✅ Parsed {len(json_records)} CFB JSON records.")

    # 2. Parse CSV records
    csv_records = parse_cfb_pikkit_csv(os.path.expanduser("~/tmp/pikkit_ncaafb.csv"))

    # Merge records (JSON priority over CSV)
    all_p_by_id = {}
    for r in csv_records:
        if r.get('pk_id'):
            all_p_by_id[r['pk_id']] = r
    for r in json_records:
        if r.get('pk_id'):
            all_p_by_id[r['pk_id']] = r

    all_records = list(all_p_by_id.values())
    print(f"✅ Total unique CFB Pikkit records across JSON & CSV: {len(all_records)}")

    # Pre-fetch all existing games for fast in-memory candidate matching
    print("⚡ Pre-fetching existing CFB games from sports.data...")
    cur.execute("""
        SELECT id, date, home_team, away_team, pk_id, tickets_pk, cash_pk
        FROM sports.data
        WHERE sport = 'CFB' AND date >= '2023-01-01'
        ORDER BY date ASC;
    """)
    db_games = cur.fetchall()
    print(f"✅ Loaded {len(db_games)} existing CFB games.")

    matched_count = 0
    inserted_count = 0
    skipped_count = 0

    print("🚀 Aligning and updating CFB Pikkit splits & scores...")

    for parsed in all_records:
        pid = parsed.get('pk_id')
        gdate = parsed.get('game_date')
        home = parsed.get('home_team')
        away = parsed.get('away_team')

        if not pid or not gdate or not home or not away:
            continue

        # 1. Match by pk_id
        matched_id = None
        for db_id, d_date, d_home, d_away, d_pk, d_tpk, d_cpk in db_games:
            if d_pk == pid:
                matched_id = db_id
                break

        # 2. Match by date (+/- 1 day) and team aliases
        if not matched_id and gdate:
            g_day = gdate.date()
            for db_id, d_date, d_home, d_away, d_pk, d_tpk, d_cpk in db_games:
                if d_date and abs((d_date.date() - g_day).days) <= 1:
                    if cfb_teams_match(d_home, home) and cfb_teams_match(d_away, away):
                        matched_id = db_id
                        break

        if matched_id:
            if not dry_run:
                cur.execute("""
                    UPDATE sports.data
                    SET pk_id = COALESCE(pk_id, %(pk_id)s),
                        tickets_pk = COALESCE(%(tickets_pk)s, tickets_pk),
                        cash_pk = COALESCE(%(cash_pk)s, cash_pk),
                        tickets_pk_t = COALESCE(%(tickets_pk_t)s, tickets_pk_t),
                        cash_pk_t = COALESCE(%(cash_pk_t)s, cash_pk_t),
                        tickets_pk_ml = COALESCE(%(tickets_pk_ml)s, tickets_pk_ml),
                        cash_pk_ml = COALESCE(%(cash_pk_ml)s, cash_pk_ml),
                        total_wagered_pk = COALESCE(%(total_wagered_pk)s, total_wagered_pk),
                        num_bets_pk = COALESCE(%(num_bets_pk)s, num_bets_pk),
                        close_spread_pk = COALESCE(%(close_spread_pk)s, close_spread_pk),
                        close_total_pk = COALESCE(%(close_total_pk)s, close_total_pk),
                        close_ml_pk = COALESCE(%(close_ml_pk)s, close_ml_pk),
                        lm_spread_change_pk = COALESCE(%(lm_spread_change_pk)s, lm_spread_change_pk),
                        lm_total_change_pk = COALESCE(%(lm_total_change_pk)s, lm_total_change_pk),
                        lm_ml_change_pk = COALESCE(%(lm_ml_change_pk)s, lm_ml_change_pk),
                        home_score = COALESCE(%(home_score)s, home_score),
                        away_score = COALESCE(%(away_score)s, away_score),
                        home_reg_score = COALESCE(%(home_reg_score)s, home_reg_score),
                        away_reg_score = COALESCE(%(away_reg_score)s, away_reg_score),
                        is_final = CASE WHEN %(is_final)s THEN true ELSE is_final END,
                        is_overtime = COALESCE(%(is_overtime)s, is_overtime)
                    WHERE id = %(target_id)s;
                """, {**parsed, 'target_id': matched_id})
            matched_count += 1
        else:
            # Insert unrepresented CFB game
            if not dry_run:
                try:
                    cur.execute("""
                        INSERT INTO sports.data (
                            pk_id, sport, date, home_team, away_team,
                            close_spread_pk, close_total_pk, close_ml_pk,
                            tickets_pk, cash_pk, tickets_pk_t, cash_pk_t, tickets_pk_ml, cash_pk_ml,
                            total_wagered_pk, num_bets_pk,
                            lm_spread_change_pk, lm_total_change_pk, lm_ml_change_pk,
                            home_score, away_score, home_reg_score, away_reg_score, is_final, is_overtime
                        ) VALUES (
                            %(pk_id)s, %(sport)s, %(game_date)s, %(home_team)s, %(away_team)s,
                            %(close_spread_pk)s, %(close_total_pk)s, %(close_ml_pk)s,
                            %(tickets_pk)s, %(cash_pk)s, %(tickets_pk_t)s, %(cash_pk_t)s, %(tickets_pk_ml)s, %(cash_pk_ml)s,
                            %(total_wagered_pk)s, %(num_bets_pk)s,
                            %(lm_spread_change_pk)s, %(lm_total_change_pk)s, %(lm_ml_change_pk)s,
                            %(home_score)s, %(away_score)s, %(home_reg_score)s, %(away_reg_score)s, %(is_final)s, %(is_overtime)s
                        ) ON CONFLICT (home_team, away_team, date) DO NOTHING;
                    """, parsed)
                    inserted_count += 1
                except Exception as e:
                    skipped_count += 1

    print(f"\n🎉 CFB Pikkit Ingestion Complete:")
    print(f"   Matched & Enriched: {matched_count} games")
    print(f"   Newly Inserted:     {inserted_count} games")
    print(f"   Skipped / Errors:   {skipped_count}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ingest and align CFB Pikkit splits & scores.")
    parser.add_argument("--dry-run", action="store_true", help="Dry run without writing to DB")
    args = parser.parse_args()

    run_cfb_pikkit_aligned_ingestion(dry_run=args.dry_run)
