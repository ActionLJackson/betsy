#!/usr/bin/env python3
"""
Phase 1: Historical DraftKings HTML Ingestion Pipeline.

Parses DraftKings HTML files (from directories or tar archives) going back 3 years,
deduplicates by file timestamp, and inserts base game records, DK betting splits,
and lines into sports.data.
"""

import argparse
import datetime as dt
import glob
import gzip
import io
import os
import re
import sys
import tarfile
import psycopg2
from bs4 import BeautifulSoup
from dotenv import load_dotenv

# Ensure root repository is on sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dk_splits_db import ensure_dk_line_columns, parse_vsin_section_date, upsert_dk_game

load_dotenv()

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

TEAM_NAME_MAPPING = {
    'Ball ST': 'Ball State', 'Ohio ST': 'Ohio State', 'Mississippi ST': 'Mississippi State',
    'Kent ST': 'Kent State', 'Penn ST': 'Penn State', 'Florida ST': 'Florida State',
    'Iowa ST': 'Iowa State', 'Illinois ST': 'Illinois State', 'SE Missouri ST': 'Southeast Missouri State',
    'Arkansas ST': 'Arkansas State', 'Kansas ST': 'Kansas State', 'Morgan ST': 'Morgan State',
    'Nicholls ST': 'Nicholls State', 'Utah ST': 'Utah State', 'Missouri ST': 'Missouri State',
    'Georgia ST': 'Georgia State', 'Texas ST': 'Texas State', 'Fresno ST': 'Fresno State',
    'Oregon ST': 'Oregon State', 'Colorado ST': 'Colorado State', 'Washington ST': 'Washington State',
    'Arizona ST': 'Arizona State', 'Portland ST': 'Portland State', 'New Mexico ST': 'New Mexico State',
    'Weber ST': 'Weber State', 'Montana ST': 'Montana State', 'C Conn ST': 'Central Connecticut State',
    'Southern Miss': 'Southern Mississippi', 'UConn': 'Connecticut', 'UMass': 'Massachusetts',
    'UTSA': 'UT San Antonio', 'LIU': 'Long Island University', 'SE Louisiana': 'Southeastern Louisiana',
    'UTEP': 'UT El Paso', 'LSU': 'Louisiana State', 'USC': 'Southern California',
    'SMU': 'Southern Methodist', 'BYU': 'Brigham Young', 'Albany NY': 'Albany', 'Ole Miss': 'Mississippi'
}

MLB_NAME_TO_CODE = {
    "Atlanta Braves": "ATL", "Arizona Diamondbacks": "ARI", "Chicago Cubs": "CHC",
    "Cincinnati Reds": "CIN", "San Francisco Giants": "SFO", "Houston Astros": "HOU",
    "St Louis Cardinals": "STL", "St. Louis Cardinals": "STL", "Colorado Rockies": "COL",
    "Kansas City Royals": "KAN", "Los Angeles Angels": "LAA", "Los Angeles Dodgers": "LAD",
    "Miami Marlins": "MIA", "Detroit Tigers": "DET", "New York Yankees": "NYY",
    "Athletics": "OAK", "Oakland Athletics": "OAK", "Tampa Bay Rays": "TAM",
    "Pittsburgh Pirates": "PIT", "Minnesota Twins": "MIN", "Toronto Blue Jays": "TOR",
    "Philadelphia Phillies": "PHI", "Washington Nationals": "WAS", "Chicago White Sox": "CWS",
    "Cleveland Guardians": "CLE", "San Diego Padres": "SDG", "Texas Rangers": "TEX",
    "Boston Red Sox": "BOS", "New York Mets": "NYM", "Milwaukee Brewers": "MIL",
    "Baltimore Orioles": "BAL", "Seattle Mariners": "SEA"
}


def normalize_team(name, sport):
    name = (name or '').strip()
    sp = (sport or '').upper()
    if sp in ("NFL", "NBA", "WNBA"):
        return name.split()[-1]
    elif sp == "MLB":
        for k, v in MLB_NAME_TO_CODE.items():
            if k.lower() in name.lower():
                return v
        return name
    elif sp == "NHL":
        return name.split()[0]
    return TEAM_NAME_MAPPING.get(name, name)


