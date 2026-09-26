#!/usr/bin/env python3
"""
update_dk_circa_splits.py

Flexible refresh script for DraftKings and Circa betting splits data.

Features:
1. Scrapes the main DraftKings splits page (https://data.vsin.com/betting-splits/?source=DK)
   and inserts any new game rows into sports.data (populating dk_id).
2. If new games were inserted, automatically invokes monitor_sbd_all.py to match
   those games and populate sbd_id.
3. Filters for open games starting within --within-minutes (default 300).
4. Saves history split responses in selenium/ as dk-{dk_id}.html.gz and circa-{dk_id}.html.gz.
5. Checks if history split file already exists AND game is_final == True; if so, skips download.
6. Parses latest split data and updates sports.data.
"""

import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
import pickle
import psycopg2
import requests
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent

from dk_splits_db import ensure_dk_line_columns, parse_vsin_section_date, upsert_dk_game, extract_dk_home_lines
from download_splits_history import is_circa_sport, scrape_latest_split


DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

MLB_MAP = {
    'NYM': 'New York Mets', 'ATL': 'Atlanta Braves', 'PHI': 'Philadelphia Phillies',
    'WSH': 'Washington Nationals', 'WAS': 'Washington Nationals', 'MIA': 'Miami Marlins',
    'CHC': 'Chicago Cubs', 'MIL': 'Milwaukee Brewers', 'STL': 'St. Louis Cardinals',
    'CIN': 'Cincinnati Reds', 'PIT': 'Pittsburgh Pirates', 'LAD': 'Los Angeles Dodgers',
    'SD': 'San Diego Padres', 'SDP': 'San Diego Padres', 'SF': 'San Francisco Giants',
    'SFG': 'San Francisco Giants', 'ARI': 'Arizona Diamondbacks', 'AZ': 'Arizona Diamondbacks',
    'COL': 'Colorado Rockies', 'NYY': 'New York Yankees', 'BAL': 'Baltimore Orioles',
    'BOS': 'Boston Red Sox', 'TB': 'Tampa Bay Rays', 'TAM': 'Tampa Bay Rays',
    'TBR': 'Tampa Bay Rays', 'TOR': 'Toronto Blue Jays', 'CLE': 'Cleveland Guardians',
    'MIN': 'Minnesota Twins', 'DET': 'Detroit Tigers', 'CWS': 'Chicago White Sox',
    'CHW': 'Chicago White Sox', 'KC': 'Kansas City Royals', 'KCR': 'Kansas City Royals',
    'HOU': 'Houston Astros', 'TEX': 'Texas Rangers', 'SEA': 'Seattle Mariners',
    'OAK': 'Oakland Athletics', 'ATH': 'Oakland Athletics', 'LAA': 'Los Angeles Angels'
}


def remove_accents(s):
    return ''.join(c for c in unicodedata.normalize('NFKD', s or '') if not unicodedata.combining(c))


def norm_team(t):
    if not t:
        return ''
    if t.upper() in MLB_MAP:
        t = MLB_MAP[t.upper()]
    t = re.sub(r'\[.*?\]', '', t)
    return re.sub(r'[^a-z0-9]', '', remove_accents(t).lower())


def is_batch_scheduled_sport(sport_name):
    if not sport_name:
        return False
    sp = (sport_name or '').upper().strip()
    return (
        sp in ('SOC', 'SOCCER', 'WSOC', 'FIFA', 'MLS', 'EPL', 'UCL', 'UEL', 'WC', 'NAS', 'NASCAR', 'AUTO', 'RACING')
        or sp.startswith('SOC')
        or sp.startswith('NAS')
    )

is_soccer_sport = is_batch_scheduled_sport


def is_batch_update_window(now_dt=None):
    """
    Soccer (SOC) and NASCAR (NAS) splits update only at:
    - 11:00 AM Eastern window (11:00 - 11:59)
    - 4:00 PM Eastern window (16:00 - 16:59)
    - 11:45 PM Eastern window (23:45 - 23:59)
    """
    if now_dt is None:
        try:
            now_dt = dt.datetime.now(ZoneInfo("America/New_York"))
        except Exception:
            now_dt = dt.datetime.now()

    hour = now_dt.hour
    minute = now_dt.minute

    # 11am window: 11:00 - 11:59
    if hour == 11:
        return True
    # 4pm window: 16:00 - 16:59
    if hour == 16:
        return True
    # 11:45pm window: 23:45 - 23:59
    if hour == 23 and minute >= 45:
        return True

    return False

is_soccer_update_window = is_batch_update_window


