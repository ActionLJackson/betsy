#!/usr/bin/env python3
"""
Script to link VSiN picks (temp.picks) with games in sports.data table.
Uses DraftKings gamecodes from selenium HTML split files, direct vsingameid matches,
pick text team extraction, and intelligent LLM matching fallback via agy CLI (low effort) or codex CLI (luna-5.6 low effort).
"""

import argparse
import glob
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timedelta

import psycopg2
from bs4 import BeautifulSoup
from dotenv import load_dotenv

# LLM matching fallback uses local agy CLI (low effort) or codex CLI (luna-5.6 low effort)

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

MLB_MAP = {
    'NYM': 'New York Mets', 'METS': 'New York Mets',
    'ATL': 'Atlanta Braves', 'BRAVES': 'Atlanta Braves',
    'PHI': 'Philadelphia Phillies', 'PHILLIES': 'Philadelphia Phillies',
    'WSH': 'Washington Nationals', 'WAS': 'Washington Nationals', 'NATIONALS': 'Washington Nationals', 'NATS': 'Washington Nationals',
    'MIA': 'Miami Marlins', 'MARLINS': 'Miami Marlins',
    'CHC': 'Chicago Cubs', 'CUBS': 'Chicago Cubs',
    'MIL': 'Milwaukee Brewers', 'BREWERS': 'Milwaukee Brewers',
    'STL': 'St. Louis Cardinals', 'CARDINALS': 'St. Louis Cardinals',
    'CIN': 'Cincinnati Reds', 'REDS': 'Cincinnati Reds',
    'PIT': 'Pittsburgh Pirates', 'PIRATES': 'Pittsburgh Pirates',
    'LAD': 'Los Angeles Dodgers', 'LA': 'Los Angeles Dodgers', 'DODGERS': 'Los Angeles Dodgers',
    'SD': 'San Diego Padres', 'SDG': 'San Diego Padres', 'PADRES': 'San Diego Padres',
    'SF': 'San Francisco Giants', 'SFO': 'San Francisco Giants', 'GIANTS': 'San Francisco Giants',
    'ARI': 'Arizona Diamondbacks', 'DIAMONDBACKS': 'Arizona Diamondbacks', 'DBACKS': 'Arizona Diamondbacks', 'D-BACKS': 'Arizona Diamondbacks',
    'COL': 'Colorado Rockies', 'ROCKIES': 'Colorado Rockies',
    'NYY': 'New York Yankees', 'YANKEES': 'New York Yankees',
    'BAL': 'Baltimore Orioles', 'ORIOLES': 'Baltimore Orioles',
    'BOS': 'Boston Red Sox', 'RED SOX': 'Boston Red Sox',
    'TB': 'Tampa Bay Rays', 'TAM': 'Tampa Bay Rays', 'RAYS': 'Tampa Bay Rays',
    'TOR': 'Toronto Blue Jays', 'BLUE JAYS': 'Toronto Blue Jays', 'JAYS': 'Toronto Blue Jays',
    'CLE': 'Cleveland Guardians', 'GUARDIANS': 'Cleveland Guardians',
    'MIN': 'Minnesota Twins', 'TWINS': 'Minnesota Twins',
    'DET': 'Detroit Tigers', 'TIGERS': 'Detroit Tigers',
    'CWS': 'Chicago White Sox', 'CHW': 'Chicago White Sox', 'WHITE SOX': 'Chicago White Sox',
    'KC': 'Kansas City Royals', 'KCR': 'Kansas City Royals', 'ROYALS': 'Kansas City Royals',
    'HOU': 'Houston Astros', 'ASTROS': 'Houston Astros',
    'TEX': 'Texas Rangers', 'RANGERS': 'Texas Rangers',
    'SEA': 'Seattle Mariners', 'MARINERS': 'Seattle Mariners',
    'OAK': 'Oakland Athletics', 'ATH': 'Oakland Athletics', 'ATHLETICS': 'Oakland Athletics',
    'LAA': 'Los Angeles Angels', 'ANGELS': 'Los Angeles Angels'
}


