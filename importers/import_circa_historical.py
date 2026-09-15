#!/usr/bin/env python3
"""
Phase 2: Historical Circa HTML Ingestion Pipeline.

Parses Circa HTML files (from directories or tar archives) going back 3 years,
deduplicates by file timestamp, and updates Circa betting splits into sports.data.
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
from importers.import_dk_historical import normalize_team, parse_perc, parse_line, parse_perc_pair, parse_line_pair
from dk_splits_db import parse_vsin_section_date

load_dotenv()

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

UPDATE_CIRCA_SQL = """
WITH candidate AS (
    SELECT existing.id
    FROM sports.data AS existing
    WHERE (%(dk_id)s IS NOT NULL AND existing.dk_id = %(dk_id)s)
       OR (
            existing.date::date = %(game_date)s::date
        AND (
            (existing.away_team = %(away_team)s AND existing.home_team = %(home_team)s)
         OR (POSITION(existing.away_team IN %(away_team)s) > 0 AND POSITION(existing.home_team IN %(home_team)s) > 0)
         OR (POSITION(%(away_team)s IN existing.away_team) > 0 AND POSITION(%(home_team)s IN existing.home_team) > 0)
        )
       )
    ORDER BY
        CASE WHEN %(dk_id)s IS NOT NULL AND existing.dk_id = %(dk_id)s THEN 0 ELSE 1 END,
        CASE WHEN existing.date::time != '00:00:00' THEN 0 ELSE 1 END,
        existing.id ASC
    LIMIT 1
)
UPDATE sports.data AS target
SET tickets_circa = COALESCE(%(tickets_spread)s, target.tickets_circa),
    cash_circa = COALESCE(%(cash_spread)s, target.cash_circa),
    tickets_circa_t = COALESCE(%(tickets_total)s, target.tickets_circa_t),
    cash_circa_t = COALESCE(%(cash_total)s, target.cash_circa_t),
    tickets_circa_ml = COALESCE(%(tickets_moneyline)s, target.tickets_circa_ml),
    cash_circa_ml = COALESCE(%(cash_moneyline)s, target.cash_circa_ml),
    dk_id = COALESCE(target.dk_id, %(dk_id)s)
