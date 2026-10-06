#!/usr/bin/env python3
"""
Import clean Pikkit CSV files (~/tmp/pikkit_*.csv) to fill in missing gaps in PostgreSQL sports.data.

Non-destructive:
- Strictly uses COALESCE(existing_column, new_value) so any data previously written
  from raw JSON response files or DraftKings/Circa is never overwritten.
- Only fills in gaps where fields are NULL or inserts missing games.

Usage:
  python3 importers/import_pikkit_csvs.py --sport MLB
  python3 importers/import_pikkit_csvs.py --all
"""

import argparse
import csv
import datetime as dt
import glob
import os
import re
import sys
import psycopg2
from dotenv import load_dotenv

load_dotenv()

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

CSV_SPORT_MAP = {
    'pikkit_mlb.csv': 'MLB',
    'pikkit_nba.csv': 'NBA',
    'pikkit_nfl.csv': 'NFL',
    'pikkit_nhl.csv': 'NHL',
    'pikkit_ncaafb.csv': 'CFB',
    'pikkit_ncaam.csv': 'CBB',
    'pikkit_ncaaw.csv': 'CBB',
    'pikkit_wnba.csv': 'WNBA',
    'pikkit_ufc.csv': 'UFC',
    'pikkit_tennis.csv': 'TEN',
    'pikkit_epl.csv': 'SOC',
    'pikkit_laliga.csv': 'SOC',
    'pikkit_seriea.csv': 'SOC',
    'pikkit_bundesliga.csv': 'SOC',
    'pikkit_ligue1.csv': 'SOC',
    'pikkit_mls.csv': 'SOC',
    'pikkit_ucl.csv': 'SOC',
    'pikkit_uel.csv': 'SOC',
    'pikkit_copa.csv': 'SOC',
    'pikkit_euro.csv': 'SOC',
    'pikkit_golf.csv': 'GOLF',
    'pikkit_nascar.csv': 'NAS',
    'pikkit_f1.csv': 'F1',
    'pikkit_pll.csv': 'PLL',
    'pikkit_wbc.csv': 'WBC'
}

TEAM_SYNONYMS = {
    'los angeles angels': 'la angels', 'angels': 'la angels',
    'los angeles dodgers': 'la dodgers', 'dodgers': 'la dodgers',
    'los angeles clippers': 'la clippers', 'clippers': 'la clippers',
    'los angeles lakers': 'la lakers', 'lakers': 'la lakers',
    'los angeles rams': 'la rams', 'rams': 'la rams',
    'los angeles chargers': 'la chargers', 'chargers': 'la chargers',
    'los angeles kings': 'la kings', 'kings': 'la kings',
    'new york yankees': 'ny yankees', 'yankees': 'ny yankees',
    'new york mets': 'ny mets', 'mets': 'ny mets',
    'new york knicks': 'ny knicks', 'knicks': 'ny knicks',
    'brooklyn nets': 'brooklyn nets', 'nets': 'brooklyn nets',
    'new york giants': 'ny giants', 'giants': 'ny giants',
    'new york jets': 'ny jets', 'jets': 'ny jets',
    'new york rangers': 'ny rangers', 'rangers': 'ny rangers',
    'new york islanders': 'ny islanders', 'islanders': 'ny islanders',
}


def clean_words(s):
    if not s: return set()
    s = re.sub(r'[^a-zA-Z0-9\s]', '', str(s).lower())
    return set(s.split())


def normalize_name(s):
    if not s: return ""
    s_low = str(s).strip().lower()
    return TEAM_SYNONYMS.get(s_low, s_low)


def to_pct(val):
    if val is None or val == '':
        return None
    try:
        f = float(val)
        if 0.0 <= f <= 1.0:
            return round(f * 100.0)
        return round(f)
    except Exception:
        return None


def to_float(val):
    if val is None or val == '':
        return None
    try:
        return float(val)
    except Exception:
        return None