def remove_accents(input_str):
    if not input_str:
        return ''
    nfkd = unicodedata.normalize('NFKD', input_str)
    return ''.join([c for c in nfkd if not unicodedata.combining(c)])


def norm_team(t):
    if not t:
        return ''
    t_clean = re.sub(r'\[.*?\]', '', t).strip()
    if t_clean.upper() in MLB_MAP:
        t = MLB_MAP[t_clean.upper()]
    return re.sub(r'[^a-z0-9]', '', remove_accents(t).lower())


def ensure_columns(cur):
    cur.execute("ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS sports_data_id integer;")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_temp_picks_sports_data_id ON temp.picks(sports_data_id);")


def extract_gamecodes_from_selenium():
    """
    Parses all selenium/dk-*.all.html.gz files and maps:
    (date_str, norm_away, norm_home) -> gamecode
    Uses a persistent disk cache keyed by file path and mtime to avoid re-parsing
    120+ historical HTML split files on every run.
    """
    cache_path = os.path.join(os.path.dirname(__file__), 'selenium', '.gamecodes_cache.json')
    cache = {}
    if os.path.exists(cache_path):
        try:
            with open(cache_path, 'r', encoding='utf-8') as cf:
                cache = json.load(cf)
        except Exception:
            cache = {}

    gamecode_map = {}
    files = sorted(glob.glob('selenium/dk-*.all.html.gz') + glob.glob('todays_splits/dk*.html*'))
    cache_dirty = False

    for fpath in files:
        m_date = re.search(r'(\d{4}-\d{2}-\d{2})', fpath)
        date_str = m_date.group(1) if m_date else None
        if not date_str:
            continue

        try:
            mtime = os.path.getmtime(fpath)
        except OSError:
            mtime = 0

        cached_entry = cache.get(fpath)
        if cached_entry and cached_entry.get('mtime') == mtime:
            for away, home, gcode in cached_entry.get('mappings', []):
                gamecode_map[(date_str, away, home)] = gcode
            continue

        cache_dirty = True
        file_mappings = []
        try:
            if fpath.endswith('.gz'):
                with gzip.open(fpath, 'rb') as f:
                    content = f.read()
            else:
                with open(fpath, 'rb') as f:
                    content = f.read()
            soup = BeautifulSoup(content, 'html.parser')
        except Exception:
            continue

        rows = soup.find_all('tr')
        i = 0
        while i < len(rows):
            tr1 = rows[i]
            team_link1 = tr1.find('a', class_='sp-team-link')
            if team_link1 and i + 1 < len(rows):
                tr2 = rows[i + 1]
                team_link2 = tr2.find('a', class_='sp-team-link')
                if team_link2:
                    away = team_link1.text.strip()
                    home = team_link2.text.strip()
                    btn = tr1.find('button', class_='sp-act-count') or tr2.find('button', class_='sp-act-count')
                    btn_hist = tr1.find('button', class_='sp-act-history') or tr2.find('button', class_='sp-act-history')

                    gcode = None
                    if btn and btn.get('data-gamecode'):
                        gcode = btn.get('data-gamecode')
                    elif btn_hist and btn_hist.get('data-gamecode'):
                        gcode = btn_hist.get('data-gamecode')

                    if gcode:
                        n_away, n_home = norm_team(away), norm_team(home)
                        key = (date_str, n_away, n_home)
                        gamecode_map[key] = gcode
                        file_mappings.append((n_away, n_home, gcode))
                    i += 2
                    continue
            i += 1

        cache[fpath] = {'mtime': mtime, 'mappings': file_mappings}

    if cache_dirty:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            temp_cache = f"{cache_path}.tmp"
            with open(temp_cache, 'w', encoding='utf-8') as cf:
                json.dump(cache, cf)
            os.replace(temp_cache, cache_path)
        except Exception:
            pass

    return gamecode_map