def resolve_sports_data_id(cur, dk_id=None, away_team=None, home_team=None, game_date=None, sport=None, pick_text=None, use_llm=True):
    # Tier 1: Direct dk_id match
    if dk_id:
        cur.execute("SELECT id FROM sports.data WHERE dk_id = %s LIMIT 1;", (dk_id,))
        r = cur.fetchone()
        if r:
            return r[0]

    g_date = game_date or dt.date.today()
    d_str = str(g_date)

    # Tier 2: Team name match
    na, nh = norm_team(away_team), norm_team(home_team)
    if na and nh:
        cur.execute("""
            SELECT id, away_team, home_team, date::date
            FROM sports.data
            WHERE date >= %s::date - INTERVAL '2 days' AND date <= %s::date + INTERVAL '2 days';
        """, (d_str, d_str))
        for gid, away, home, rdate in cur.fetchall():
            if norm_team(away) == na and norm_team(home) == nh:
                return gid
            if norm_team(away) == nh and norm_team(home) == na:
                return gid

    # Tier 3: LLM Fallback if pick_text available
    if use_llm and pick_text:
        load_dotenv('.env.local')
        load_dotenv('.env')
        api_key = os.environ.get('GEMINI_API_KEY')
        if api_key:
            try:
                from google import genai
                client = genai.Client(api_key=api_key)
                cur.execute("""
                    SELECT id, date::date, sport, away_team, home_team
                    FROM sports.data
                    WHERE date >= %s::date - INTERVAL '2 days' AND date <= %s::date + INTERVAL '2 days';
                """, (d_str, d_str))
                c_fmt = [f"ID: {c[0]} | Date: {c[1]} | Sport: {c[2]} | Away: {c[3]} | Home: {c[4]}" for c in cur.fetchall()[:30]]
                if c_fmt:
                    prompt = (
                        f"Match pick text '{pick_text}' to candidate game ID:\n"
                        f"{json.dumps(c_fmt, indent=2)}\n"
                        f"Return ONLY JSON: {{\"matched_game_id\": <int or null>}}"
                    )
                    resp = client.models.generate_content(model='gemini-2.5-flash', contents=prompt)
                    m = re.search(r'"matched_game_id":\s*(\d+)', resp.text or '')
                    if m:
                        return int(m.group(1))
            except Exception:
                pass

    return None


def parse_splits_picks_html(html, dk_id):
    soup = BeautifulSoup(html, 'html.parser')
    picks = []
    for group in soup.find_all(class_='sp-expert-group'):
        expert_name_el = group.find(class_='sp-expert-name')
        expert_name = expert_name_el.text.strip() if expert_name_el else 'Unknown Expert'
        for card in group.find_all(class_='sp-pick-card'):
            sport_el = card.find(class_='sp-pick-sport')
            sport = sport_el.text.strip() if sport_el else ''
            sel_el = card.find(class_='sp-pick-selection')
            pick_text = sel_el.text.strip() if sel_el else ''
            res_el = card.find(class_='sp-pick-result')
            result_label = res_el.text.strip() if res_el else ''
            is_prop = bool('OVER' in pick_text.upper() or 'UNDER' in pick_text.upper() or '[' in pick_text)
            mid_raw = f"{dk_id}_{expert_name}_{pick_text}"
            mid = int(hashlib.md5(mid_raw.encode('utf-8')).hexdigest()[:7], 16) % 2000000000
            picks.append({
                'mid': mid,
                'vsingameid': dk_id,
                'expert_name': expert_name,
                'pick_text': pick_text,
                'sport': sport,
                'is_prop': is_prop,
                'result_label': result_label
            })
    return picks


def load_vsin_cookies(cookie_file="vsin_cookies.pkl"):
    cookie_path = os.path.join(REPO_DIR, cookie_file)
    if not os.path.exists(cookie_path):
        return {}
    try:
        with open(cookie_path, "rb") as f:
            c_list = pickle.load(f)
            return {c["name"]: c["value"] for c in c_list if isinstance(c, dict) and "name" in c and "value" in c}
    except Exception as exc:
        print(f"Warning loading {cookie_file}: {exc}")
        return {}


_LAST_VSIN_REQUEST_TIME = 0.0
VSIN_REQUEST_DELAY = 3.0  # 3 second paced queue delay


def pace_vsin_request():
    global _LAST_VSIN_REQUEST_TIME
    now = time.time()
    elapsed = now - _LAST_VSIN_REQUEST_TIME
    if elapsed < VSIN_REQUEST_DELAY:
        time.sleep(VSIN_REQUEST_DELAY - elapsed)
    _LAST_VSIN_REQUEST_TIME = time.time()


def is_vsin_paused():
    val = os.getenv("VSIN_PAUSED") or os.getenv("VSIN_SPLITS_PAUSED")
    if val in ("0", "false", "no"):
        return False
    if val in ("1", "true", "yes"):
        return True
    try:
        now_est = dt.datetime.now(ZoneInfo("America/New_York"))
        ban_until = dt.datetime(2026, 9, 27, 4, 28, 0, tzinfo=ZoneInfo("America/New_York"))
        return now_est < ban_until
    except Exception:
        return False


