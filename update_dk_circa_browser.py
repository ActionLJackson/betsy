#!/usr/bin/env python3
"""
update_dk_circa_browser.py

Polls betting splits from an existing Chrome debugging session on port 9222
without issuing HTTP requests or reloading pages.

Cycles through all open tabs in the attached browser (e.g. DK All, Circa All,
DK UFC, Circa MMA), saves timestamped DOM snapshots into selenium/, parses
splits with BeautifulSoup, and enriches PostgreSQL sports.data.
"""

import argparse
import datetime as dt
import gzip
import os
import random
import re
import sys
import unicodedata
import urllib.parse
from pathlib import Path
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
import psycopg2

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from dk_splits_db import ensure_dk_line_columns, parse_vsin_section_date, upsert_dk_game, extract_dk_home_lines

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"


def is_vsin_paused():
    val = os.getenv("VSIN_PAUSED") or os.getenv("VSIN_SPLITS_PAUSED")
    if val in ("1", "true", "yes"):
        return True
    return False


def is_dk_circa_active_hours(now_dt=None):
    """
    Returns True if within active hours for DK/Circa browser splits: 7:00 AM to 2:00 AM EST.
    Returns False during the overnight break: 2:00 AM to 7:00 AM EST.
    """
    now_est = now_dt or dt.datetime.now(ZoneInfo("America/New_York"))
    # Overnight break between 2:00 AM and 7:00 AM EST
    if dt.time(2, 0) <= now_est.time() < dt.time(7, 0):
        return False
    return True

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


def remove_accents(s):
    return ''.join(c for c in unicodedata.normalize('NFKD', s or '') if not unicodedata.combining(c))


def translate_team_name(name, mapping):
    return mapping.get(name, name)


from mlb_team_map import normalize_mlb_team
from nhl_team_map import normalize_nhl_team


def translate_team_name_to_code(team_name):
    if not team_name:
        return ""
    norm = normalize_mlb_team(team_name)
    if norm and len(norm) == 3 and norm.isupper():
        return norm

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
    text = re.sub(r'[▲▼]', '', text or '').strip()
    match = re.search(r'(\d+)%', text)
    return int(match.group(1)) if match else 0


def parse_dkid(row):
    btn = row.find('button', class_='sp-act-history')
    if btn and btn.has_attr('data-gamecode'):
        return btn['data-gamecode']
    btn2 = row.find('button', class_='sp-act-count')
    if btn2 and btn2.has_attr('data-gamecode'):
        return btn2['data-gamecode']
    return None


def extract_team_name(row):
    """
    Extracts team or fighter name cleanly from row, supporting both
    a.sp-team-link (regular team sports) and td.sp-cell-team (UFC/individual sports).
    """
    cell = row.find('a', class_='sp-team-link') or row.find('td', class_='sp-cell-team')
    if not cell:
        return ""
    cell_copy = BeautifulSoup(str(cell), 'html.parser')
    for el in cell_copy.find_all(['button', 'span', 'img', 'svg']):
        el.extract()
    raw = cell_copy.text.strip()
    # Remove any trailing " 4 VSiN Pro Picks" text
    cleaned = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", raw, flags=re.IGNORECASE).strip()
    return cleaned


def standardize_team_name(team_name, sport_id):
    if not team_name:
        return ""
    if sport_id in ["NFL", "NBA"]:
        return team_name.split()[-1]
    elif sport_id == "MLB":
        return normalize_mlb_team(team_name)
    elif sport_id == "NHL":
        return normalize_nhl_team(team_name)
    elif sport_id in ["UFC", "MMA"]:
        # Circa uses all uppercase names like BRIAN ORTEGA -> title case for DB matching
        if team_name.isupper():
            return team_name.title()
        return team_name
    else:
        return translate_team_name(team_name, TEAM_NAME_MAPPING)