def norm_person_name(name):
    if not name: return ''
    nfkd = unicodedata.normalize('NFKD', re.sub(r'\[.*?\]|\(.*?\)', '', name))
    clean = ''.join([c for c in nfkd if not unicodedata.combining(c)])
    words = [w.lower() for w in re.findall(r'[A-Za-z]+', clean) if len(w) >= 2]
    return ' '.join(words)


def match_person_names(n1, n2):
    norm1, norm2 = norm_person_name(n1), norm_person_name(n2)
    if not norm1 or not norm2: return False
    if norm1 == norm2: return True
    w1, w2 = set(norm1.split()), set(norm2.split())
    if len(w1) >= 1 and len(w2) >= 1:
        if list(w1)[-1] == list(w2)[-1]:
            if len(w1) == 1 or len(w2) == 1: return True
            if list(w1)[0][0] == list(w2)[0][0]: return True
    return False


def fast_text_date_extract(pick_text, created_at):
    if not pick_text or not created_at:
        return None
    m = re.search(r'\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{1,2})\b', pick_text, re.I)
    if m:
        try:
            m_str, d_str = m.group(1), m.group(2)
            dt = datetime.strptime(f"{m_str} {d_str} {created_at.year}", "%b %d %Y")
            return dt.strftime("%Y-%m-%d")
        except Exception:
            pass
    return None


def extract_match_date(vsingameid, pick_text, created_at):
    if vsingameid:
        m = re.search(r'^(\d{4})(\d{2})(\d{2})', vsingameid)
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if pick_text:
        m = re.search(r'eventdate=(\d{4}-\d{2}-\d{2})', pick_text)
        if m:
            return m.group(1)
        fast_dt = fast_text_date_extract(pick_text, created_at)
        if fast_dt:
            return fast_dt
    if created_at:
        return str(created_at.date())
    return ""


def is_season_future_prop(text):
    """
    Returns True if the pick text represents a long-term season future, award,
    win total, or season-scale statistical prop (e.g. passing yards >= 500, rushing/rec >= 250),
    preventing it from improperly attaching to a single game card.
    """
    if not text:
        return False
    txt = text.upper()

    # 1. Season / championship / awards keywords (carefully avoiding soccer leagues like England Championship)
    season_keywords = [
        r'\bREGULAR SEASON\b',
        r'\bSEASON WINS?\b',
        r'\bWIN TOTAL\b',
        r'\bWINS TOTAL\b',
        r'\bSUPER BOWL\b',
        r'\bTO WIN THE SUPER BOWL\b',
        r'\bTO MAKE THE PLAYOFFS\b',
        r'\bTO MISS THE PLAYOFFS\b',
        r'\bMAKE PLAYOFFS\b',
        r'\bMISS PLAYOFFS\b',
        r'\bCONFERENCE CHAMPION(?:SHIP)?\b',
        r'\bDIVISION WINNER\b',
        r'\bDIVISION CHAMPION\b',
        r'\bROOKIE OF THE YEAR\b',
        r'\bMOST VALUABLE PLAYER\b',
        r'\b\bMVP\b',
        r'\bCY YOUNG\b',
        r'\bHEISMAN\b',
        r'\bNATIONAL CHAMPIONSHIP\b',
        r'\bWORLD SERIES CHAMPION\b',
        r'\bSTANLEY CUP\b',
        r'\bTO WIN\s+(?:THE\s+)?(?:EAST|WEST|NORTH|SOUTH|AFC|NFC|AL|NL)\b',
    ]
    for pattern in season_keywords:
        if re.search(pattern, txt):
            return True

    # 2. Season-scale statistical prop thresholds (passing yards >= 500, rushing/rec >= 250, TDs >= 5.5, season wins >= 3)
    m_stat = re.search(r'\b(?:OVER|UNDER)\s*\(?(\d+(?:\.\d+)?)\)?\s*(?:\[\s*)?([A-Za-z0-9 +/]+?)(?:\]|\s*\([-+0-9]+\)|$)', txt)
    if m_stat:
        try:
            line_val = float(m_stat.group(1))
            stat_name = m_stat.group(2).strip()

            # Passing yards >= 500.0 (NFL single-game lines are ~200-320, season lines are 3000-4500)
            if re.search(r'\b(?:PASS|PASSING)\s*(?:YARDS?|YDS?)\b', stat_name) and line_val >= 500.0:
                return True

            # Rushing / Receiving yards >= 250.0 (NFL single-game lines are ~30-110, season lines are 600-1500)
            if re.search(r'\b(?:RUSH|RUSHING|REC|RECEIVING)\s*(?:YARDS?|YDS?)\b', stat_name) and line_val >= 250.0:
                return True

            # Any generic yards >= 250.0
            if re.search(r'\b(?:YARDS?|YDS?)\b', stat_name) and line_val >= 250.0:
                return True

            # Passing TDs >= 8.0 (single-game max 4-5, season lines 18-35)
            if re.search(r'\b(?:PASS|PASSING)\s*TDS?\b', stat_name) and line_val >= 8.0:
                return True

            # Rushing / Receiving TDs >= 5.5 (single-game max 2-3, season lines 6-15)
            if re.search(r'\b(?:RUSH|REC|RECEIVING|RUSHING)\s*TDS?\b', stat_name) and line_val >= 5.5:
                return True

            # Season win total like OVER 8.5 [ Wins ] or OVER 9.5 WINS
            if re.search(r'\bWINS?\b', stat_name) and line_val >= 3.0:
                return True
        except (ValueError, TypeError):
            pass

    return False