def parse_perc(text):
    if not text: return None
    text = re.sub(r'[▲▼\s\xa0]', '', text)
    m = re.search(r'(\d+)%', text)
    return int(m.group(1)) if m else None


def parse_line(text):
    if not text: return None
    cleaned = text.replace('\u2212', '-').replace(',', '').replace('\xa0', '').strip().upper()
    if cleaned in {'', '-', 'N/A', 'NONE'}: return None
    if cleaned in {'PK', 'PICK', 'PICKEM', "PICK'EM", 'EVEN'}: return 0.0
    m = re.search(r'[+-]?\d+(?:\.\d+)?', cleaned)
    return float(m.group(0)) if m else None


def parse_perc_pair(text):
    if not text: return (None, None)
    matches = re.findall(r'(\d+)%', text)
    if len(matches) >= 2:
        return (int(matches[0]), int(matches[1]))
    elif len(matches) == 1:
        return (None, int(matches[0]))
    return (None, None)


def parse_line_pair(text):
    if not text: return (None, None)
    cleaned = text.replace('\u2212', '-').replace(',', '').replace('\xa0', '').strip()
    matches = re.findall(r'[+-]?\d+(?:\.\d+)?', cleaned)
    if len(matches) >= 2:
        return (float(matches[0]), float(matches[1]))
    elif len(matches) == 1:
        return (None, float(matches[0]))
    return (None, None)


def is_valid_team_name(name):
    if not name or not isinstance(name, str):
        return False
    name = name.strip()
    if not name or name in ('-', '+', 'Draw', 'DRAW', 'Tie', 'TIE', 'None', 'null', 'UNKNOWN'):
        return False
    # Reject if the name is just a number or spread (e.g. "+8.5", "-1.5", "150", "-110")
    if re.match(r'^[+-]?\d+(?:\.\d+)?$', name):
        return False
    # Reject if name starts with a sign followed directly by numbers (e.g. "+6.5", "-11.5")
    if re.match(r'^[+-]\d', name):
        return False
    return True