def fetch_vsin_page_requests(url, output_base=None, timeout=15, allow_fallback=True):
    """
    Fetches VSiN split pages using requests with saved cookies directly.
    If cookies expire or content lacks tables, falls back to test_dk_gz_cookie.py to refresh.
    Paces requests with a 3.0-second delay between calls.
    """
    pace_vsin_request()
    cookies = load_vsin_cookies()
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://data.vsin.com/",
    }

    try:
        resp = requests.get(url, cookies=cookies, headers=headers, timeout=timeout)
        is_valid = resp.status_code == 200 and ("sp-table-wrap" in resp.text or "<table" in resp.text.lower())
        if is_valid:
            if output_base:
                gz_path = output_base if output_base.endswith(".gz") else output_base + ".html.gz"
                html_path = output_base if output_base.endswith(".html") else output_base + ".html"
                os.makedirs(os.path.dirname(gz_path), exist_ok=True)
                with gzip.open(gz_path, "wb") as f:
                    f.write(resp.content)
                if not output_base.endswith(".gz"):
                    with open(html_path, "wb") as f:
                        f.write(resp.content)
            return resp.content
    except Exception as exc:
        print(f"[vsin-requests] Requests exception for {url}: {exc}")

    if allow_fallback:
        print(f"[vsin-requests] Cookies missing or expired. Falling back to browser refresh for {url}...")
        try:
            cmd = [str(REPO_DIR / "test_dk_gz_cookie.py"), url, output_base or f"selenium/temp_{int(time.time())}"]
            subprocess.call(cmd)
            gz_path = output_base if output_base.endswith(".gz") else (output_base + ".html.gz" if output_base else None)
            if gz_path and os.path.exists(gz_path):
                with gzip.open(gz_path, "rb") as fp:
                    return fp.read()
        except Exception as exc:
            print(f"[vsin-requests] Fallback browser refresh failed: {exc}")

    return None


def fetch_and_store_vsin_picks(cur, dk_id, away_team=None, home_team=None, game_date=None, sport=None, use_llm=True):
    if not dk_id:
        return 0

    url = f"https://data.vsin.com/betting-splits/splits_picks.php?gamecode={dk_id}"
    content = fetch_vsin_page_requests(url, timeout=15, allow_fallback=False)
    if not content:
        return 0

    html = content.decode("utf-8", errors="ignore")
    picks = parse_splits_picks_html(html, dk_id)
    if not picks:
        return 0

    cur.execute("ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS sports_data_id integer;")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_temp_picks_sports_data_id ON temp.picks(sports_data_id);")

    saved_count = 0
    for p in picks:
        sd_id = resolve_sports_data_id(
            cur,
            dk_id=dk_id,
            away_team=away_team,
            home_team=home_team,
            game_date=game_date,
            sport=p.get('sport') or sport,
            pick_text=p.get('pick_text'),
            use_llm=use_llm
        )
        outcome = True if p['result_label'] == 'WIN' else (False if p['result_label'] == 'LOSS' else None)
        query = """
            INSERT INTO temp.picks (mid, vsingameid, expert_name, pick_text, sport, prop, result, sports_data_id, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (mid) DO UPDATE SET
                vsingameid = EXCLUDED.vsingameid,
                expert_name = EXCLUDED.expert_name,
                pick_text = EXCLUDED.pick_text,
                sport = EXCLUDED.sport,
                prop = EXCLUDED.prop,
                result = COALESCE(EXCLUDED.result, temp.picks.result),
                sports_data_id = COALESCE(EXCLUDED.sports_data_id, temp.picks.sports_data_id);
        """
        cur.execute(
            query,
            (
                p['mid'],
                p['vsingameid'],
                p['expert_name'],
                p['pick_text'],
                p['sport'] or sport,
                p['is_prop'],
                outcome,
                sd_id
            )
        )
        saved_count += 1
    return saved_count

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


def translate_team_name(name, mapping):
    return mapping.get(name, name)