def match_picks(use_llm=True, days=1):
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    load_dotenv('.env.local')
    load_dotenv('.env')

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    ensure_columns(cur)

    print("Step 1: Extracting gamecodes from selenium HTML split files...")
    selenium_map = extract_gamecodes_from_selenium()
    print(f"Extracted {len(selenium_map)} gamecode mappings from selenium split files.")

    print("\nStep 2: Indexing games from sports.data...")
    gamecode_to_sports_id = {}
    sports_by_date_teams = {}
    sports_teams_only = {}
    sports_by_date_list = {}
    existing_dkids = {}

    if days and days <= 14:
        cur.execute("""
            SELECT id, date::date, sport, away_team, home_team, dk_id 
            FROM sports.data 
            WHERE date >= CURRENT_DATE - INTERVAL '14 days'
            ORDER BY date DESC;
        """)
        sports_rows = cur.fetchall()
        cur.execute("SELECT dk_id, id FROM sports.data WHERE dk_id IS NOT NULL AND dk_id != '';")
        for dkid, gid in cur.fetchall():
            gamecode_to_sports_id[dkid] = gid
            existing_dkids[gid] = dkid
    else:
        cur.execute("SELECT id, date::date, sport, away_team, home_team, dk_id FROM sports.data ORDER BY date DESC;")
        sports_rows = cur.fetchall()

    for r in sports_rows:
        gid, gdate, sport, away, home, dkid = r
        d_str = str(gdate)
        if dkid:
            gamecode_to_sports_id[dkid] = gid
            existing_dkids[gid] = dkid

        na, nh = norm_team(away), norm_team(home)
        sports_by_date_teams[(d_str, na, nh)] = gid
        if (na, nh) not in sports_teams_only:
            sports_teams_only[(na, nh)] = []
        sports_teams_only[(na, nh)].append((gid, d_str, away, home))

        if d_str not in sports_by_date_list:
            sports_by_date_list[d_str] = []
        sports_by_date_list[d_str].append(r)

    # Map selenium gamecodes to sports.data IDs
    updates = []
    for (d_str, na, nh), gcode in selenium_map.items():
        gid = None
        if (d_str, na, nh) in sports_by_date_teams:
            gid = sports_by_date_teams[(d_str, na, nh)]
        elif (na, nh) in sports_teams_only:
            for candidate_gid, candidate_date, _, _ in sports_teams_only[(na, nh)]:
                if abs((datetime.strptime(candidate_date, '%Y-%m-%d') - datetime.strptime(d_str, '%Y-%m-%d')).days) <= 1:
                    gid = candidate_gid
                    break
        if gid:
            gamecode_to_sports_id[gcode] = gid
            if not existing_dkids.get(gid):
                updates.append((gcode, gid))
                existing_dkids[gid] = gcode

    if updates:
        from psycopg2.extras import execute_batch
        execute_batch(cur, "UPDATE sports.data SET dk_id = %s WHERE id = %s AND (dk_id IS NULL OR dk_id = '');", updates)
        print(f"Updated {len(updates)} game(s) with new dk_id in sports.data.")

    print(f"Mapped {len(gamecode_to_sports_id)} VSiN gamecodes to sports.data IDs.")

    # Mark all season/futures props as sports_data_id = -1 so they are never linked to single-game rows in sports.data
    cur.execute("""
        SELECT mid, pick_text FROM temp.picks 
        WHERE (sports_data_id IS NULL OR sports_data_id >= 0)
          AND pick_text IS NOT NULL AND pick_text != '';
    """)
    candidate_future_picks = cur.fetchall()
    future_mids = [r[0] for r in candidate_future_picks if is_season_future_prop(r[1])]
    if future_mids:
        cur.execute("UPDATE temp.picks SET sports_data_id = -1 WHERE mid = ANY(%s);", (future_mids,))
        print(f"Marked/unlinked {len(future_mids)} season/futures prop picks with sports_data_id = -1.")

    # Step 2b: Fast direct SQL linking for all picks where vsingameid matches sports.data.dk_id
    cur.execute("""
        UPDATE temp.picks p
        SET sports_data_id = s.id
        FROM sports.data s
        WHERE s.dk_id = p.vsingameid
          AND (p.sports_data_id IS NULL OR p.sports_data_id = 0)
          AND p.vsingameid IS NOT NULL AND p.vsingameid <> '';
    """)
    direct_sql_linked = cur.rowcount
    if direct_sql_linked > 0:
        print(f"Directly linked {direct_sql_linked} picks where vsingameid matched sports.data.dk_id.")

    # Mark non-team sports as evaluated (-1) so they aren't repeatedly processed
    cur.execute("""
        UPDATE temp.picks 
        SET sports_data_id = -1 
        WHERE (sports_data_id IS NULL OR sports_data_id = 0)
          AND UPPER(sport) IN ('GOLF', 'HORSE', 'NASCAR');
    """)

    print(f"\nStep 3: Matching temp.picks to sports.data for the last {days} days (plus ungraded upcoming picks)...")
    cur.execute("""
        SELECT mid, vsingameid, sport, expert_name, pick_text, created_at, sports_data_id
        FROM temp.picks
        WHERE (created_at >= CURRENT_DATE - %s * INTERVAL '1 day' OR result IS NULL)
          AND (sports_data_id IS NULL OR sports_data_id = 0)
        ORDER BY created_at DESC;
    """, (days,))
    unlinked_picks = cur.fetchall()
    print(f"Found {len(unlinked_picks)} unlinked picks in temp.picks.")

    linked_gamecode_count = 0
    linked_team_count = 0
    remaining_unlinked = []

    for pick in unlinked_picks:
        mid, vsingameid, sport, expert, pick_text, created_at, _ = pick
        if is_season_future_prop(pick_text):
            cur.execute("UPDATE temp.picks SET sports_data_id = -1 WHERE mid = %s;", (mid,))
            continue
        pdate_str = extract_match_date(vsingameid, pick_text, created_at)

        # Extract gamecode
        gcode = None
        if vsingameid:
            m = re.search(r'([A-Za-z0-9]+)', vsingameid)
            if m:
                gcode = m.group(1)
        if not gcode and pick_text:
            m = re.search(r'gameid=([A-Za-z0-9]+)', pick_text)
            if m:
                gcode = m.group(1)

        matched_gid = None

        # 1. Direct gamecode match
        if gcode and gcode in gamecode_to_sports_id:
            matched_gid = gamecode_to_sports_id[gcode]
            linked_gamecode_count += 1

        # 2. Text team extraction match (MUST match both opponents or teams)
        if not matched_gid and pick_text:
            clean_text = re.sub(r'\[(.*)\]\(/propicks/game/\?[^)]+\)', r'\1', pick_text)
            clean_text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', clean_text)
            clean_text = re.sub(r'\(/propicks/game/\?[^)]+\)', '', clean_text)
            clean_for_match = re.sub(r'\([^)]*\)', '', clean_text)
            clean_for_match = re.sub(r'\[\s*\d+(?:\.\d+)?\s+units?\s*\]', '', clean_for_match, flags=re.IGNORECASE)

            m_vs = re.search(r'([A-Za-z0-9\s/.]+?)\s+(?:vs\.?|at)\s+([A-Za-z0-9\s/.]+)', clean_for_match, re.IGNORECASE)
            sport_upper = (sport or "").upper()
            is_tennis = any(s in sport_upper for s in ["TEN", "TENNIS"])
            is_baseball = any(s in sport_upper for s in ["MLB", "CBASE", "BASEBALL"])
            is_target = is_tennis or is_baseball or any(s in sport_upper for s in ["UFC", "MMA"])

            if m_vs:
                p1_raw = m_vs.group(1).split(" - ")[-1].strip()
                p2_raw = m_vs.group(2).split(" - ")[0].split(" [")[0].strip()

                t1, t2 = norm_team(p1_raw), norm_team(p2_raw)
                if (pdate_str, t1, t2) in sports_by_date_teams:
                    matched_gid = sports_by_date_teams[(pdate_str, t1, t2)]
                elif (pdate_str, t2, t1) in sports_by_date_teams:
                    matched_gid = sports_by_date_teams[(pdate_str, t2, t1)]
                elif (t1, t2) in sports_teams_only:
                    max_days = 0 if is_baseball else 3
                    for c_gid, c_date, _, _ in sports_teams_only[(t1, t2)]:
                        day_diff = abs((datetime.strptime(c_date, '%Y-%m-%d') - datetime.strptime(pdate_str, '%Y-%m-%d')).days) if pdate_str else 0
                        if day_diff <= max_days:
                            matched_gid = c_gid
                            break
                elif (t2, t1) in sports_teams_only:
                    max_days = 0 if is_baseball else 3
                    for c_gid, c_date, _, _ in sports_teams_only[(t2, t1)]:
                        day_diff = abs((datetime.strptime(c_date, '%Y-%m-%d') - datetime.strptime(pdate_str, '%Y-%m-%d')).days) if pdate_str else 0
                        if day_diff <= max_days:
                            matched_gid = c_gid
                            break

                # Person name fuzzy match for Tennis / UFC / MMA
                if not matched_gid and is_target:
                    max_days = 0 if is_baseball else 3
                    for (na, nh), c_list in sports_teams_only.items():
                        for c_gid, c_date, c_away, c_home in c_list:
                            day_diff = abs((datetime.strptime(c_date, '%Y-%m-%d') - datetime.strptime(pdate_str, '%Y-%m-%d')).days) if pdate_str else 0
                            if day_diff <= max_days:
                                if (match_person_names(p1_raw, c_away) and match_person_names(p2_raw, c_home)) or \
                                   (match_person_names(p1_raw, c_home) and match_person_names(p2_raw, c_away)):
                                    matched_gid = c_gid
                                    break
                        if matched_gid:
                            break

            # Pattern B: "Player (Team Name)"
            if not matched_gid:
                m_team = re.search(r'\(([^)]+)\)', pick_text)
                if m_team:
                    t_norm = norm_team(m_team.group(1))
                    for (na, nh), c_list in sports_teams_only.items():
                        if t_norm in (na, nh):
                            for c_gid, c_date, _, _ in c_list:
                                if pdate_str and c_date == pdate_str:
                                    matched_gid = c_gid
                                    break
                        if matched_gid:
                            break

            if matched_gid:
                linked_team_count += 1

        if matched_gid:
            cur.execute("UPDATE temp.picks SET sports_data_id = %s WHERE mid = %s;", (matched_gid, mid))
        else:
            # Check if this pick is a long-term season futures / award market
            pt_low = (pick_text or "").lower()
            futures_keywords = [
                'super bowl', 'world series', 'to win', 'champion', 'mvp', 
                'season wins', 'season win', 'division winner', 'conference winner', 
                'nba championship', 'stanley cup', 'heisman', 'cy young', 
                'rookie of the year', 'futures', 'make playoffs', 'miss playoffs'
            ]
            if any(kw in pt_low for kw in futures_keywords) and not re.search(r'\b(vs\.?|at|@)\b', pt_low):
                cur.execute("UPDATE temp.picks SET sports_data_id = -1 WHERE mid = %s;", (mid,))
                continue

            # If the match date is today or in the future, leave unlinked for future sync and DO NOT run LLM
            today_str = str(datetime.now().date())
            if pdate_str and pdate_str >= today_str:
                continue

            remaining_unlinked.append(pick)

    # 3. Intelligent LLM Matching Fallback with agy CLI and codex CLI (luna-5.6)
    llm_matched_count = 0
    today_str = str(datetime.now().date())
    if use_llm and remaining_unlinked:
        print(f"\nStep 4: Running intelligent LLM matching via agy CLI (gemini-4-hydrogen-low) on {len(remaining_unlinked)} unmatched past/current picks...")
        proc_env = os.environ.copy()
        extra_paths = [os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin", "/usr/local/bin"]
        proc_env["PATH"] = ":".join(extra_paths) + ":" + proc_env.get("PATH", "")

        agy_path = shutil.which("agy", path=proc_env["PATH"]) or os.path.expanduser("~/.local/bin/agy")
        raw_match_model = os.environ.get("AGY_MATCH_MODEL", "gemini-4-hydrogen-low").strip()
        match_effort = os.environ.get("AGY_MATCH_EFFORT", "low").strip().lower()
        llm_model = f"gemini-4-hydrogen-{match_effort}" if raw_match_model.lower() in ("hydrogen", "gemini-4-hydrogen") else (
            f"gemini-4-neon-{match_effort}" if raw_match_model.lower() in ("neon", "gemini-4-neon") else raw_match_model
        )
        llm_backup_model = os.environ.get("AGY_MATCH_BACKUP_MODEL", "gemini-4-carbon-high")
        if "argon" in llm_backup_model.lower():
            llm_backup_model = "gemini-4-carbon-high"

        for pick in remaining_unlinked[:5]:  # limit batch size
            mid, vsingameid, sport, expert, pick_text, created_at, _ = pick
            if not pick_text:
                cur.execute("UPDATE temp.picks SET sports_data_id = -1 WHERE mid = %s;", (mid,))
                continue
            pdate_str = extract_match_date(vsingameid, pick_text, created_at)
            
            candidates = []
            if pdate_str:
                try:
                    d_dt = datetime.strptime(pdate_str, '%Y-%m-%d')
                    d_prev = (d_dt - timedelta(days=1)).strftime('%Y-%m-%d')
                    d_next = (d_dt + timedelta(days=1)).strftime('%Y-%m-%d')
                    candidates = (
                        sports_by_date_list.get(pdate_str, []) +
                        sports_by_date_list.get(d_next, []) +
                        sports_by_date_list.get(d_prev, [])
                    )
                except Exception:
                    candidates = sports_by_date_list.get(pdate_str, [])
            if not candidates:
                cur.execute("UPDATE temp.picks SET sports_data_id = -1 WHERE mid = %s;", (mid,))
                print(f"   [Unmatchable] Pick '{pick_text[:40]}' has no candidate games on date {pdate_str}. Marked sports_data_id = -1.")
                continue

            c_fmt = [f"ID: {c[0]} | Date: {c[1]} | Sport: {c[2]} | Away: {c[3]} | Home: {c[4]}" for c in candidates[:30]]
            prompt = (
                f"Match the VSiN pick to the correct Game ID from candidate games.\n"
                f"Pick: '{pick_text}'\n"
                f"Candidates:\n{json.dumps(c_fmt, indent=2)}\n"
                f"Return ONLY JSON: {{\"matched_game_id\": <int or null>}}"
            )
            txt = None
            llm_source = None
            mgid = None

            # agy CLI method (gemini-4-hydrogen-low primary, with gemini-4-carbon-high 1st backup)
            if os.path.exists(agy_path):
                for candidate_model in (llm_model, llm_backup_model):
                    if not candidate_model:
                        continue
                    try:
                        cmd_args = [agy_path, "--print", prompt, "--model", candidate_model, "--dangerously-skip-permissions"]
                        if not any(candidate_model.lower().endswith(s) for s in ("-low", "-medium", "-high", "-xhigh", "-max")):
                            cmd_args.extend(["--effort", match_effort])
                        res = subprocess.run(
                            cmd_args,
                            stdin=subprocess.DEVNULL,
                            capture_output=True,
                            text=True,
                            timeout=45,
                            env=proc_env,
                        )
                        if res.returncode == 0 and res.stdout.strip():
                            txt = res.stdout.strip()
                            m_id = re.search(r'["\']?matched_game_id["\']?\s*:\s*(\d+)', txt)
                            if m_id:
                                mgid = int(m_id.group(1))
                                llm_source = f"agy ({candidate_model})"
                            break
                    except Exception as exc:
                        print(f"   [agy Exception ({candidate_model})] {exc}")

            if mgid:
                cur.execute("UPDATE temp.picks SET sports_data_id = %s WHERE mid = %s;", (mgid, mid))
                llm_matched_count += 1
                print(f"   [{llm_source} Match] Pick '{pick_text[:40]}' -> Game ID {mgid}")
            else:
                cur.execute("UPDATE temp.picks SET sports_data_id = -1 WHERE mid = %s;", (mid,))
                print(f"   [Unmatchable] Pick '{pick_text[:40]}' could not be matched by LLM. Marked sports_data_id = -1.")

        # Mark any remaining unlinked picks in this batch as -1 (unless future date)
        for unlinked_pick in remaining_unlinked[5:]:
            u_mid = unlinked_pick[0]
            cur.execute("UPDATE temp.picks SET sports_data_id = -1 WHERE mid = %s;", (u_mid,))
    else:
        print("\nStep 4: Skipped LLM matching (no unmatched past/current picks).")

    print("\n" + "=" * 50)
    print("Backfill Summary:")
    print(f"  Picks Linked via Gamecode:   {linked_gamecode_count}")
    print(f"  Picks Linked via Team Match: {linked_team_count}")
    print(f"  Picks Linked via LLM:        {llm_matched_count}")
    print(f"  Total Newly Linked:          {linked_gamecode_count + linked_team_count + llm_matched_count}")
    print(f"  Remaining Unlinked:          {len(remaining_unlinked) - llm_matched_count}")
    print("=" * 50)

    cur.close()
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Link temp.picks to sports.data games.")
    parser.add_argument("--llm", action="store_true", default=True, help="Use agy CLI LLM for unmatched picks (default: True)")
    parser.add_argument("--days", type=int, default=1, help="Days ago to backfill (default 1)")
    args = parser.parse_args()
    match_picks(use_llm=args.llm, days=args.days)
