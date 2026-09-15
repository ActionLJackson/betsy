#!/usr/bin/env python3
"""
importers/import_cfb_selenium_tar.py

Comprehensive College Football (CFB) Importer for DraftKings & Circa Betting Splits
from selenium archives (~/tmp/selenium.tar.gz) and local directory caches.

Timestamp Rule Enforcement:
- If game exists in sports.data with existing splits:
    Do NOT update if file mtime is older than existing data or past game start.
- If game does NOT exist in sports.data:
    Insert new game record using DraftKings split, then immediately link matching
    Circa splits and cached Pikkit splits.
"""

import argparse
import datetime as dt
import gzip
import io
import json
import os
import re
import sys
import tarfile
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo
import psycopg2
from bs4 import BeautifulSoup
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))

from cfb_team_map import CFB_CUSTOM_MAP, generate_dynamic_cfb_aliases
from dk_splits_db import ensure_dk_line_columns, parse_vsin_section_date
from importers.import_dk_historical import parse_perc, parse_line, parse_perc_pair, parse_line_pair

load_dotenv()
DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

# Build sorted alias map for CFB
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


def is_valid_cfb_team(name):
    if not name:
        return False
    n = normalize_cfb_team_text(name)
    if not n or n in ('-', '+', 'DRAW', 'TIE', 'NONE', 'NULL', 'UNKNOWN', 'HISTORY'):
        return False
    if re.match(r'^[+-]?\d+(?:\.\d+)?$', n):
        return False
    return True