def translate_team_name_to_code(team_name):
    teams = {
        "Atlanta Braves": "ATL", "Arizona Diamondbacks": "ARI", "Chicago Cubs": "CHC",
        "Cincinnati Reds": "CIN", "San Francisco Giants": "SFO", "Houston Astros": "HOU",
        "St Louis Cardinals": "STL", "Colorado Rockies": "COL", "Kansas City Royals": "KAN",
        "Los Angeles Angels": "LAA", "Los Angeles Dodgers": "LAD", "Miami Marlins": "MIA",
        "Detroit Tigers": "DET", "New York Yankees": "NYY", "Athletics": "OAK",
        "Tampa Bay Rays": "TAM", "Pittsburgh Pirates": "PIT", "Minnesota Twins": "MIN",
        "Toronto Blue Jays": "TOR", "Philadelphia Phillies": "PHI", "Washington Nationals": "WAS",
        "Chicago White Sox": "CWS", "Cleveland Guardians": "CLE", "San Diego Padres": "SDG",
        "Texas Rangers": "TEX", "Boston Red Sox": "BOS", "New York Mets": "NYM",
        "Milwaukee Brewers": "MIL", "Baltimore Orioles": "BAL", "Seattle Mariners": "SEA"
    }
    matching = [team_code for team, team_code in teams.items() if team_name.lower() in team.lower()]
    return matching[0] if matching else team_name


def parse_perc(text):
    text = re.sub(r'[▲▼]', '', text).strip()
    match = re.search(r'(\d+)%', text)
    return int(match.group(1)) if match else 0


def parse_line(text):
    cleaned = text.replace('\u2212', '-').replace(',', '').strip().upper()
    if cleaned in {'', '-', 'N/A'}: return None
    if cleaned in {'PK', 'PICK', 'PICKEM', "PICK'EM", 'EVEN'}: return 0.0
    match = re.search(r'[+-]?\d+(?:\.\d+)?', cleaned)
    return float(match.group(0)) if match else None


def parse_dkid(row):
    btn = row.find('button', class_='sp-act-history')
    if btn and btn.has_attr('data-gamecode'):
        return btn['data-gamecode']
    btn2 = row.find('button', class_='sp-act-count')
    if btn2 and btn2.has_attr('data-gamecode'):
        return btn2['data-gamecode']
    return "n/a"


def scrape_and_insert_all_splits(cur, dry_run=False, allow_batch=True):
    today_str = dt.datetime.now().strftime("%Y-%m-%d")
    filename = f"selenium/dk-{today_str}.all"
    gz_filepath = filename + ".html.gz"

    if not dry_run:
        fetch_vsin_page_requests("https://data.vsin.com/betting-splits/?source=DK", filename)
        try:
            os.makedirs("todays_splits", exist_ok=True)
            subprocess.call(["cp", filename + ".html", "todays_splits/dk.all.html"], stderr=subprocess.DEVNULL)
        except Exception:
            pass

    if not os.path.exists(gz_filepath):
        print(f"Main splits file not found: {gz_filepath}")
        return 0

    with gzip.open(gz_filepath, 'rb') as fp:
        soup = BeautifulSoup(fp, "html.parser")

    all_sports_containers = soup.find_all(class_='sp-table-wrap')
    inserted_count = 0

    for container in all_sports_containers:
        table = container.find('table', class_='sp-table')
        if not table: continue
        thead = table.find('thead')
        tbody = table.find('tbody')
        if not thead or not tbody: continue

        headers = [header.text.strip() for header in thead.find_all('th')]
        try:
            sport_id = headers[0].split("-", 1)[0].strip()
            date = parse_vsin_section_date(thead.find("th"))
        except Exception:
            sport_id = "UNKNOWN"
            date = dt.datetime.now().date()

        if (sport_id or '').upper() in ("BOX", "BOXING", "CBASE"):
            continue
        if is_batch_scheduled_sport(sport_id) and not allow_batch:
            continue

        all_rows = tbody.find_all('tr', class_='sp-row')
        for i in range(0, len(all_rows), 2):
            try:
                away_row = all_rows[i]
                home_row = all_rows[i+1]
                away_data = away_row.find_all('td')
                if len(away_data) < 11: continue

                gameid = parse_dkid(away_row)
                if gameid == "n/a": gameid = parse_dkid(home_row)
                if gameid == "n/a": gameid = None

                away_team_link = away_row.find('a', class_='sp-team-link')
                home_team_link = home_row.find('a', class_='sp-team-link')
                if not away_team_link or not home_team_link: continue

                for btn in away_team_link.find_all(['button', 'span']):
                    btn.extract()
                for btn in home_team_link.find_all(['button', 'span']):
                    btn.extract()

                away_team = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", away_team_link.text.strip(), flags=re.IGNORECASE)
                home_team = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", home_team_link.text.strip(), flags=re.IGNORECASE)

                if sport_id in ["NFL", "NBA"]:
                    away_team = away_team.split()[-1]
                    home_team = home_team.split()[-1]
                elif sport_id == "MLB":
                    away_team = translate_team_name_to_code(away_team)
                    home_team = translate_team_name_to_code(home_team)
                elif sport_id == "NHL":
                    away_team = away_team.split()[0]
                    home_team = home_team.split()[0]
                else:
                    away_team = translate_team_name(away_team, TEAM_NAME_MAPPING)
                    home_team = translate_team_name(home_team, TEAM_NAME_MAPPING)

                handle_rl = parse_perc(away_data[3].text)
                tickets_rl = parse_perc(away_data[4].text)
                handle_total = parse_perc(away_data[6].text)
                tickets_total = parse_perc(away_data[7].text)
                handle_ml = parse_perc(away_data[9].text)
                tickets_ml = parse_perc(away_data[10].text)
                home_data = home_row.find_all('td') if home_row else []
                line_spread, line_total, line_moneyline = extract_dk_home_lines(away_data, home_data)

                if not dry_run:
                    result = upsert_dk_game(
                        cur,
                        tickets_spread=tickets_rl,
                        tickets_total=tickets_total,
                        tickets_moneyline=tickets_ml,
                        cash_spread=handle_rl,
                        cash_total=handle_total,
                        cash_moneyline=handle_ml,
                        line_spread=line_spread,
                        line_total=line_total,
                        line_moneyline=line_moneyline,
                        dk_id=gameid,
                        sport=sport_id,
                        game_date=date,
                        away_team=away_team,
                        home_team=home_team,
                    )
                    if result and result[1] == 'insert':
                        inserted_count += 1
                        print(f"Inserted new DK game: {away_team} @ {home_team} (ID: {result[0]})")

                # Check sp-act-count button for VSiN picks
                btn_count = away_row.find('button', class_='sp-act-count') or home_row.find('button', class_='sp-act-count')
                if btn_count and btn_count.has_attr('data-gamecode'):
                    gcode = btn_count['data-gamecode']
                    count_txt = btn_count.text.strip()
                    m_cnt = re.search(r'(\d+)', count_txt)
                    cnt_val = int(m_cnt.group(1)) if m_cnt else 0
                    if cnt_val > 0 and not dry_run:
                        p_saved = fetch_and_store_vsin_picks(
                            cur,
                            gcode,
                            away_team=away_team,
                            home_team=home_team,
                            game_date=date,
                            sport=sport_id
                        )
                        if p_saved > 0:
                            print(f"  [VSiN Picks] Saved {p_saved} expert picks for {away_team} @ {home_team} (dk_id: {gcode})")

            except Exception as e:
                continue

    return inserted_count