def parse_tab_splits(soup, source, cur, dry_run=False, quiet=False):
    """
    Parses all betting split tables in the DOM soup for DK or CIRCA and updates sports.data.
    """
    all_sports_containers = soup.find_all(class_='sp-table-wrap')
    inserted_dk = 0
    updated_dk = 0
    updated_circa = 0
    found_dates = []
    games_by_date = {}

    circa_query = """
        UPDATE sports.data
        SET tickets_circa = %(tickets_circa)s,
            tickets_circa_t = %(tickets_circa_t)s,
            tickets_circa_ml = %(tickets_circa_ml)s,
            cash_circa = %(cash_circa)s,
            cash_circa_t = %(cash_circa_t)s,
            cash_circa_ml = %(cash_circa_ml)s,
            modified_at = CURRENT_TIMESTAMP
        WHERE id = (
            SELECT id
            FROM sports.data
            WHERE (
                (%(dk_id)s IS NOT NULL AND %(dk_id)s != 'n/a' AND dk_id = %(dk_id)s AND (date::date = %(g_date)s::date OR abs(date::date - %(g_date)s::date) <= 1))
                OR (
                    (date::date = %(g_date)s::date OR (UPPER(%(sport_id)s) IN ('MMA', 'UFC') AND date::date BETWEEN %(g_date)s::date - 1 AND %(g_date)s::date + 1))
                    AND (
                        UPPER(sport) = UPPER(%(sport_id)s)
                        OR LEFT(UPPER(sport), 3) = LEFT(UPPER(%(sport_id)s), 3)
                        OR (UPPER(%(sport_id)s) IN ('MMA', 'UFC') AND UPPER(sport) IN ('MMA', 'UFC'))
                    )
                    AND (
                        (away_team = %(away_team)s AND home_team = %(home_team)s)
                        OR (away_team ILIKE %(away_like)s AND home_team ILIKE %(home_like)s)
                        OR (away_team = %(home_team)s AND home_team = %(away_team)s)
                        OR (away_team ILIKE %(home_like)s AND home_team ILIKE %(away_like)s)
                        OR (REPLACE(LOWER(away_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', '') AND REPLACE(LOWER(home_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', ''))
                        OR (REPLACE(LOWER(away_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', '') AND REPLACE(LOWER(home_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', ''))
                    )
                )
            )
            ORDER BY
                CASE WHEN %(dk_id)s IS NOT NULL AND %(dk_id)s != 'n/a' AND dk_id = %(dk_id)s THEN 0 ELSE 1 END,
                CASE WHEN (away_team = %(away_team)s AND home_team = %(home_team)s) THEN 0 ELSE 1 END,
                id ASC
            LIMIT 1
        )
        RETURNING id;
    """

    circa_tennis_query = """
        UPDATE sports.tennis
        SET tickets_circa = %(tickets_circa)s,
            tickets_circa_t = %(tickets_circa_t)s,
            tickets_circa_ml = %(tickets_circa_ml)s,
            cash_circa = %(cash_circa)s,
            cash_circa_t = %(cash_circa_t)s,
            cash_circa_ml = %(cash_circa_ml)s,
            modified_at = CURRENT_TIMESTAMP
        WHERE id = (
            SELECT id
            FROM sports.tennis
            WHERE (
                (%(dk_id)s IS NOT NULL AND %(dk_id)s != 'n/a' AND dk_id = %(dk_id)s AND (date::date = %(g_date)s::date OR abs(date::date - %(g_date)s::date) <= 1))
                OR (
                    (date::date = %(g_date)s::date OR abs(date::date - %(g_date)s::date) <= 1)
                    AND (
                        (away_team = %(away_team)s AND home_team = %(home_team)s)
                        OR (away_team ILIKE %(away_like)s AND home_team ILIKE %(home_like)s)
                        OR (away_team = %(home_team)s AND home_team = %(away_team)s)
                        OR (away_team ILIKE %(home_like)s AND home_team ILIKE %(away_like)s)
                        OR (REPLACE(LOWER(away_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', '') AND REPLACE(LOWER(home_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', ''))
                        OR (REPLACE(LOWER(away_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', '') AND REPLACE(LOWER(home_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', ''))
                    )
                )
            )
            ORDER BY
                CASE WHEN %(dk_id)s IS NOT NULL AND %(dk_id)s != 'n/a' AND dk_id = %(dk_id)s THEN 0 ELSE 1 END,
                CASE WHEN (away_team = %(away_team)s AND home_team = %(home_team)s) THEN 0 ELSE 1 END,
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

            sport_th = thead.find('th', class_='sp-sport-name') or thead.find('th')
            if not sport_th:
                continue

            sport_id = "ALL"
            try:
                link = sport_th.find('a')
                if link:
                    sport_id = link.text.split('-')[0].strip()
                else:
                    sport_id = sport_th.text.split('-')[0].strip()
                date_val = parse_vsin_section_date(sport_th)
            except Exception:
                date_val = dt.datetime.now().date()

            # Normalize MMA to UFC, Euro Basketball to EUR, and soccer league codes to SOC to match Betsy DB sport convention
            if (sport_id or '').upper() == 'MMA':
                sport_id = 'UFC'
            elif (sport_id or '').upper() == 'TENNIS':
                sport_id = 'TEN'
            elif (sport_id or '').upper() in ('EURO', 'EUROLEAGUE'):
                sport_id = 'EUR'
            elif (sport_id or '').upper() in ('EPL', 'UCL', 'UEL', 'MLS', 'LALIGA', 'LIGA', 'SERIEA', 'SERA', 'BUND', 'LIGUE1', 'SOCCER'):
                sport_id = 'SOC'

            if (sport_id or '').upper() in ("BOX", "BOXING", "CBASE"):
                continue

            g_date = date_val.date() if isinstance(date_val, dt.datetime) else date_val
            date_iso = g_date.isoformat() if hasattr(g_date, "isoformat") else str(g_date)
            found_dates.append(g_date)

            all_rows = tbody.find_all('tr', class_='sp-row')
            for i in range(0, len(all_rows), 2):
                if i + 1 >= len(all_rows):
                    break
                try:
                    away_row = all_rows[i]
                    home_row = all_rows[i + 1]
                    away_data = away_row.find_all('td')
                    home_data = home_row.find_all('td')
                    if len(away_data) < 11:
                        continue

                    gameid = parse_dkid(away_row) or parse_dkid(home_row)

                    away_team_raw = extract_team_name(away_row)
                    home_team_raw = extract_team_name(home_row)
                    if not away_team_raw or not home_team_raw:
                        continue

                    games_by_date[date_iso] = games_by_date.get(date_iso, 0) + 1

                    away_team = standardize_team_name(away_team_raw, sport_id)
                    home_team = standardize_team_name(home_team_raw, sport_id)

                    handle_rl = parse_perc(away_data[3].text)
                    tickets_rl = parse_perc(away_data[4].text)
                    handle_total = parse_perc(away_data[6].text)
                    tickets_total = parse_perc(away_data[7].text)
                    handle_ml = parse_perc(away_data[9].text)
                    tickets_ml = parse_perc(away_data[10].text)

                    if source == "DK":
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
                                game_date=g_date,
                                away_team=away_team,
                                home_team=home_team,
                            )
                            if result:
                                if result[1] in ('insert', 'inserted'):
                                    inserted_dk += 1
                                    if not quiet:
                                        print(f"  [DK Insert] {sport_id}: {away_team} @ {home_team} (ID: {result[0]}, dk_id: {gameid})")
                                elif result[1] == 'archived_tennis_updated':
                                    updated_dk += 1
                                    if not quiet:
                                        print(f"  [DK Tennis Archive Update] {sport_id}: {away_team} @ {home_team} (ID: {result[0]}, dk_id: {gameid})")
                                else:
                                    updated_dk += 1
                                    if not quiet:
                                        print(f"  [DK Update] {sport_id}: {away_team} @ {home_team} (ID: {result[0]}, dk_id: {gameid})")
                        else:
                            if not quiet:
                                print(f"  [DRY-RUN DK] Would upsert {sport_id}: {away_team} @ {home_team} (dk_id: {gameid})")
                    else:  # CIRCA
                        circa_params = {
                            "tickets_circa": tickets_rl,
                            "tickets_circa_t": tickets_total,
                            "tickets_circa_ml": tickets_ml,
                            "cash_circa": handle_rl,
                            "cash_circa_t": handle_total,
                            "cash_circa_ml": handle_ml,
                            "dk_id": gameid,
                            "g_date": g_date,
                            "sport_id": sport_id,
                            "away_team": away_team,
                            "home_team": home_team,
                            "away_like": f"%{away_team}%",
                            "home_like": f"%{home_team}%",
                        }
                        if not dry_run:
                            cur.execute(circa_query, circa_params)
                            if cur.rowcount > 0:
                                updated_circa += 1
                                if not quiet:
                                    print(f"  [Circa Update] {sport_id}: {away_team} @ {home_team} (dk_id: {gameid})")
                            elif (sport_id or '').upper() in ('TEN', 'TENNIS'):
                                cur.execute(circa_tennis_query, circa_params)
                                if cur.rowcount > 0:
                                    updated_circa += 1
                                    if not quiet:
                                        print(f"  [Circa Tennis Archive Update] {sport_id}: {away_team} @ {home_team} (dk_id: {gameid})")
                        else:
                            if not quiet:
                                print(f"  [DRY-RUN Circa] Would update {sport_id}: {away_team} @ {home_team} (dk_id: {gameid})")

                except Exception as exc:
                    continue

    return {
        "inserted_dk": inserted_dk,
        "updated_dk": updated_dk,
        "updated_circa": updated_circa,
        "dates": [d.isoformat() if hasattr(d, "isoformat") else str(d) for d in found_dates],
        "games_by_date": games_by_date,
    }


def poll_browser_splits(host="127.0.0.1", port=9222, output_dir="selenium", reload_tabs=True, sleep_min=8.0, sleep_max=12.0, dry_run=False, quiet=False, force=False):
    """
    Connects to Chrome on host:port, iterates through all tabs, archives DOM snapshots,
    and enriches the database.
    """
    if not force and not is_dk_circa_active_hours():
        now_est = dt.datetime.now(ZoneInfo("America/New_York"))
        print(f"⏰ [browser-splits] Overnight break window (2:00 AM - 7:00 AM EST). Current time {now_est.strftime('%I:%M %p %Z')} is on break. update_dk_circa_browser.py is taking a break. Exiting cleanly.")
        return 0

    import time
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    debugger_address = f"{host}:{port}"
    chrome_options = Options()
    chrome_options.add_experimental_option("debuggerAddress", debugger_address)

    print(f"🌐 [browser-splits] Connecting to Chrome debugger at {debugger_address}...")
    try:
        driver = webdriver.Chrome(options=chrome_options)
    except Exception as exc:
        print(f"⚠️ [browser-splits] Unable to connect to Chrome on {debugger_address}: {exc}")
        print("  Ensure Chrome is running with --remote-debugging-port=9222. Skipping cleanly.")
        return 0

    try:
        handles = driver.window_handles
    except Exception as exc:
        print(f"⚠️ [browser-splits] Error querying window handles: {exc}")
        try:
            driver.quit()
        except Exception:
            pass
        return 0

    print(f"✅ [browser-splits] Attached to Chrome. Found {len(handles)} window handles/tabs (reload={reload_tabs}).")

    conn = None
    cur = None
    if not dry_run:
        try:
            conn = psycopg2.connect(DB_DSN)
            conn.autocommit = True
            cur = conn.cursor()
            ensure_dk_line_columns(cur)
        except Exception as exc:
            print(f"❌ [browser-splits] Database connection error: {exc}", file=sys.stderr)
            try:
                driver.quit()
            except Exception:
                pass
            return 1

    os.makedirs(output_dir, exist_ok=True)
    todays_splits_dir = REPO_DIR / "todays_splits"
    todays_splits_dir.mkdir(parents=True, exist_ok=True)

    now_ny = dt.datetime.now(ZoneInfo("America/New_York"))
    timestamp_str = now_ny.strftime("%Y-%m-%d_%H%M%S")
    today_str = now_ny.strftime("%Y-%m-%d")

    total_inserted_dk = 0
    total_updated_dk = 0
    total_updated_circa = 0
    tabs_processed = 0
    all_dates_seen = set()

    for idx, handle in enumerate(handles):
        try:
            driver.switch_to.window(handle)
            url = driver.current_url or ""
        except Exception as exc:
            print(f"  [Tab {idx+1}] Warning switching to window: {exc}")
            continue

        if not url.startswith("http") or "betting-splits" not in url:
            continue

        if reload_tabs:
            if tabs_processed > 0 and sleep_max > 0:
                jitter = round(random.uniform(sleep_min, sleep_max), 2)
                print(f"  ⏳ Pausing {jitter}s before refreshing Tab {idx+1}...")
                time.sleep(jitter)

            print(f"  🔄 [Tab {idx+1}] Reloading page: {url}...")
            try:
                driver.refresh()
                try:
                    WebDriverWait(driver, 15).until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, "div.sp-table-wrap, table.sp-table"))
                    )
                except Exception as wait_exc:
                    print(f"     ⚠️ Timeout waiting for betting splits table: {wait_exc}")
                time.sleep(1.5)
            except Exception as ref_exc:
                print(f"     ⚠️ Error refreshing tab: {ref_exc}")

        try:
            html = driver.page_source or ""
        except Exception as exc:
            print(f"  [Tab {idx+1}] Warning reading DOM for {url}: {exc}")
            continue

        if "sp-table-wrap" not in html and "<table" not in html.lower():
            print(f"  [Tab {idx+1}] Skipping {url}: No betting splits tables found in DOM.")
            continue

        parsed_url = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed_url.query)

        # Determine source by checking URL:
        # If the URL contains source=CIRCA (case-insensitive), it is CIRCA.
        # If source=DK or source is left out, it is DK.
        url_lower = url.lower()
        source_param = qs.get("source", [""])[0].upper()
        if "CIRCA" in source_param or "source=circa" in url_lower:
            source = "CIRCA"
        else:
            source = "DK"

        raw_sport = qs.get("sport", [""])[0].upper()
        raw_league = qs.get("league", [""])[0].strip()
        if raw_sport:
            if raw_sport in ("UFC", "MMA"):
                sport_tag = "ufc"
            elif raw_league:
                sport_tag = f"{raw_sport.lower()}.{raw_league}"
            else:
                sport_tag = raw_sport.lower()
        else:
            sport_tag = "all"

        # Generate snapshot filenames adhering to user specification:
        # e.g. dk-2026-09-19_163000.all.html.gz or dk-2026-09-19_163000-ufc.html.gz
        src_prefix = source.lower()
        if sport_tag == "all":
            archive_filename = f"{src_prefix}-{timestamp_str}.all.html.gz"
            daily_filename = f"{src_prefix}-{today_str}.all.html.gz"
            todays_html_filename = f"{src_prefix}.all.html"
        else:
            archive_filename = f"{src_prefix}-{timestamp_str}-{sport_tag}.html.gz"
            daily_filename = f"{src_prefix}-{today_str}-{sport_tag}.html.gz"
            todays_html_filename = f"{src_prefix}.{sport_tag}.html"

        archive_path = os.path.join(output_dir, archive_filename)
        daily_path = os.path.join(output_dir, daily_filename)

        if not dry_run:
            html_bytes = html.encode("utf-8")
            with gzip.open(archive_path, "wb") as f_gz:
                f_gz.write(html_bytes)
            with gzip.open(daily_path, "wb") as f_gz:
                f_gz.write(html_bytes)
            try:
                with open(todays_splits_dir / todays_html_filename, "w", encoding="utf-8") as f_html:
                    f_html.write(html)
            except Exception:
                pass

        tabs_processed += 1
        print(f"\n📂 [Tab {idx+1}] Processed {source} ({sport_tag.upper()}): {url}")
        print(f"   💾 Archived snapshot: {archive_path}")

        soup = BeautifulSoup(html, "html.parser")
        stats = parse_tab_splits(soup, source, cur, dry_run=dry_run, quiet=quiet)
        total_inserted_dk += stats["inserted_dk"]
        total_updated_dk += stats["updated_dk"]
        total_updated_circa += stats["updated_circa"]
        for d in stats.get("dates", []):
            all_dates_seen.add(d)

    # Disconnect driver cleanly without closing Chrome or any tabs
    try:
        driver.quit()
    except Exception:
        pass

    if cur:
        cur.close()
    if conn:
        conn.close()

    today_detected = today_str in all_dates_seen or any(d >= today_str for d in all_dates_seen)
    max_slate_date = max(all_dates_seen) if all_dates_seen else today_str

    try:
        import json
        status_file = todays_splits_dir / "vsin_slate_status.json"
        first_detected_at = None
        if status_file.exists():
            try:
                prev_status = json.loads(status_file.read_text(encoding="utf-8"))
                if prev_status.get("today") == today_str and prev_status.get("first_detected_at"):
                    first_detected_at = prev_status.get("first_detected_at")
            except Exception:
                pass

        if today_detected and not first_detected_at:
            first_detected_at = now_ny.isoformat()

        slate_status = {
            "today": today_str,
            "today_slate_detected": today_detected,
            "first_detected_at": first_detected_at,
            "last_polled_at": now_ny.isoformat(),
            "tabs_processed": tabs_processed,
            "reloaded": reload_tabs,
            "max_slate_date": str(max_slate_date),
            "all_dates_seen": sorted(list(all_dates_seen)),
        }
        status_file.write_text(json.dumps(slate_status, indent=2), encoding="utf-8")

        if reload_tabs:
            last_refreshed_file = todays_splits_dir / "vsin_last_refreshed.json"
            last_refreshed_file.write_text(json.dumps({"last_refreshed_at": now_ny.isoformat()}), encoding="utf-8")
    except Exception as exc:
        print(f"  ⚠️ Warning saving slate status: {exc}")

    slate_desc = "TODAY'S SLATE POSTED" if today_detected else "YESTERDAY/STALE SLATE"
    print(f"\n🏁 [browser-splits] Finished polling {tabs_processed} tabs (reload={reload_tabs}).")
    print(f"   DK New Games Inserted: {total_inserted_dk} | DK Games Updated: {total_updated_dk} | CIRCA Games Updated: {total_updated_circa}")
    print(f"   Slate Status: [{slate_desc}] Max Date Seen: {max_slate_date} | Dates: {sorted(list(all_dates_seen))}")
    return 0


def str_to_bool(val):
    if isinstance(val, bool):
        return val
    if str(val).lower() in ("yes", "true", "t", "y", "1"):
        return True
    elif str(val).lower() in ("no", "false", "f", "n", "0"):
        return False
    else:
        raise argparse.ArgumentTypeError(f"Boolean value expected, got {val!r}")


def main():
    parser = argparse.ArgumentParser(description="Poll betting splits directly from open Chrome debugging session.")
    parser.add_argument("--port", type=int, default=9222, help="Chrome remote debugging port (default: 9222).")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Chrome remote debugging host (default: 127.0.0.1).")
    parser.add_argument("--output-dir", type=str, default="selenium", help="Directory for snapshot storage (default: selenium).")
    parser.add_argument(
        "--reload",
        nargs="?",
        const=True,
        default=True,
        type=str_to_bool,
        help="Refresh open tabs before reading DOM (default: True). Pass --reload false or --no-reload to disable."
    )
    parser.add_argument(
        "--no-reload",
        dest="reload",
        action="store_false",
        help="Do not refresh tabs before reading DOM."
    )
    parser.add_argument("--sleep-min", type=float, default=8.0, help="Minimum random sleep between tab refreshes in seconds (default: 8.0).")
    parser.add_argument("--sleep-max", type=float, default=12.0, help="Maximum random sleep between tab refreshes in seconds (default: 12.0).")
    parser.add_argument("--dry-run", action="store_true", help="Inspect and parse DOM without modifying DB or writing files.")
    parser.add_argument("--quiet", action="store_true", help="Suppress individual matchup printouts.")
    parser.add_argument("--force", action="store_true", help="Bypass the 2:00 AM - 7:00 AM EST overnight break.")
    args = parser.parse_args()

    if is_vsin_paused():
        print("⏸️ [VSiN Pause] update_dk_circa_browser.py is PAUSED (VSIN_PAUSED=1). Exiting cleanly.")
        sys.exit(0)

    if not args.force and not is_dk_circa_active_hours():
        now_est = dt.datetime.now(ZoneInfo("America/New_York"))
        print(f"⏰ [browser-splits] Overnight break window (2:00 AM - 7:00 AM EST). Current time {now_est.strftime('%I:%M %p %Z')} is on break. update_dk_circa_browser.py is taking a break. Exiting cleanly.")
        sys.exit(0)

    sys.exit(poll_browser_splits(
        host=args.host,
        port=args.port,
        output_dir=args.output_dir,
        reload_tabs=args.reload,
        sleep_min=args.sleep_min,
        sleep_max=args.sleep_max,
        dry_run=args.dry_run,
        quiet=args.quiet,
        force=args.force
    ))


if __name__ == "__main__":
    main()