def decimal_to_american(d):
    if d is None:
        return None
    try:
        f = float(d)
        if 1.01 <= f <= 50.0:
            if f >= 2.0:
                return round((f - 1.0) * 100.0)
            elif f > 1.0:
                return round(-100.0 / (f - 1.0))
        return f
    except Exception:
        return d


def to_int(val):
    if val is None or val == '':
        return None
    try:
        return int(float(val))
    except Exception:
        return None


def parse_date(date_str):
    if not date_str: return None
    try:
        d_clean = date_str.replace('Z', '').replace('T', ' ')
        return dt.datetime.fromisoformat(d_clean)
    except Exception:
        try:
            return dt.datetime.strptime(date_str[:10], '%Y-%m-%d')
        except Exception:
            return None


def import_pikkit_csv_files(csv_dir=None, target_sports=None, dry_run=False, limit=None):
    if csv_dir is None:
        csv_dirs = [
            os.path.abspath("pikkit_db/clean"),
            os.path.expanduser("~/tmp"),
            os.path.abspath("pikkit_splits")
        ]
    elif isinstance(csv_dir, list):
        csv_dirs = csv_dir
    else:
        csv_dirs = [csv_dir]
        
    csv_files = []
    for d in csv_dirs:
        if os.path.exists(d):
            csv_files.extend(glob.glob(os.path.join(d, "pikkit_*.csv")))
            csv_files.extend(glob.glob(os.path.join(d, "*.csv")))
    
    # Deduplicate paths
    csv_files = sorted(list(set(csv_files)))
    
    if target_sports:
        target_sports = [s.upper() for s in target_sports]
        csv_files = [f for f in csv_files if CSV_SPORT_MAP.get(os.path.basename(f), '').upper() in target_sports]
        
    print(f"📂 Found {len(csv_files)} matching Pikkit CSV files across search directories...")
    
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()
    
    total_processed = 0
    total_gaps_filled = 0
    total_inserted = 0
    
    for csv_path in sorted(csv_files):
        fname = os.path.basename(csv_path)
        sport = CSV_SPORT_MAP.get(fname, fname.replace("pikkit_", "").replace(".csv", "").upper())
        print(f"\n🚀 Processing {fname} (Sport: {sport})...")
        
        with open(csv_path, 'r', encoding='utf-8', errors='replace') as fp:
            reader = list(csv.DictReader(fp))
            
        print(f"   Read {len(reader):,} rows from {fname}...")
        
        file_gaps = 0
        file_inserts = 0
        
        for count, row in enumerate(reader, 1):
            if limit and total_processed >= limit:
                break
                
            total_processed += 1
            
            pk_id = row.get('event_id') or None
            home_team = (row.get('home_team') or '').strip()
            away_team = (row.get('road_team') or row.get('away_team') or '').strip()
            date_dt = parse_date(row.get('date'))
            
            if not home_team or not away_team or not date_dt:
                continue
                
            home_pts = to_float(row.get('home_points'))
            away_pts = to_float(row.get('road_points'))
            
            # Lines
            spread = to_float(row.get('spread'))
            total_line = to_float(row.get('total_line'))
            ml_home = decimal_to_american(to_float(row.get('moneyline_home_line')))
            
            # Volume
            total_wagered = to_float(row.get('total_wagered'))
            num_picks = to_int(row.get('num_picks'))
            
            # Splits
            tickets_pk = to_pct(row.get('home_spread_bet_pct'))
            cash_pk = to_pct(row.get('home_spread_handle_pct'))
            
            tickets_pk_t = to_pct(row.get('over_total_bet_pct'))
            cash_pk_t = to_pct(row.get('over_total_handle_pct'))
            
            tickets_pk_ml = to_pct(row.get('home_bet_pct'))
            cash_pk_ml = to_pct(row.get('home_handle_pct'))
            
            # Line movement (CSV holds Pikkit fractions; DB stores percent, 1 decimal)
            def _lm_pct(v):
                return round(v * 100.0, 1) if v is not None else None
            lm_tot = _lm_pct(to_float(row.get('lm_total_change')))
            lm_sp = _lm_pct(to_float(row.get('lm_spread_change')))
            lm_ml = _lm_pct(to_float(row.get('lm_ml_change')))
            
            is_final = (home_pts is not None and away_pts is not None)
            
            if dry_run:
                total_gaps_filled += 1
                continue
                
            # 1. Match existing game in sports.data
            matched_id = None
            if pk_id:
                cur.execute("SELECT id FROM sports.data WHERE pk_id = %s LIMIT 1;", (pk_id,))
                res = cur.fetchone()
                if res: matched_id = res[0]
                
            if not matched_id:
                h_words = clean_words(home_team)
                a_words = clean_words(away_team)
                
                cur.execute("""
                    SELECT id, home_team, away_team FROM sports.data
                    WHERE date::date BETWEEN %s::date - 1 AND %s::date + 1
                      AND (sport = %s OR %s IN ('MLB', 'NBA', 'NFL', 'NHL', 'CBB', 'CFB', 'WNBA', 'TEN', 'UFC', 'SOC'))
                """, (date_dt.date(), date_dt.date(), sport, sport))
                
                candidates = cur.fetchall()
                best_id = None
                best_score = 0
                
                for cid, db_h, db_a in candidates:
                    dbh_words = clean_words(db_h)
                    dba_words = clean_words(db_a)
                    
                    if (h_words & dbh_words) and (a_words & dba_words):
                        score = len(h_words & dbh_words) + len(a_words & dba_words)
                        if score > best_score:
                            best_score = score
                            best_id = cid
                            
                matched_id = best_id
                
            if matched_id:
                # STRICT COALESCE: Only fill gaps where database value is NULL. Never overwrite existing JSON/raw data.
                cur.execute("""
                    UPDATE sports.data SET
                        pk_id = COALESCE(pk_id, %s),
                        tickets_pk = COALESCE(tickets_pk, %s),
                        cash_pk = COALESCE(cash_pk, %s),
                        tickets_pk_t = COALESCE(tickets_pk_t, %s),
                        cash_pk_t = COALESCE(cash_pk_t, %s),
                        tickets_pk_ml = COALESCE(tickets_pk_ml, %s),
                        cash_pk_ml = COALESCE(cash_pk_ml, %s),
                        total_wagered_pk = COALESCE(total_wagered_pk, %s),
                        num_bets_pk = COALESCE(num_bets_pk, %s),
                        close_spread_pk = COALESCE(close_spread_pk, %s),
                        close_total_pk = COALESCE(close_total_pk, %s),
                        close_ml_pk = COALESCE(close_ml_pk, %s),
                        lm_spread_change_pk = COALESCE(lm_spread_change_pk, %s),
                        lm_total_change_pk = COALESCE(lm_total_change_pk, %s),
                        lm_ml_change_pk = COALESCE(lm_ml_change_pk, %s),
                        home_score = COALESCE(home_score, %s),
                        away_score = COALESCE(away_score, %s),
                        is_final = CASE WHEN home_score IS NOT NULL AND away_score IS NOT NULL THEN true ELSE is_final END
                    WHERE id = %s;
                """, (
                    pk_id, tickets_pk, cash_pk, tickets_pk_t, cash_pk_t, tickets_pk_ml, cash_pk_ml,
                    total_wagered, num_picks, spread, total_line, ml_home,
                    lm_sp, lm_tot, lm_ml, home_pts, away_pts, matched_id
                ))
                file_gaps += 1
                total_gaps_filled += 1
            else:
                # Insert missing game
                try:
                    cur.execute("""
                        INSERT INTO sports.data (
                            pk_id, sport, date, home_team, away_team,
                            close_spread_pk, close_total_pk, close_ml_pk,
                            tickets_pk, cash_pk, tickets_pk_t, cash_pk_t, tickets_pk_ml, cash_pk_ml,
                            total_wagered_pk, num_bets_pk,
                            lm_spread_change_pk, lm_total_change_pk, lm_ml_change_pk,
                            home_score, away_score, is_final
                        ) VALUES (
                            %s, %s, %s, %s, %s,
                            %s, %s, %s,
                            %s, %s, %s, %s, %s, %s,
                            %s, %s,
                            %s, %s, %s,
                            %s, %s, %s
                        )
                        ON CONFLICT (home_team, away_team, date) DO UPDATE SET
                            pk_id = COALESCE(sports.data.pk_id, EXCLUDED.pk_id),
                            tickets_pk = COALESCE(sports.data.tickets_pk, EXCLUDED.tickets_pk),
                            cash_pk = COALESCE(sports.data.cash_pk, EXCLUDED.cash_pk),
                            tickets_pk_t = COALESCE(sports.data.tickets_pk_t, EXCLUDED.tickets_pk_t),
                            cash_pk_t = COALESCE(sports.data.cash_pk_t, EXCLUDED.cash_pk_t),
                            tickets_pk_ml = COALESCE(sports.data.tickets_pk_ml, EXCLUDED.tickets_pk_ml),
                            cash_pk_ml = COALESCE(sports.data.cash_pk_ml, EXCLUDED.cash_pk_ml),
                            total_wagered_pk = COALESCE(sports.data.total_wagered_pk, EXCLUDED.total_wagered_pk),
                            num_bets_pk = COALESCE(sports.data.num_bets_pk, EXCLUDED.num_bets_pk),
                            close_spread_pk = COALESCE(sports.data.close_spread_pk, EXCLUDED.close_spread_pk),
                            close_total_pk = COALESCE(sports.data.close_total_pk, EXCLUDED.close_total_pk),
                            close_ml_pk = COALESCE(sports.data.close_ml_pk, EXCLUDED.close_ml_pk),
                            home_score = COALESCE(sports.data.home_score, EXCLUDED.home_score),
                            away_score = COALESCE(sports.data.away_score, EXCLUDED.away_score),
                            is_final = CASE WHEN sports.data.home_score IS NOT NULL THEN true ELSE sports.data.is_final END;
                    """, (
                        pk_id, sport, date_dt, home_team, away_team,
                        spread, total_line, ml_home,
                        tickets_pk, cash_pk, tickets_pk_t, cash_pk_t, tickets_pk_ml, cash_pk_ml,
                        total_wagered, num_picks,
                        lm_sp, lm_tot, lm_ml,
                        home_pts, away_pts, is_final
                    ))
                    file_inserts += 1
                    total_inserted += 1
                except Exception:
                    pass
                    
            if count % 1000 == 0:
                print(f"   [{count}/{len(reader)}] Progress -> Gaps Filled: {file_gaps:,}, Inserted: {file_inserts:,}")
                
        print(f"   ✅ Finished {fname} -> Gaps Filled: {file_gaps:,}, Inserted: {file_inserts:,}")
        if limit and total_processed >= limit:
            break
            
    conn.close()
    print("\n" + "=" * 60)
    print("🏁 Pikkit CSV Ingestion Complete:")
    print(f"   - Total Rows Processed: {total_processed:,}")
    print(f"   - Total Existing Games Enriched (Gaps Filled): {total_gaps_filled:,}")
    print(f"   - Total New Games Inserted: {total_inserted:,}")
    print("=" * 60 + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Import Pikkit CSV files to fill gaps without overwriting raw data")
    parser.add_argument("--csv-dir", default=os.path.expanduser("~/tmp"), help="Directory containing pikkit_*.csv files")
    parser.add_argument("--sport", nargs="+", help="Specific sport(s) to process (e.g. MLB NBA)")
    parser.add_argument("--dry-run", action="store_true", help="Preview without database commit")
    parser.add_argument("--limit", type=int, help="Limit number of rows processed")
    args = parser.parse_args()
    
    import_pikkit_csv_files(
        csv_dir=args.csv_dir,
        target_sports=args.sport,
        dry_run=args.dry_run,
        limit=args.limit
    )