def scrape_and_update_all_circa_splits(cur, dry_run=False, allow_batch=True):
    today_str = dt.datetime.now().strftime("%Y-%m-%d")
    filename = f"selenium/circa-{today_str}.all"
    gz_filepath = filename + ".html.gz"

    if not dry_run:
        fetch_vsin_page_requests("https://data.vsin.com/betting-splits/?source=CIRCA", filename)
        try:
            os.makedirs("todays_splits", exist_ok=True)
            subprocess.call(["cp", filename + ".html", "todays_splits/circa.all.html"], stderr=subprocess.DEVNULL)
        except Exception:
            pass

    if not os.path.exists(gz_filepath):
        print(f"Main Circa splits file not found: {gz_filepath}")
        return 0

    with gzip.open(gz_filepath, 'rb') as fp:
        soup = BeautifulSoup(fp, "html.parser")

    all_sports_containers = soup.find_all(class_='sp-table-wrap')
    updated_count = 0

    query = """
        UPDATE sports.data
        SET tickets_circa = %s,
            tickets_circa_t = %s,
            tickets_circa_ml = %s,
            cash_circa = %s,
            cash_circa_t = %s,
            cash_circa_ml = %s,
            modified_at = CURRENT_TIMESTAMP
        WHERE id = (
            SELECT id
            FROM sports.data
            WHERE (
                (%s IS NOT NULL AND %s != 'n/a' AND dk_id = %s)
                OR (
                    date::date = %s::date
                    AND (UPPER(sport) = UPPER(%s) OR LEFT(UPPER(sport), 3) = LEFT(UPPER(%s), 3))
                    AND (
                        (away_team = %s AND home_team = %s)
                        OR (away_team ILIKE %s AND home_team ILIKE %s)
                    )
                )
            )
            ORDER BY
                CASE WHEN %s IS NOT NULL AND %s != 'n/a' AND dk_id = %s THEN 0 ELSE 1 END,
                id ASC
            LIMIT 1
        )
        RETURNING id;
    """

    for container in all_sports_containers:
        table = container.find('table', class_='sp-table')
        if not table:
            continue

        for thead in table.find_all('thead'):
            tbody = thead.find_next_sibling('tbody')
            if not tbody:
                continue

            sport_name_th = thead.find('th', class_='sp-sport-name') or thead.find('th')
            if not sport_name_th:
                continue

            sport_id = "ALL"
            try:
                link = sport_name_th.find('a')
                if link:
                    sport_id = link.text.split('-')[0].strip()
                date_val = parse_vsin_section_date(sport_name_th)
            except Exception:
                date_val = dt.datetime.now().date()

            if (sport_id or '').upper() in ("BOX", "BOXING", "CBASE"):
                continue
            if is_batch_scheduled_sport(sport_id) and not allow_batch:
                continue

            all_rows = tbody.find_all('tr', class_='sp-row')
            for i in range(0, len(all_rows), 2):
                try:
                    away_row = all_rows[i]
                    home_row = all_rows[i + 1]
                    away_data = away_row.find_all('td')
                    if len(away_data) < 11:
                        continue

                    gameid = parse_dkid(away_row)
                    if gameid == "n/a":
                        gameid = parse_dkid(home_row)
                    if gameid == "n/a":
                        gameid = None

                    away_team_link = away_row.find('a', class_='sp-team-link')
                    home_team_link = home_row.find('a', class_='sp-team-link')
                    if not away_team_link or not home_team_link:
                        continue

                    for btn in away_team_link.find_all(['button', 'span']):
                        btn.extract()
                    for btn in home_team_link.find_all(['button', 'span']):
                        btn.extract()

                    away_team = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", away_team_link.text.strip(), flags=re.IGNORECASE)
                    home_team = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", home_team_link.text.strip(), flags=re.IGNORECASE)

                    if sport_id in ["NFL", "NBA"]:
                        away_team = away_team.split()[-1]
                        home_team = home_team.split()[-1]
                    elif sport_id == "MLB":
                        away_team = translate_team_name_to_code(away_team)
                        home_team = translate_team_name_to_code(home_team)
                    elif sport_id == "NHL":
                        away_team = away_team.split()[0]
                        home_team = home_team.split()[0]
                    else:
                        away_team = translate_team_name(away_team, TEAM_NAME_MAPPING)
                        home_team = translate_team_name(home_team, TEAM_NAME_MAPPING)

                    handle_rl = parse_perc(away_data[3].text)
                    tickets_rl = parse_perc(away_data[4].text)
                    handle_total = parse_perc(away_data[6].text)
                    tickets_total = parse_perc(away_data[7].text)
                    handle_ml = parse_perc(away_data[9].text)
                    tickets_ml = parse_perc(away_data[10].text)

                    g_date = date_val.date() if isinstance(date_val, dt.datetime) else date_val

                    if not dry_run:
                        cur.execute(query, (
                            tickets_rl, tickets_total, tickets_ml, handle_rl, handle_total, handle_ml,
                            gameid, gameid, gameid,
                            g_date,
                            sport_id, sport_id,
                            away_team, home_team,
                            f"%{away_team}%", f"%{home_team}%",
                            gameid, gameid, gameid
                        ))
                        if cur.rowcount > 0:
                            updated_count += 1
                            print(f"  [Circa Update] {away_team} @ {home_team} (dk_id: {gameid})")
                    else:
                        print(f"  [DRY-RUN Circa] Would update {away_team} @ {home_team} (dk_id: {gameid})")
                except Exception as e:
                    continue

    return updated_count