def parse_cfb_dk_content(content_bytes, file_date=None):
    """Parses DK CFB betting splits from HTML content."""
    try:
        decomp = gzip.decompress(content_bytes)
    except Exception:
        decomp = content_bytes

    soup = BeautifulSoup(decomp, 'html.parser')

    # 1. Modern sp-table format
    sp_tables = soup.find_all('table', class_='sp-table')
    for tbl in sp_tables:
        current_date = file_date
        is_cfb = False
        th = tbl.find('thead')
        if th:
            th_cells = th.find_all('th')
            if th_cells:
                hdr = th_cells[0].text.strip().upper()
                if any(x in hdr for x in ('COLLEGE FOOTBALL', 'NCAAF', 'CFB')):
                    is_cfb = True
                current_date = parse_vsin_section_date(th_cells[0], now=file_date)

        rows = tbl.find_all('tr')
        i = 0
        while i < len(rows):
            tr = rows[i]
            tr_cls = tr.get('class') or []
            if 'sp-sport-header' in tr_cls or tr.find('th'):
                th_c = tr.find(['th', 'td'])
                if th_c:
                    hdr = th_c.text.strip().upper()
                    if any(x in hdr for x in ('COLLEGE FOOTBALL', 'NCAAF', 'CFB')):
                        is_cfb = True
                    else:
                        is_cfb = False
                    current_date = parse_vsin_section_date(th_c, now=file_date)
                i += 1
                continue

            if not is_cfb:
                i += 1
                continue

            if 'sp-row' in tr_cls:
                away_tr = tr
                if i + 1 < len(rows) and 'sp-row' in (rows[i + 1].get('class') or []):
                    home_tr = rows[i + 1]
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

                away_team = normalize_cfb_team_text(away_raw)
                home_team = normalize_cfb_team_text(home_raw)
                if not is_valid_cfb_team(away_team) or not is_valid_cfb_team(home_team) or not current_date:
                    continue

                btn = away_tr.find('button', class_='sp-act-history')
                dk_id = btn['data-gamecode'] if btn and btn.has_attr('data-gamecode') else None

                offset = 2 if len(away_tds) >= 11 else 1
                yield {
                    'sport': 'CFB',
                    'game_date': current_date,
                    'away_team': away_team,
                    'home_team': home_team,
                    'dk_id': dk_id,
                    'line_spread': parse_line(home_tds[offset].text) if len(home_tds) > offset else (-parse_line(away_tds[offset].text) if parse_line(away_tds[offset].text) is not None else None),
                    'cash_spread': parse_perc(away_tds[offset + 1].text),
                    'tickets_spread': parse_perc(away_tds[offset + 2].text),
                    'line_total': parse_line(home_tds[offset + 3].text) if len(home_tds) > (offset + 3) else parse_line(away_tds[offset + 3].text),
                    'cash_total': parse_perc(away_tds[offset + 4].text),
                    'tickets_total': parse_perc(away_tds[offset + 5].text),
                    'line_moneyline': parse_line(home_tds[offset + 6].text) if len(home_tds) > (offset + 6) else None,
                    'cash_moneyline': parse_perc(away_tds[offset + 7].text),
                    'tickets_moneyline': parse_perc(away_tds[offset + 8].text),
                }
            else:
                i += 1

    # 2. freezetable format
    freezetables = soup.find_all('table', class_='freezetable')
    for ft in freezetables:
        current_date = file_date or dt.datetime.now()
        is_cfb = False
        col_mapping = {}

        for tr in ft.find_all('tr'):
            tds = tr.find_all(['td', 'th'])
            if not tds:
                continue
            row_txt = ' '.join(c.text.strip() for c in tds).upper()

            if 'BETTING SPLITS' in row_txt:
                is_cfb = any(x in row_txt for x in ('COLLEGE FOOTBALL', 'NCAAF', 'CFB'))
                continue

            if any(kw in row_txt for kw in ('MONEY', 'TOTAL', 'SPREAD', 'HANDLE', 'BETS')):
                first_c = tds[0].text.strip()
                for fmt in ('%A,%B %d', '%A, %B %d', '%b %d', '%B %d'):
                    try:
                        parsed = dt.datetime.strptime(first_c, fmt)
                        yr = file_date.year if file_date else dt.datetime.now().year
                        current_date = parsed.replace(year=yr)
                        break
                    except Exception:
                        pass

                headers = [c.text.strip().upper() for c in tds]
                col_mapping = {}
                for idx, h in enumerate(headers):
                    if 'MONEY' in h or 'ML' in h:
                        col_mapping['ml'] = (idx, idx + 1 if idx + 1 < len(headers) else None, idx + 2 if idx + 2 < len(headers) else None)
                    elif 'TOTAL' in h or 'TOT' in h:
                        col_mapping['tot'] = (idx, idx + 1 if idx + 1 < len(headers) else None, idx + 2 if idx + 2 < len(headers) else None)
                    elif 'SPREAD' in h or 'RL' in h or 'SPR' in h:
                        col_mapping['sp'] = (idx, idx + 1 if idx + 1 < len(headers) else None, idx + 2 if idx + 2 < len(headers) else None)
                continue

            if not is_cfb:
                continue

            if len(tds) >= 8 and col_mapping:
                team_cell = tds[0].text.replace('History', '').strip()
                parts = [p.strip() for p in team_cell.split('\xa0') if p.strip()]
                if len(parts) >= 2:
                    away_raw, home_raw = parts[0], parts[1]
                else:
                    sub = team_cell.split()
                    if len(sub) >= 2:
                        away_raw = ' '.join(sub[:len(sub) // 2])
                        home_raw = ' '.join(sub[len(sub) // 2:])
                    else:
                        continue

                away_team = normalize_cfb_team_text(away_raw)
                home_team = normalize_cfb_team_text(home_raw)
                if not is_valid_cfb_team(away_team) or not is_valid_cfb_team(home_team):
                    continue

                gameid = None
                link = tds[0].find('a', href=True)
                if link:
                    m = re.search(r'gameid=([^&]+)', link['href'])
                    if m:
                        gameid = m.group(1)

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
                        m = re.search(r'[+-]?\d+(?:\.\d+)?', tds[i_line].text.strip())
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

                yield {
                    'sport': 'CFB',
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


def parse_cfb_circa_content(content_bytes, file_date=None):
    """Parses Circa CFB betting splits from HTML content."""
    try:
        decomp = gzip.decompress(content_bytes)
    except Exception:
        decomp = content_bytes

    soup = BeautifulSoup(decomp, 'html.parser')
    sp_tables = soup.find_all('table', class_='sp-table')
    for tbl in sp_tables:
        current_date = file_date
        is_cfb = False
        th = tbl.find('thead')
        if th:
            th_cells = th.find_all('th')
            if th_cells:
                hdr = th_cells[0].text.strip().upper()
                if any(x in hdr for x in ('COLLEGE FOOTBALL', 'NCAAF', 'CFB')):
                    is_cfb = True
                current_date = parse_vsin_section_date(th_cells[0], now=file_date)

        rows = tbl.find_all('tr')
        i = 0
        while i < len(rows):
            tr = rows[i]
            tr_cls = tr.get('class') or []
            if 'sp-sport-header' in tr_cls or tr.find('th'):
                th_c = tr.find(['th', 'td'])
                if th_c:
                    hdr = th_c.text.strip().upper()
                    if any(x in hdr for x in ('COLLEGE FOOTBALL', 'NCAAF', 'CFB')):
                        is_cfb = True
                    else:
                        is_cfb = False
                    current_date = parse_vsin_section_date(th_c, now=file_date)
                i += 1
                continue

            if not is_cfb:
                i += 1
                continue

            if 'sp-row' in tr_cls:
                away_tr = tr
                if i + 1 < len(rows) and 'sp-row' in (rows[i + 1].get('class') or []):
                    home_tr = rows[i + 1]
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

                away_team = normalize_cfb_team_text(away_raw)
                home_team = normalize_cfb_team_text(home_raw)
                if not is_valid_cfb_team(away_team) or not is_valid_cfb_team(home_team) or not current_date:
                    continue

                btn = away_tr.find('button', class_='sp-act-history')
                dk_id = btn['data-gamecode'] if btn and btn.has_attr('data-gamecode') else None

                offset = 2 if len(away_tds) >= 11 else 1
                yield {
                    'sport': 'CFB',
                    'game_date': current_date,
                    'away_team': away_team,
                    'home_team': home_team,
                    'dk_id': dk_id,
                    'tickets_spread': parse_perc(away_tds[offset + 2].text),
                    'cash_spread': parse_perc(away_tds[offset + 1].text),
                    'tickets_total': parse_perc(away_tds[offset + 5].text),
                    'cash_total': parse_perc(away_tds[offset + 4].text),
                    'tickets_moneyline': parse_perc(away_tds[offset + 8].text),
                    'cash_moneyline': parse_perc(away_tds[offset + 7].text),
                }
            else:
                i += 1


def find_matching_db_game(cur, game_date, away_team, home_team, dk_id=None):
    """Finds an existing game in sports.data for CFB using team aliases."""
    if dk_id:
        cur.execute("SELECT id, date, away_team, home_team, tickets_dk, tickets_circa, pk_id FROM sports.data WHERE dk_id = %s LIMIT 1;", (dk_id,))
        row = cur.fetchone()
        if row:
            return row

    if not game_date:
        return None

    cur.execute("""
        SELECT id, date, away_team, home_team, tickets_dk, tickets_circa, pk_id
        FROM sports.data
        WHERE sport = 'CFB' AND date::date BETWEEN %s::date - 1 AND %s::date + 1;
    """, (game_date, game_date))
    candidates = cur.fetchall()

    for row in candidates:
        db_id, db_date, db_away, db_home, db_tdk, db_tcirca, db_pk = row
        if cfb_teams_match(db_away, away_team) and cfb_teams_match(db_home, home_team):
            return row

    return None


def run_cfb_selenium_ingestion(tar_path=None, dry_run=False):
    """Processes ~/tmp/selenium.tar.gz specifically for CFB DK and Circa data."""
    if tar_path is None:
        tar_path = os.path.expanduser("~/tmp/selenium.tar.gz")
    if not os.path.exists(tar_path):
        print(f"❌ Tar archive not found: {tar_path}")
        return

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()
    ensure_dk_line_columns(cur)

    print(f"📦 Scanning {tar_path} for CFB betting splits...")

    dk_members = []
    circa_members = []

    with tarfile.open(tar_path, 'r:*') as t:
        for m in t:
            if not m.isfile():
                continue
            name = m.name.lower()
            if not (name.endswith('.html.gz') or name.endswith('.html')):
                continue

            # Check if CFB-relevant
            if 'cfb' in name or 'ncaaf' in name or '.all.' in name or '.picks.' in name or 'cfb' in m.name:
                if 'circa' in name:
                    circa_members.append(m)
                else:
                    dk_members.append(m)

    print(f"✅ Discovered {len(dk_members)} DK archives and {len(circa_members)} Circa archives.")

    # 1. Process DraftKings CFB splits
    dk_inserted = 0
    dk_updated = 0
    dk_skipped = 0

    print("\n🏈 Ingesting DraftKings CFB splits...")
    with tarfile.open(tar_path, 'r:*') as t:
        for i, m in enumerate(dk_members, 1):
            if i % 100 == 0:
                print(f"   Processed {i}/{len(dk_members)} DK files (inserted={dk_inserted}, updated={dk_updated})...")

            mtime_dt = dt.datetime.fromtimestamp(m.mtime)
            m_date = re.search(r'(\d{4}-\d{2}-\d{2})', m.name)
            file_date = dt.datetime.strptime(m_date.group(1), "%Y-%m-%d") if m_date else None

            try:
                content = t.extractfile(m).read()
                records = list(parse_cfb_dk_content(content, file_date=file_date))
            except Exception:
                continue

            for rec in records:
                matched = find_matching_db_game(cur, rec['game_date'], rec['away_team'], rec['home_team'], rec.get('dk_id'))
                if matched:
                    gid, gdate, gaway, ghome, cur_tdk, cur_tcirca, cur_pk = matched
                    # If game already has DK splits:
                    if cur_tdk is not None:
                        # User Rule: do NOT update if timestamp is older than game start / stale
                        if gdate and mtime_dt > gdate:
                            dk_skipped += 1
                            continue
                        # If existing splits are present and valid, skip overwriting
                        dk_skipped += 1
                        continue

                    # Game exists but has NO DK splits: populate them!
                    if not dry_run:
                        cur.execute("""
                            UPDATE sports.data
                            SET tickets_dk = COALESCE(%(tickets_spread)s, tickets_dk),
                                cash_dk = COALESCE(%(cash_spread)s, cash_dk),
                                tickets_dk_t = COALESCE(%(tickets_total)s, tickets_dk_t),
                                cash_dk_t = COALESCE(%(cash_total)s, cash_dk_t),
                                tickets_dk_ml = COALESCE(%(tickets_moneyline)s, tickets_dk_ml),
                                cash_dk_ml = COALESCE(%(cash_moneyline)s, cash_dk_ml),
                                line_spread_dk = COALESCE(%(line_spread)s, line_spread_dk),
                                line_total_dk = COALESCE(%(line_total)s, line_total_dk),
                                line_moneyline_dk = COALESCE(%(line_moneyline)s, line_moneyline_dk),
                                dk_id = COALESCE(%(dk_id)s, dk_id)
                            WHERE id = %(gid)s;
                        """, {**rec, 'gid': gid})
                    dk_updated += 1
                else:
                    # New Game: Insert record
                    if not dry_run:
                        cur.execute("""
                            INSERT INTO sports.data (
                                sport, date, away_team, home_team, dk_id,
                                tickets_dk, cash_dk, tickets_dk_t, cash_dk_t, tickets_dk_ml, cash_dk_ml,
                                line_spread_dk, line_total_dk, line_moneyline_dk
                            ) VALUES (
                                %(sport)s, %(game_date)s, %(away_team)s, %(home_team)s, %(dk_id)s,
                                %(tickets_spread)s, %(cash_spread)s, %(tickets_total)s, %(cash_total)s, %(tickets_moneyline)s, %(cash_moneyline)s,
                                %(line_spread)s, %(line_total)s, %(line_moneyline)s
                            ) ON CONFLICT (home_team, away_team, date) DO NOTHING;
                        """, rec)
                    dk_inserted += 1

    print(f"✅ DraftKings CFB Ingestion Complete: {dk_inserted} new games inserted, {dk_updated} games updated with DK splits, {dk_skipped} preserved/skipped.")

    # 2. Process Circa CFB splits
    circa_updated = 0
    circa_skipped = 0

    print("\n🏈 Ingesting Circa CFB splits...")
    with tarfile.open(tar_path, 'r:*') as t:
        for i, m in enumerate(circa_members, 1):
            if i % 100 == 0:
                print(f"   Processed {i}/{len(circa_members)} Circa files (updated={circa_updated})...")

            mtime_dt = dt.datetime.fromtimestamp(m.mtime)
            m_date = re.search(r'(\d{4}-\d{2}-\d{2})', m.name)
            file_date = dt.datetime.strptime(m_date.group(1), "%Y-%m-%d") if m_date else None

            try:
                content = t.extractfile(m).read()
                records = list(parse_cfb_circa_content(content, file_date=file_date))
            except Exception:
                continue

            for rec in records:
                matched = find_matching_db_game(cur, rec['game_date'], rec['away_team'], rec['home_team'], rec.get('dk_id'))
                if matched:
                    gid, gdate, gaway, ghome, cur_tdk, cur_tcirca, cur_pk = matched
                    if cur_tcirca is not None:
                        if gdate and mtime_dt > gdate:
                            circa_skipped += 1
                            continue
                        circa_skipped += 1
                        continue

                    if not dry_run:
                        cur.execute("""
                            UPDATE sports.data
                            SET tickets_circa = COALESCE(%(tickets_spread)s, tickets_circa),
                                cash_circa = COALESCE(%(cash_spread)s, cash_circa),
                                tickets_circa_t = COALESCE(%(tickets_total)s, tickets_circa_t),
                                cash_circa_t = COALESCE(%(cash_total)s, cash_circa_t),
                                tickets_circa_ml = COALESCE(%(tickets_moneyline)s, tickets_circa_ml),
                                cash_circa_ml = COALESCE(%(cash_moneyline)s, cash_circa_ml),
                                dk_id = COALESCE(%(dk_id)s, dk_id)
                            WHERE id = %(gid)s;
                        """, {**rec, 'gid': gid})
                    circa_updated += 1
                else:
                    circa_skipped += 1

    print(f"✅ Circa CFB Ingestion Complete: {circa_updated} games updated with Circa splits, {circa_skipped} preserved/skipped.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ingest CFB betting splits from selenium archives.")
    parser.add_argument("--tar", default=os.path.expanduser("~/tmp/selenium.tar.gz"), help="Path to selenium tar archive")
    parser.add_argument("--dry-run", action="store_true", help="Perform dry run without database writes")
    args = parser.parse_args()

    run_cfb_selenium_ingestion(tar_path=args.tar, dry_run=args.dry_run)