def parse_dk_html_content(content_bytes, file_source_date=None, default_sport="UNKNOWN"):
    soup = BeautifulSoup(content_bytes, "html.parser")
    found_any = False

    # 1. Check for .sp-table format
    sp_tables = soup.find_all('table', class_='sp-table')
    if sp_tables:
        for tbl in sp_tables:
            current_sport = default_sport
            current_date = file_source_date
            
            th = tbl.find('thead')
            if th:
                th_cells = th.find_all('th')
                if th_cells:
                    hdr = th_cells[0].text.strip()
                    if '-' in hdr:
                        current_sport = hdr.split('-', 1)[0].strip()
                    current_date = parse_vsin_section_date(th_cells[0], now=file_source_date)
            
            rows = tbl.find_all('tr')
            i = 0
            while i < len(rows):
                tr = rows[i]
                tr_cls = tr.get('class') or []
                
                if 'sp-sport-header' in tr_cls or tr.find('th'):
                    th_c = tr.find(['th', 'td'])
                    if th_c:
                        hdr = th_c.text.strip()
                        if '-' in hdr:
                            current_sport = hdr.split('-', 1)[0].strip()
                        current_date = parse_vsin_section_date(th_c, now=file_source_date)
                    i += 1
                    continue
                
                if 'sp-row' in tr_cls:
                    away_tr = tr
                    if i + 1 < len(rows) and 'sp-row' in (rows[i+1].get('class') or []):
                        home_tr = rows[i+1]
                        i += 2
                    else:
                        i += 1
                        continue
                    
                    away_tds = away_tr.find_all('td')
                    home_tds = home_tr.find_all('td')
                    if len(away_tds) < 10 or len(home_tds) < 10:
                        continue
                    
                    away_link = away_tr.find('a', class_='sp-team-link')
                    away_raw = away_link.text.strip() if away_link else (away_tds[1].text.strip() if len(away_tds) > 1 else '')
                    home_link = home_tr.find('a', class_='sp-team-link')
                    home_raw = home_link.text.strip() if home_link else (home_tds[1].text.strip() if len(home_tds) > 1 else '')
                    
                    if not away_raw or not home_raw:
                        continue
                    
                    away_team = normalize_team(away_raw, current_sport)
                    home_team = normalize_team(home_raw, current_sport)
                    
                    # Strict team name and date validation
                    if not is_valid_team_name(away_team) or not is_valid_team_name(home_team):
                        continue
                    if not current_date or current_sport in ('UNKNOWN', None):
                        continue
                    
                    btn = away_tr.find('button', class_='sp-act-history')
                    dk_id = btn['data-gamecode'] if btn and btn.has_attr('data-gamecode') else None
                    
                    offset = 2 if len(away_tds) >= 11 else 1
                    found_any = True
                    yield {
                        'sport': current_sport,
                        'game_date': current_date,
                        'away_team': away_team,
                        'home_team': home_team,
                        'dk_id': dk_id,
                        'line_spread': parse_line(away_tds[offset].text),
                        'cash_spread': parse_perc(away_tds[offset+1].text),
                        'tickets_spread': parse_perc(away_tds[offset+2].text),
                        'line_total': parse_line(away_tds[offset+3].text),
                        'cash_total': parse_perc(away_tds[offset+4].text),
                        'tickets_total': parse_perc(away_tds[offset+5].text),
                        'line_moneyline': parse_line(away_tds[offset+6].text),
                        'cash_moneyline': parse_perc(away_tds[offset+7].text),
                        'tickets_moneyline': parse_perc(away_tds[offset+8].text),
                    }
                else:
                    i += 1

    # 2. Check for .freezetable format (older VSiN format)
    freezetables = soup.find_all('table', class_='freezetable')
    if freezetables:
        for ft in freezetables:
            current_sport = default_sport
            current_date = file_source_date or dt.datetime.now()
            col_mapping = {}
            
            for tr in ft.find_all('tr'):
                tds = tr.find_all(['td', 'th'])
                if not tds: continue
                row_txt = ' '.join(c.text.strip() for c in tds)
                
                if 'Betting Splits' in row_txt:
                    for c in tds:
                        if 'Betting Splits' in c.text:
                            current_sport = c.text.replace('Betting Splits', '').strip() or default_sport
                    continue
                
                if any(kw in row_txt for kw in ('Money', 'Total', 'Spread', 'RL', 'Handle', 'Bets')):
                    first_c = tds[0].text.strip()
                    for fmt in ('%A,%B %d', '%A, %B %d', '%b %d', '%B %d'):
                        try:
                            parsed = dt.datetime.strptime(first_c, fmt)
                            yr = file_source_date.year if file_source_date else dt.datetime.now().year
                            current_date = parsed.replace(year=yr)
                            break
                        except Exception:
                            pass
                    
                    headers = [c.text.strip().upper() for c in tds]
                    col_mapping = {}
                    for idx, h in enumerate(headers):
                        if 'MONEY' in h or 'ML' in h:
                            col_mapping['ml'] = (idx, idx+1 if idx+1 < len(headers) else None, idx+2 if idx+2 < len(headers) else None)
                        elif 'TOTAL' in h or 'TOT' in h:
                            col_mapping['tot'] = (idx, idx+1 if idx+1 < len(headers) else None, idx+2 if idx+2 < len(headers) else None)
                        elif 'SPREAD' in h or 'RL' in h or 'SPR' in h:
                            col_mapping['sp'] = (idx, idx+1 if idx+1 < len(headers) else None, idx+2 if idx+2 < len(headers) else None)
                    continue
                
                if len(tds) >= 8 and col_mapping:
                    team_cell = tds[0].text.replace('History', '').strip()
                    parts = [p.strip() for p in team_cell.split('\xa0') if p.strip()]
                    if len(parts) >= 2:
                        away_raw, home_raw = parts[0], parts[1]
                    else:
                        sub = team_cell.split()
                        if len(sub) >= 2:
                            away_raw = ' '.join(sub[:len(sub)//2])
                            home_raw = ' '.join(sub[len(sub)//2:])
                        else:
                            continue
                    
                    away_team = normalize_team(away_raw, current_sport)
                    home_team = normalize_team(home_raw, current_sport)
                    
                    gameid = None
                    link = tds[0].find('a', href=True)
                    if link:
                        m = re.search(r'gameid=([^&]+)', link['href'])
                        if m: gameid = m.group(1)
                    
                    line_ml, cash_ml, tix_ml = None, None, None
                    if 'ml' in col_mapping:
                        i_line, i_hnd, i_bet = col_mapping['ml']
                        if i_line and i_line < len(tds):
                            _, line_ml = parse_line_pair(tds[i_line].text)
                        if i_hnd and i_hnd < len(tds):
                            _, cash_ml = parse_perc_pair(tds[i_hnd].text)
                        if i_bet and i_bet < len(tds):
                            _, tix_ml = parse_perc_pair(tds[i_bet].text)
                    
                    line_tot, cash_tot, tix_tot = None, None, None
                    if 'tot' in col_mapping:
                        i_line, i_hnd, i_bet = col_mapping['tot']
                        if i_line and i_line < len(tds):
                            cleaned_tot = tds[i_line].text.strip()
                            m = re.search(r'[+-]?\d+(?:\.\d+)?', cleaned_tot)
                            line_tot = float(m.group(0)) if m else None
                        if i_hnd and i_hnd < len(tds):
                            cash_tot, _ = parse_perc_pair(tds[i_hnd].text)
                        if i_bet and i_bet < len(tds):
                            tix_tot, _ = parse_perc_pair(tds[i_bet].text)
                            
                    line_sp, cash_sp, tix_sp = None, None, None
                    if 'sp' in col_mapping:
                        i_line, i_hnd, i_bet = col_mapping['sp']
                        if i_line and i_line < len(tds):
                            _, line_sp = parse_line_pair(tds[i_line].text)
                        if i_hnd and i_hnd < len(tds):
                            _, cash_sp = parse_perc_pair(tds[i_hnd].text)
                        if i_bet and i_bet < len(tds):
                            _, tix_sp = parse_perc_pair(tds[i_bet].text)
                    
                    found_any = True
                    yield {
                        'sport': current_sport,
                        'game_date': current_date,
                        'away_team': away_team,
                        'home_team': home_team,
                        'dk_id': gameid,
                        'line_spread': line_sp,
                        'cash_spread': cash_sp,
                        'tickets_spread': tix_sp,
                        'line_total': line_tot,
                        'cash_total': cash_tot,
                        'tickets_total': tix_tot,
                        'line_moneyline': line_ml,
                        'cash_moneyline': cash_ml,
                        'tickets_moneyline': tix_ml,
                    }


def extract_date_and_sport_from_filename(filename):
    f_date = None
    sport = "UNKNOWN"
    
    m_date = re.search(r'(\d{4}-\d{2}-\d{2})', filename)
    if m_date:
        try:
            f_date = dt.datetime.strptime(m_date.group(1), "%Y-%m-%d")
        except Exception:
            pass
            
    m_sport = re.search(r'dk-(?:[\d\-]+)\.([a-zA-Z0-9]+)', filename)
    if m_sport:
        sport = m_sport.group(1).upper()
    elif 'tennis' in filename.lower() or 'dk-ten' in filename.lower():
        sport = 'TEN'
    elif 'mlb' in filename.lower():
        sport = 'MLB'
    elif 'nba' in filename.lower():
        sport = 'NBA'
    elif 'nfl' in filename.lower():
        sport = 'NFL'
    elif 'nhl' in filename.lower():
        sport = 'NHL'
    elif 'cfb' in filename.lower() or 'ncaafb' in filename.lower():
        sport = 'CFB'
    elif 'cbb' in filename.lower() or 'ncaam' in filename.lower():
        sport = 'CBB'
    elif 'ufc' in filename.lower() or 'mma' in filename.lower():
        sport = 'UFC'
    elif 'wnba' in filename.lower():
        sport = 'WNBA'
        
    return f_date, sport


def collect_dk_files(sources):
    file_map = {}

    for src in sources:
        if not os.path.exists(src):
            print(f"⚠️ Source path not found: {src}")
            continue

        if os.path.isfile(src) and (src.endswith('.tar.gz') or src.endswith('.tgz') or src.endswith('.tar')):
            print(f"📦 Scanning archive: {src}...")
            try:
                t = tarfile.open(src, 'r:*')
                for member in t.getmembers():
                    if member.isfile() and ('dk-' in member.name or '.splits' in member.name) and 'circa' not in member.name:
                        key = os.path.basename(member.name)
                        f_date, sport = extract_date_and_sport_from_filename(key)
                        mtime = member.mtime
                        
                        if key not in file_map or mtime > file_map[key]['mtime']:
                            file_map[key] = {
                                'mtime': mtime,
                                'reader': lambda t_ref=t, m_ref=member: t_ref.extractfile(m_ref).read(),
                                'file_date': f_date,
                                'sport': sport,
                                'source': src
                            }
            except Exception as e:
                print(f"   Error opening tar {src}: {e}")

        elif os.path.isdir(src):
            print(f"📂 Scanning directory: {src}...")
            for root, _, files in os.walk(src):
                for f in files:
                    if ('dk-' in f or '.splits' in f) and 'circa' not in f and not f.startswith('.'):
                        full_p = os.path.join(root, f)
                        mtime = os.path.getmtime(full_p)
                        key = f
                        f_date, sport = extract_date_and_sport_from_filename(key)
                        
                        def make_reader(p=full_p):
                            if p.endswith('.gz'):
                                with gzip.open(p, 'rb') as fp:
                                    return fp.read()
                            else:
                                with open(p, 'rb') as fp:
                                    return fp.read()

                        if key not in file_map or mtime > file_map[key]['mtime']:
                            file_map[key] = {
                                'mtime': mtime,
                                'reader': make_reader,
                                'file_date': f_date,
                                'sport': sport,
                                'source': full_p
                            }

    print(f"✅ Found {len(file_map)} unique DraftKings HTML files after deduplication.")
    return file_map


def import_dk_historical(sources, dry_run=False, limit=None):
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()
    ensure_dk_line_columns(cur)

    file_map = collect_dk_files(sources)
    sorted_keys = sorted(file_map.keys(), key=lambda k: (file_map[k]['file_date'] or dt.datetime.min, file_map[k]['mtime']))

    if limit:
        sorted_keys = sorted_keys[:int(limit)]

    inserted_cnt = 0
    updated_cnt = 0
    skipped_cnt = 0

    print(f"🚀 Starting DraftKings Historical Ingestion ({len(sorted_keys)} files)...")

    for i, key in enumerate(sorted_keys, 1):
        item = file_map[key]
        f_date = item['file_date']
        default_sport = item['sport']
        try:
            raw_bytes = item['reader']()
            if raw_bytes[:2] == b'\x1f\x8b':
                raw_bytes = gzip.decompress(raw_bytes)
            
            games = list(parse_dk_html_content(raw_bytes, file_source_date=f_date, default_sport=default_sport))
            
            for g in games:
                if not dry_run:
                    res = upsert_dk_game(cur, **g)
                    if res:
                        if res[1] == 'inserted':
                            inserted_cnt += 1
                        else:
                            updated_cnt += 1
                else:
                    inserted_cnt += 1

            if i % 100 == 0 or i == len(sorted_keys):
                print(f"[{i}/{len(sorted_keys)}] Processed {key} -> Total Inserts: {inserted_cnt}, Updates: {updated_cnt}")

        except Exception as exc:
            skipped_cnt += 1

    conn.close()
    print("\n" + "=" * 60)
    print("🏁 Phase 1 (DraftKings Ingestion) Complete:")
    print(f"   - Total Files Processed: {len(sorted_keys)}")
    print(f"   - Games Inserted: {inserted_cnt}")
    print(f"   - Games Updated: {updated_cnt}")
    print(f"   - Files Skipped/Errors: {skipped_cnt}")
    print("=" * 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Import Historical DraftKings Splits")
    repo_dir = Path(__file__).resolve().parent.parent
    parser.add_argument("--sources", nargs="+", default=[
        os.path.expanduser("~/tmp/betsy-data-gcs"),
        os.path.expanduser("~/tmp/dk_circa_25_26/selenium"),
        os.path.expanduser("~/tmp/dk-and-circa-latest/dk-2026.tar.gz"),
        os.path.expanduser("~/tmp/old_tennis_html"),
        str(repo_dir / "selenium")
    ], help="List of directories or tar.gz files to process")
    parser.add_argument("--dry-run", action="store_true", help="Preview without writing to DB")
    parser.add_argument("--limit", type=int, help="Limit number of files to process")
    args = parser.parse_args()

    import_dk_historical(args.sources, dry_run=args.dry_run, limit=args.limit)