def fetch_and_save_split_gz(url, output_gz_path, timeout=15):
    content = fetch_vsin_page_requests(url, output_base=output_gz_path, timeout=timeout, allow_fallback=False)
    if not content or len(content) < 50 or b"<table" not in content.lower():
        return False
    return True


def update_game_splits(cur, dk_id, source, split_data):
    if source == "DK":
        query = """
            UPDATE sports.data
            SET cash_dk = %s,
                cash_dk_ml = %s,
                cash_dk_t = %s,
                tickets_dk = %s,
                tickets_dk_ml = %s,
                tickets_dk_t = %s,
                line_spread_dk = %s,
                line_moneyline_dk = %s,
                line_total_dk = %s,
                modified_at = CURRENT_TIMESTAMP
            WHERE dk_id = %s
        """
        params = (
            split_data["spread_handle"],
            split_data["ml_handle"],
            split_data["total_handle"],
            split_data["spread_bets"],
            split_data["ml_bets"],
            split_data["total_bets"],
            split_data["spread_line"],
            split_data["ml_line"],
            split_data["total_line"],
            dk_id,
        )
    else:  # CIRCA
        query = """
            UPDATE sports.data
            SET cash_circa = %s,
                cash_circa_ml = %s,
                cash_circa_t = %s,
                tickets_circa = %s,
                tickets_circa_ml = %s,
                tickets_circa_t = %s,
                modified_at = CURRENT_TIMESTAMP
            WHERE dk_id = %s
        """
        params = (
            split_data["spread_handle"],
            split_data["ml_handle"],
            split_data["total_handle"],
            split_data["spread_bets"],
            split_data["ml_bets"],
            split_data["total_bets"],
            dk_id,
        )
    cur.execute(query, params)