FROM candidate
WHERE target.id = candidate.id
RETURNING target.id;
"""


def parse_circa_html_content(content_bytes, file_source_date=None, default_sport="UNKNOWN"):
    soup = BeautifulSoup(content_bytes, "html.parser")
    found_any = False

    # 1. Check for .sp-table format
    sp_tables = soup.find_all('table', class_='sp-table')
    if sp_tables:
        for tbl in sp_tables:
            current_sport = default_sport
            current_date = file_source_date or dt.datetime.now()
            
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
                        'cash_spread': parse_perc(away_tds[offset+1].text),
                        'tickets_spread': parse_perc(away_tds[offset+2].text),
                        'cash_total': parse_perc(away_tds[offset+4].text),
                        'tickets_total': parse_perc(away_tds[offset+5].text),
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
                    
                    cash_ml, tix_ml = None, None
                    if 'ml' in col_mapping:
                        _, i_hnd, i_bet = col_mapping['ml']
                        if i_hnd and i_hnd < len(tds):
                            _, cash_ml = parse_perc_pair(tds[i_hnd].text)
                        if i_bet and i_bet < len(tds):
                            _, tix_ml = parse_perc_pair(tds[i_bet].text)
                    
                    cash_tot, tix_tot = None, None
                    if 'tot' in col_mapping:
                        _, i_hnd, i_bet = col_mapping['tot']
                        if i_hnd and i_hnd < len(tds):
                            cash_tot, _ = parse_perc_pair(tds[i_hnd].text)
                        if i_bet and i_bet < len(tds):
                            tix_tot, _ = parse_perc_pair(tds[i_bet].text)
                            
                    cash_sp, tix_sp = None, None
                    if 'sp' in col_mapping:
                        _, i_hnd, i_bet = col_mapping['sp']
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
                        'cash_spread': cash_sp,
                        'tickets_spread': tix_sp,
                        'cash_total': cash_tot,
                        'tickets_total': tix_tot,
                        'cash_moneyline': cash_ml,
                        'tickets_moneyline': tix_ml,
                    }


def collect_circa_files(sources):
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
                    if member.isfile() and 'circa' in member.name.lower():
                        key = os.path.basename(member.name)
                        m_date = re.search(r'(\d{4}-\d{2}-\d{2})', key)
                        f_date = dt.datetime.strptime(m_date.group(1), "%Y-%m-%d") if m_date else None
                        mtime = member.mtime
                        
                        if key not in file_map or mtime > file_map[key]['mtime']:
                            file_map[key] = {
                                'mtime': mtime,
                                'reader': lambda t_ref=t, m_ref=member: t_ref.extractfile(m_ref).read(),
                                'file_date': f_date,
                                'source': src
                            }
            except Exception as e:
                print(f"   Error opening tar {src}: {e}")

        elif os.path.isdir(src):
            print(f"📂 Scanning directory: {src}...")
            for root, _, files in os.walk(src):
                for f in files:
                    if 'circa' in f.lower() and not f.startswith('.'):
                        full_p = os.path.join(root, f)
                        mtime = os.path.getmtime(full_p)
                        key = f
                        m_date = re.search(r'(\d{4}-\d{2}-\d{2})', key)
                        f_date = dt.datetime.strptime(m_date.group(1), "%Y-%m-%d") if m_date else None
                        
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
                                'source': full_p
                            }

    print(f"✅ Found {len(file_map)} unique Circa HTML files after deduplication.")
    return file_map


def import_circa_historical(sources, dry_run=False, limit=None):
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    file_map = collect_circa_files(sources)
    sorted_keys = sorted(file_map.keys(), key=lambda k: (file_map[k]['file_date'] or dt.datetime.min, file_map[k]['mtime']))

    if limit:
        sorted_keys = sorted_keys[:int(limit)]

    matched_cnt = 0
    skipped_cnt = 0

    print(f"🚀 Starting Circa Historical Ingestion ({len(sorted_keys)} files)...")

    for i, key in enumerate(sorted_keys, 1):
        item = file_map[key]
        f_date = item['file_date']
        try:
            raw_bytes = item['reader']()
            if raw_bytes[:2] == b'\x1f\x8b':
                raw_bytes = gzip.decompress(raw_bytes)
            
            games = list(parse_circa_html_content(raw_bytes, file_source_date=f_date))
            
            for g in games:
                if not dry_run:
                    cur.execute(UPDATE_CIRCA_SQL, g)
                    res = cur.fetchone()
                    if res:
                        matched_cnt += 1
                else:
                    matched_cnt += 1

            if i % 100 == 0 or i == len(sorted_keys):
                print(f"[{i}/{len(sorted_keys)}] Processed {key} -> Total Circa Matches: {matched_cnt}")

        except Exception as exc:
            skipped_cnt += 1

    conn.close()
    print("\n" + "=" * 60)
    print("🏁 Phase 2 (Circa Ingestion) Complete:")
    print(f"   - Total Files Processed: {len(sorted_keys)}")
    print(f"   - Circa Splits Matched & Updated: {matched_cnt}")
    print(f"   - Files Skipped/Errors: {skipped_cnt}")
    print("=" * 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Import Historical Circa Splits")
    repo_dir = Path(__file__).resolve().parent.parent
    parser.add_argument("--sources", nargs="+", default=[
        os.path.expanduser("~/tmp/dk_circa_25_26/selenium"),
        os.path.expanduser("~/tmp/dk-and-circa-latest/circa-data-all.tar.gz"),
        str(repo_dir / "selenium")
    ], help="List of directories or tar.gz files to process")
    parser.add_argument("--dry-run", action="store_true", help="Preview without writing to DB")
    parser.add_argument("--limit", type=int, help="Limit number of files to process")
    args = parser.parse_args()

    import_circa_historical(args.sources, dry_run=args.dry_run, limit=args.limit)