def main():
    if is_vsin_paused():
        print("⏸️ [VSiN Pause] update_dk_circa_splits.py is PAUSED until 4:28 AM EDT tomorrow (throttled). Exiting cleanly.")
        return

    parser = argparse.ArgumentParser(description="Flexible DraftKings & Circa betting splits refresh and game discoverer.")
    parser.add_argument(
        "--within-minutes",
        type=int,
        default=90,
        help="Only update games starting within N minutes (default: 90). Use -1 for all open games.",
    )
    parser.add_argument("--sport", type=str, default="%", help="Filter by sport pattern (default: %).")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of games to update.")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without modifying DB or downloading.")
    parser.add_argument("--force", action="store_true", help="Force re-download even if file exists and game is final.")
    parser.add_argument("--skip-main-scrape", action="store_true", help="Skip scraping the main DK page for new games.")
    parser.add_argument("--skip-circa", action="store_true", help="Skip scraping the main CIRCA page.")
    parser.add_argument("--skip-tennis", action="store_true", help="Skip active tennis leagues scraping.")
    parser.add_argument(
        "--per-game",
        action="store_true",
        help="Run legacy per-game history scraping loop (default: False to avoid rate limits).",
    )
    parser.add_argument(
        "--include-soc", "--force-soc", "--include-nas", "--force-nas",
        action="store_true",
        dest="include_batch_sports",
        help="Force updating SOC / NAS splits outside of scheduled windows (11am, 4pm, 11:45pm EST)."
    )

    args = parser.parse_args()

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    now_est = dt.datetime.now(ZoneInfo("America/New_York"))
    in_batch_window = is_batch_update_window(now_est)
    explicit_batch = is_batch_scheduled_sport(args.sport)
    allow_batch = args.include_batch_sports or explicit_batch or in_batch_window

    if in_batch_window:
        print(f"⚽/🏎️ Soccer & NASCAR (SOC / NAS) splits update is ACTIVE (Scheduled window: {now_est.strftime('%I:%M %p')} EST).")
    elif allow_batch:
        print(f"⚽/🏎️ Soccer & NASCAR (SOC / NAS) splits update is ACTIVE (Forced / Explicitly requested).")
    else:
        print(f"⚽/🏎️ Soccer & NASCAR (SOC / NAS) splits update is SKIPPED (Scheduled for 11:00 AM, 4:00 PM, and 11:45 PM EST; current time: {now_est.strftime('%I:%M %p')} EST).")

    # Step 1: Discover and insert any new games from main DK splits page
    if not args.skip_main_scrape:
        print("Scraping main DraftKings splits page (https://data.vsin.com/betting-splits/?source=DK)...")
        ensure_dk_line_columns(cur)
        inserted_count = scrape_and_insert_all_splits(cur, dry_run=args.dry_run, allow_batch=allow_batch)
        print(f"Main DK splits scrape complete. New games inserted: {inserted_count}")

        # Step 2: If new games were inserted, invoke SBD to match and populate sbd_id
        if inserted_count > 0 and not args.dry_run:
            print("New games inserted! Invoking monitor_sbd_all to match and populate sbd_id...")
            try:
                subprocess.call([sys.executable, "monitor_sbd_all.py", "--within-minutes", str(args.within_minutes)])
            except Exception as exc:
                print(f"Warning: Failed to run monitor_sbd_all on new game insertion: {exc}", file=sys.stderr)

    # Step 3: Scrape main CIRCA splits page
    if not args.skip_circa:
        print("\nScraping main Circa splits page (https://data.vsin.com/betting-splits/?source=CIRCA)...")
        circa_updated = scrape_and_update_all_circa_splits(cur, dry_run=args.dry_run, allow_batch=allow_batch)
        print(f"Main CIRCA splits scrape complete. Games updated: {circa_updated}")

    # Step 4: Scrape active tennis leagues
    if not args.skip_tennis:
        print("\nScraping active tennis leagues via monitor_dk_init_tennis (paced with 3s delay)...")
        try:
            from monitor_dk_init_tennis import scrape_tennis_splits
            tennis_updated = scrape_tennis_splits(cur, dry_run=args.dry_run)
            print(f"Tennis splits update complete. Games processed: {tennis_updated}")
        except Exception as tennis_exc:
            print(f"Warning: Failed to run tennis splits scraper: {tennis_exc}")

    # Step 5: Optional per-game history refresh (bypassed by default to prevent VSiN rate limiting)
    if args.per_game:
        print("\nRunning targeted per-game history splits refresh (--per-game flag specified)...")
        batch_exclude_clause = ""
        if not allow_batch and not explicit_batch:
            batch_exclude_clause = "AND LEFT(UPPER(sport), 3) NOT IN ('SOC', 'NAS') AND UPPER(sport) NOT IN ('SOCCER', 'MLS', 'WSOC', 'EPL', 'UCL', 'UEL', 'WC', 'NASCAR', 'AUTO', 'RACING')"

        if args.within_minutes >= 0:
            query = f"""
                SELECT id, sport, date, dk_id, away_team, home_team, is_final
                FROM sports.data
                WHERE dk_id IS NOT NULL AND dk_id <> ''
                  AND (is_final IS NOT TRUE)
                  AND date <= CURRENT_TIMESTAMP + (%s * INTERVAL '1 minute')
                  AND date >= CURRENT_TIMESTAMP - INTERVAL '1 day'
                  AND sport LIKE %s
                  AND UPPER(sport) NOT IN ('BOX', 'BOXING', 'CBASE')
                  {batch_exclude_clause}
                ORDER BY date ASC, id ASC
            """
            cur.execute(query, (args.within_minutes, args.sport))
        else:
            query = f"""
                SELECT id, sport, date, dk_id, away_team, home_team, is_final
                FROM sports.data
                WHERE dk_id IS NOT NULL AND dk_id <> ''
                  AND (is_final IS NOT TRUE)
                  AND sport LIKE %s
                  AND UPPER(sport) NOT IN ('BOX', 'BOXING', 'CBASE')
                  {batch_exclude_clause}
                ORDER BY date ASC, id ASC
            """
            cur.execute(query, (args.sport,))

        rows = cur.fetchall()
        print(f"Found {len(rows)} candidate open games matching criteria for targeted refresh.")

        processed = 0
        updated_count = 0

        for game_id, sport, game_date, dk_id, away_team, home_team, is_final in rows:
            if (sport or '').upper() in ('BOX', 'BOXING', 'CBASE'):
                continue
            if is_batch_scheduled_sport(sport) and not allow_batch:
                continue
            if args.limit and processed >= args.limit:
                print(f"Limit of {args.limit} reached. Stopping.")
                break

            print(f"\n--- Processing Game {game_id} ({sport}): {away_team} @ {home_team} (dk_id: {dk_id}) ---")

            downloads = []
            # DK
            dk_url = f"https://data.vsin.com/betting-splits/splits_history.php?gamecode={dk_id}&source=DK"
            dk_path = os.path.join("selenium", f"dk-{dk_id}.html.gz")
            downloads.append(("DK", dk_url, dk_path))

            # CIRCA
            if is_circa_sport(sport):
                circa_url = f"https://data.vsin.com/betting-splits/splits_history.php?gamecode={dk_id}&source=CIRCA"
                circa_path = os.path.join("selenium", f"circa-{dk_id}.html.gz")
                downloads.append(("CIRCA", circa_url, circa_path))

            for source, url, output_path in downloads:
                file_exists = os.path.exists(output_path)
                skip_download = file_exists and is_final and not args.force

                if skip_download:
                    print(f"File {output_path} exists and game is final. Skipping download.")
                else:
                    if args.dry_run:
                        print(f"[DRY-RUN] Would fetch {source} split: {url} -> {output_path}")
                    else:
                        try:
                            print(f"Fetching {source} split from {url}")
                            success = fetch_and_save_split_gz(url, output_path)
                            if not success:
                                print(f"Warning: Fetch {source} for {dk_id} returned no valid table content.")
                                continue
                        except Exception as exc:
                            print(f"Error fetching {source} split for {dk_id}: {exc}")
                            continue

                if not args.dry_run and os.path.exists(output_path):
                    split_data = scrape_latest_split(output_path)
                    if split_data:
                        update_game_splits(cur, dk_id, source, split_data)
                        print(f"Updated DB ({source}) for {away_team} @ {home_team}: <Handle>  : ML={split_data['ml_handle']}%, Spread={split_data['spread_handle']}%, Total={split_data['total_handle']}%")
                        print(f"Updated DB ({source}) for {away_team} @ {home_team}: <Tickets> : ML={split_data['ml_bets']}%, Spread={split_data['spread_bets']}%, Total={split_data['total_bets']}%")
                        updated_count += 1
                    else:
                        print(f"Warning: Could not parse splits from {output_path}")

            if not args.dry_run and dk_id:
                p_saved = fetch_and_store_vsin_picks(
                    cur,
                    dk_id,
                    away_team=away_team,
                    home_team=home_team,
                    game_date=game_date,
                    sport=sport
                )
                if p_saved > 0:
                    print(f"  [VSiN Picks] Updated {p_saved} expert picks for {away_team} @ {home_team} (dk_id: {dk_id})")

            processed += 1
        print(f"\nPer-game refresh finished. Processed: {processed}, DB Updates: {updated_count}")
    else:
        print("\n✅ Per-game splits history download bypassed (major sports updated via DK & CIRCA main pages; tennis updated via active leagues).")

    cur.close()
    conn.close()
    print("\nFlexible DK/Circa refresh finished.")


if __name__ == "__main__":
    main()

