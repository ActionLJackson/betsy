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

from dk_splits_db import ensure_dk_line_columns, parse_vsin_section_date, upsert_dk_game, extract_dk_home_lines, parse_line
from kickoff_cutoff import freeze_split_col_sql, kicked_off_sql
from vsin_captcha_guard import (
    VsinCaptchaDetectedError,
    check_driver_for_vsin_captcha,
    enforce_vsin_rate_limit,
    inspect_open_vsin_tabs_passively,
    is_vsin_captcha_html,
    is_vsin_captcha_tripped,
    read_vsin_paused_flag,
    trip_vsin_captcha_guard,
)

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"


def vsin_pause_reason(caller: str = "update_dk_circa_browser.py") -> str | None:
    if read_vsin_paused_flag(extra_env_keys=("VSIN_SPLITS_PAUSED", "SKIP_DK_CIRCA_SCRAPING")):
        return "VSIN_PAUSED=1"
    if is_vsin_captcha_tripped(probe_chrome=True, caller=caller):
        return "VSiN CAPTCHA Tripwire active (/tmp/betsy_vsin_captcha_tripwire.json)"
    return None


def is_vsin_paused():
    return vsin_pause_reason() is not None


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
    games_by_sport = {}
    seen_gameids = set()

    circa_query = """
        WITH candidate AS (
            SELECT id,
                   CASE WHEN (
                       %(force_inverted)s IS TRUE
                       OR (away_team = %(home_team)s AND home_team = %(away_team)s)
                       OR (
                           away_team ILIKE %(home_like)s AND home_team ILIKE %(away_like)s
                           AND NOT (away_team ILIKE %(away_like)s AND home_team ILIKE %(home_like)s)
                       )
                       OR (
                           REPLACE(LOWER(away_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', '')
                           AND REPLACE(LOWER(home_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', '')
                       )
                   ) THEN TRUE ELSE FALSE END AS is_inverted
            FROM sports.data
            WHERE (
                (%(target_id)s IS NOT NULL AND id = %(target_id)s)
                OR (%(circa_id)s IS NOT NULL AND %(circa_id)s != 'n/a' AND (circa_id = %(circa_id)s OR dk_id = %(circa_id)s) AND (date::date = %(g_date)s::date OR abs(date::date - %(g_date)s::date) <= 1))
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
                CASE WHEN %(target_id)s IS NOT NULL AND id = %(target_id)s THEN 0 ELSE 1 END,
                CASE WHEN %(circa_id)s IS NOT NULL AND %(circa_id)s != 'n/a' AND (circa_id = %(circa_id)s OR dk_id = %(circa_id)s) THEN 0 ELSE 1 END,
                CASE WHEN (away_team = %(away_team)s AND home_team = %(home_team)s) THEN 0 ELSE 1 END,
                id ASC
            LIMIT 1
        )
        UPDATE sports.data AS target
        SET tickets_circa = COALESCE(CASE WHEN candidate.is_inverted AND %(tickets_circa)s IS NOT NULL THEN 100 - %(tickets_circa)s ELSE %(tickets_circa)s END, target.tickets_circa),
            tickets_circa_t = COALESCE(%(tickets_circa_t)s, target.tickets_circa_t),
            tickets_circa_ml = COALESCE(CASE WHEN candidate.is_inverted AND %(tickets_circa_ml)s IS NOT NULL THEN 100 - %(tickets_circa_ml)s ELSE %(tickets_circa_ml)s END, target.tickets_circa_ml),
            cash_circa = COALESCE(CASE WHEN candidate.is_inverted AND %(cash_circa)s IS NOT NULL THEN 100 - %(cash_circa)s ELSE %(cash_circa)s END, target.cash_circa),
            cash_circa_t = COALESCE(%(cash_circa_t)s, target.cash_circa_t),
            cash_circa_ml = COALESCE(CASE WHEN candidate.is_inverted AND %(cash_circa_ml)s IS NOT NULL THEN 100 - %(cash_circa_ml)s ELSE %(cash_circa_ml)s END, target.cash_circa_ml),
            circa_id = COALESCE(NULLIF(%(circa_id)s, 'n/a'), target.circa_id),
            is_neutral_site = CASE
                WHEN candidate.is_inverted AND UPPER(COALESCE(target.sport, '')) NOT IN ('TEN', 'TENNIS', 'UFC', 'MMA', 'BOX', 'BOXING')
                THEN TRUE
                ELSE COALESCE(target.is_neutral_site, FALSE)
            END,
            modified_at = CURRENT_TIMESTAMP
        FROM candidate
        WHERE target.id = candidate.id
        RETURNING target.id;
    """

    circa_tennis_query = """
        WITH candidate AS (
            SELECT id,
                   CASE WHEN (
                       (away_team = %(home_team)s AND home_team = %(away_team)s)
                       OR (
                           away_team ILIKE %(home_like)s AND home_team ILIKE %(away_like)s
                           AND NOT (away_team ILIKE %(away_like)s AND home_team ILIKE %(home_like)s)
                       )
                       OR (
                           REPLACE(LOWER(away_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', '')
                           AND REPLACE(LOWER(home_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', '')
                       )
                   ) THEN TRUE ELSE FALSE END AS is_inverted
            FROM sports.tennis
            WHERE (
                (%(circa_id)s IS NOT NULL AND %(circa_id)s != 'n/a' AND (circa_id = %(circa_id)s OR dk_id = %(circa_id)s) AND (date::date = %(g_date)s::date OR abs(date::date - %(g_date)s::date) <= 1))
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
                CASE WHEN %(circa_id)s IS NOT NULL AND %(circa_id)s != 'n/a' AND (circa_id = %(circa_id)s OR dk_id = %(circa_id)s) THEN 0 ELSE 1 END,
                CASE WHEN (away_team = %(away_team)s AND home_team = %(home_team)s) THEN 0 ELSE 1 END,
                id ASC
            LIMIT 1
        )
        UPDATE sports.tennis AS target
        SET tickets_circa = CASE WHEN candidate.is_inverted AND %(tickets_circa)s IS NOT NULL THEN 100 - %(tickets_circa)s ELSE %(tickets_circa)s END,
            tickets_circa_t = %(tickets_circa_t)s,
            tickets_circa_ml = CASE WHEN candidate.is_inverted AND %(tickets_circa_ml)s IS NOT NULL THEN 100 - %(tickets_circa_ml)s ELSE %(tickets_circa_ml)s END,
            cash_circa = CASE WHEN candidate.is_inverted AND %(cash_circa)s IS NOT NULL THEN 100 - %(cash_circa)s ELSE %(cash_circa)s END,
            cash_circa_t = %(cash_circa_t)s,
            cash_circa_ml = CASE WHEN candidate.is_inverted AND %(cash_circa_ml)s IS NOT NULL THEN 100 - %(cash_circa_ml)s ELSE %(cash_circa_ml)s END,
            circa_id = COALESCE(NULLIF(%(circa_id)s, 'n/a'), target.circa_id),
            modified_at = CURRENT_TIMESTAMP
        FROM candidate
        WHERE target.id = candidate.id
        RETURNING target.id;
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
                    if gameid and str(gameid).strip() and str(gameid).strip() != "n/a":
                        seen_gameids.add(str(gameid).strip())

                    away_team_raw = extract_team_name(away_row)
                    home_team_raw = extract_team_name(home_row)
                    if not away_team_raw or not home_team_raw:
                        continue

                    games_by_date[date_iso] = games_by_date.get(date_iso, 0) + 1
                    sport_key = (sport_id or "").upper().strip()
                    games_by_sport[sport_key] = games_by_sport.get(sport_key, 0) + 1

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
                        c_target_id = None
                        c_force_inv = False
                        if not dry_run and (sport_id or "").upper() not in ("TEN", "TENNIS") and g_date and away_team and home_team:
                            try:
                                from matchup_dedup_ai import find_existing_matchup_interchangeable
                                gd_c = g_date.date() if hasattr(g_date, "date") else dt.date.fromisoformat(str(g_date)[:10])
                                ex_c, inv_c = find_existing_matchup_interchangeable(
                                    cur,
                                    sport=sport_id,
                                    game_date=gd_c,
                                    away_team=away_team,
                                    home_team=home_team,
                                    allow_ai=False,
                                )
                                if ex_c:
                                    c_target_id = ex_c["id"]
                                    c_force_inv = bool(inv_c)
                            except Exception:
                                pass

                        circa_params = {
                            "target_id": c_target_id,
                            "force_inverted": c_force_inv,
                            "tickets_circa": tickets_rl,
                            "tickets_circa_t": tickets_total,
                            "tickets_circa_ml": tickets_ml,
                            "cash_circa": handle_rl,
                            "cash_circa_t": handle_total,
                            "cash_circa_ml": handle_ml,
                            "circa_id": gameid,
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
                                    print(f"  [Circa Update] {sport_id}: {away_team} @ {home_team} (circa_id: {gameid})")
                            elif (sport_id or '').upper() in ('TEN', 'TENNIS'):
                                cur.execute(circa_tennis_query, circa_params)
                                if cur.rowcount > 0:
                                    updated_circa += 1
                                    if not quiet:
                                        print(f"  [Circa Tennis Archive Update] {sport_id}: {away_team} @ {home_team} (circa_id: {gameid})")
                        else:
                            if not quiet:
                                print(f"  [DRY-RUN Circa] Would update {sport_id}: {away_team} @ {home_team} (circa_id: {gameid})")

                except Exception as exc:
                    continue

    return {
        "inserted_dk": inserted_dk,
        "updated_dk": updated_dk,
        "updated_circa": updated_circa,
        "dates": [d.isoformat() if hasattr(d, "isoformat") else str(d) for d in found_dates],
        "games_by_date": games_by_date,
        "games_by_sport": games_by_sport,
        "gameids": seen_gameids,
    }


MAIN_OVERVIEW_SPORTS = {"NFL", "CFB", "NBA", "CBB", "NHL", "MLB", "WNBA"}


def splits_history_has_score(soup: BeautifulSoup) -> bool:
    """
    Returns True if the VSiN splits_history.php HTML indicates that the game
    now has a live or final score (so this is the final pre-game/closing update).
    """
    if not soup:
        return False

    if soup.find(class_="sp-game-final"):
        return True

    card_wrap = soup.find("div", class_="sp-game-card-wrap")
    if card_wrap:
        if card_wrap.find(class_="box_highlight_for1"):
            return True

        table = card_wrap.find("table")
        if table:
            thead = table.find("thead")
            score_col_idx = 1
            if thead:
                ths = thead.find_all("th")
                if ths:
                    status_text = ths[0].get_text(" ", strip=True)
                    if status_text and not re.search(r"\b\d{1,2}:\d{2}\s*(?:AM|PM)\b", status_text, re.IGNORECASE):
                        if re.search(
                            r"\b(?:final|half|halftime|1q|2q|3q|4q|ot|1st|2nd|3rd|in\s*progress|live|end|top|bot|mid)\b|\d{1,2}:\d{2}\s*-",
                            status_text,
                            re.IGNORECASE,
                        ):
                            return True
                for idx, th in enumerate(ths):
                    if th.get_text(strip=True).lower() == "score":
                        score_col_idx = idx
                        break

            tbody = table.find("tbody")
            if tbody:
                for tr in tbody.find_all("tr"):
                    tds = tr.find_all("td")
                    if len(tds) > score_col_idx:
                        score_txt = tds[score_col_idx].get_text(strip=True)
                        if re.fullmatch(r"\d+", score_txt) and int(score_txt) > 0:
                            return True

    return False


def parse_splits_history_html(html: str):
    """
    Parses VSiN's splits_history.php HTML fragment, returning the latest line & splits
    (from 'Last N Changes' or falling back to 'Opening Split') plus whether the page
    reports a score now.
    """
    if not html or "sp-hist-table" not in html:
        return None

    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", class_="sp-hist-table")
    if not table:
        return None

    theads = table.find_all("thead")
    tbodies = table.find_all("tbody")
    if not tbodies:
        return None

    # Prefer the "Last N Changes" tbody first, then fall back to "Opening Split"
    candidate_tbodies = []
    for idx, thead in enumerate(theads):
        header_text = thead.get_text(" ", strip=True).lower()
        if ("changes" in header_text or "last" in header_text) and idx < len(tbodies):
            candidate_tbodies.append(tbodies[idx])
    for tb in reversed(tbodies):
        if tb not in candidate_tbodies:
            candidate_tbodies.append(tb)

    r1 = None
    r2 = None
    for tbody in candidate_tbodies:
        rows = tbody.find_all("tr")
        for i, row in enumerate(rows):
            if row.find("td", class_="sp-hist-meta") and i + 1 < len(rows):
                r1 = row
                r2 = rows[i + 1]
                break
        if r1 and r2:
            break

    if not r1 or not r2:
        return None

    r1_tds = r1.find_all("td")
    r2_tds = r2.find_all("td")
    if len(r1_tds) < 11 or len(r2_tds) < 9:
        return None

    meta_cell = r1.find("td", class_="sp-hist-meta")
    date_span = meta_cell.find("span", class_="sp-hist-date") if meta_cell else None
    time_span = meta_cell.find("span", class_="sp-hist-time-pill") if meta_cell else None
    record_time = f"{date_span.get_text(strip=True) if date_span else ''} {time_span.get_text(strip=True) if time_span else ''}".strip()

    away_team_cell = r1.find("td", class_="sp-cell-team")
    home_team_cell = r2.find("td", class_="sp-cell-team")
    away_team = away_team_cell.get_text(strip=True) if away_team_cell else ""
    home_team = home_team_cell.get_text(strip=True) if home_team_cell else ""

    r2_has_meta = bool(r2_tds and "sp-hist-meta" in (r2_tds[0].get("class") or []))
    r2_offset = 0 if r2_has_meta else -1

    spread_line = parse_line(r2_tds[2 + r2_offset].get_text()) if len(r2_tds) > 2 + r2_offset else None
    if spread_line is None and len(r1_tds) > 2:
        r1_sp = parse_line(r1_tds[2].get_text())
        if r1_sp is not None:
            spread_line = -r1_sp

    spread_handle = parse_perc(r1_tds[3].get_text())
    spread_bets = parse_perc(r1_tds[4].get_text())

    total_line = parse_line(r2_tds[5 + r2_offset].get_text()) if len(r2_tds) > 5 + r2_offset else None
    if total_line is None and len(r1_tds) > 5:
        total_line = parse_line(r1_tds[5].get_text())
    total_handle = parse_perc(r1_tds[6].get_text())
    total_bets = parse_perc(r1_tds[7].get_text())

    ml_line = parse_line(r2_tds[8 + r2_offset].get_text()) if len(r2_tds) > 8 + r2_offset else None
    if ml_line is None and len(r1_tds) > 8:
        r1_ml = parse_line(r1_tds[8].get_text())
        if r1_ml is not None:
            if abs(r1_ml) <= 105:
                ml_line = -r1_ml
            elif r1_ml > 0:
                ml_line = -(r1_ml + 20)
            else:
                ml_line = abs(r1_ml) - 20 if abs(r1_ml) > 120 else -r1_ml

    ml_handle = parse_perc(r1_tds[9].get_text())
    ml_bets = parse_perc(r1_tds[10].get_text())

    return {
        "record_time": record_time,
        "away_team": away_team,
        "home_team": home_team,
        "spread_line": spread_line,
        "spread_handle": spread_handle,
        "spread_bets": spread_bets,
        "total_line": total_line,
        "total_handle": total_handle,
        "total_bets": total_bets,
        "ml_line": ml_line,
        "ml_handle": ml_handle,
        "ml_bets": ml_bets,
        "has_score": splits_history_has_score(soup),
    }


def fetch_splits_history_via_chrome(driver, gamecode: str, source: str) -> str:
    """
    Fetches https://data.vsin.com/betting-splits/splits_history.php?gamecode=...&source=...
    using same-origin XHR inside the open VSiN Chrome tab (matching VSiN's own modal button JS).
    Enforces a system-wide >= 15.0s rate limit before each XHR.
    """
    enforce_vsin_rate_limit(
        min_interval=round(random.uniform(15.0, 18.0), 2),
        caller=f"splits_history.php {source} {gamecode}",
    )
    rel_url = f"/betting-splits/splits_history.php?gamecode={urllib.parse.quote(str(gamecode))}&source={urllib.parse.quote(str(source))}"
    try:
        driver.set_script_timeout(20)
        res = driver.execute_async_script(
            """
            const url = arguments[0];
            const done = arguments[arguments.length - 1];
            fetch(url, { credentials: 'same-origin', cache: 'no-store' })
              .then(async r => ({ status: r.status, ok: r.ok, text: await r.text() }))
              .then(obj => done(obj))
              .catch(() => done({ status: 0, ok: false, text: '' }));
            """,
            rel_url,
        )
        status_code = int((res or {}).get("status") or 0) if isinstance(res, dict) else 0
        html = ((res or {}).get("text") or "") if isinstance(res, dict) else (res or "")
        is_cap, reason = is_vsin_captcha_html(html, url=f"https://data.vsin.com{rel_url}")
        if is_cap or status_code in (403, 429, 503):
            trip_vsin_captcha_guard(
                caller="update_dk_circa_browser.py (splits_history XHR)",
                url=f"https://data.vsin.com{rel_url}",
                reason=reason or f"HTTP {status_code} on splits_history.php",
            )
            raise VsinCaptchaDetectedError(reason or f"HTTP {status_code}")
        if html and "sp-hist-table" in html:
            return html
    except VsinCaptchaDetectedError:
        raise
    except Exception as exc:
        print(f"    ⚠️ Warning fetching splits_history via XHR ({source} {gamecode}): {exc}")
    return ""


def poll_upcoming_game_line_histories(driver, cur, output_dir: str, now_ny: dt.datetime, dry_run: bool = False, quiet: bool = False, max_grabs_per_game: int = 1, covered_codes: set | None = None):
    """
    Polls single-game line history (splits_history.php) by dk_id / circa_id right before
    game time ([-15m, +25m] pre-kickoff window) for any game whose view tab had <= 5 games
    today (and is therefore not already covered by an open browser tab).
    Saves selenium/dk-{dk_id}.html.gz (and/or selenium/circa-{circa_id}.html.gz) immediately
    so each game is updated once right before kickoff instead of being monitored every few hours.
    """
    if cur is None:
        return {"dk_updated": 0, "circa_updated": 0, "files_saved": 0}

    import json
    import time

    now_naive = now_ny.replace(tzinfo=None)
    today_str = now_ny.strftime("%Y-%m-%d")
    window_start = now_naive - dt.timedelta(minutes=15)
    window_end = now_naive + dt.timedelta(minutes=25)

    state_file = os.path.join(output_dir, ".other_games_poll_state.json")
    poll_state = {}
    if os.path.isfile(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as sf:
                loaded = json.load(sf)
                if isinstance(loaded, dict):
                    # Keep only entries from the last 2 days so the file stays compact
                    poll_state = {
                        k: v for k, v in loaded.items()
                        if isinstance(v, dict) and str(v.get("date", "")) >= (now_ny - dt.timedelta(days=2)).strftime("%Y-%m-%d")
                    }
        except Exception:
            poll_state = {}

    cur.execute(
        """
        SELECT id, sport, date, dk_id, circa_id, away_team, home_team,
               is_final, status, home_score, away_score
        FROM sports.data
        WHERE date >= %s
          AND date <= %s
          AND date::time != '00:00:00'
          AND (
              (dk_id IS NOT NULL AND dk_id != '' AND dk_id != 'n/a')
              OR (circa_id IS NOT NULL AND circa_id != '' AND circa_id != 'n/a')
          )
          AND UPPER(COALESCE(sport, '')) NOT IN ('BOX', 'BOXING', 'CBASE', 'NAS', 'NASCAR', 'F1', 'GOLF')
        ORDER BY date ASC, id ASC
        """,
        (window_start, window_end),
    )
    rows = cur.fetchall()

    # Any game in the right-before-gametime window [-15m, +25m] that is not covered by an open tab is a candidate
    candidates = list(rows)

    if not candidates:
        return {"dk_updated": 0, "circa_updated": 0, "files_saved": 0}

    print(f"\n🎯 [line-history] Checking {len(candidates)} starting-soon game(s) in [-15m, +25m] pre-game window by dk_id/circa_id (max {max_grabs_per_game} grab/game, 15s wait)...")
    dk_updated = 0
    circa_updated = 0
    files_saved = 0
    req_count = 0
    state_dirty = False

    for gid, sport, g_date, dk_id, circa_id, away_team, home_team, is_final, status, h_score, a_score in candidates:
        minutes_since_start = (now_naive - g_date).total_seconds() / 60.0
        minutes_until_start = -minutes_since_start
        db_has_score = bool(
            is_final
            or (status or "").lower() in ("inprogress", "halftime", "finished", "closed")
            or (h_score is not None and float(h_score) > 0)
            or (a_score is not None and float(a_score) > 0)
        )

        sources_to_poll = []
        if dk_id and str(dk_id).strip() and str(dk_id).strip() != "n/a":
            dk_code = str(dk_id).strip()
            dk_gz = os.path.join(output_dir, f"dk-{dk_code}.html.gz")
            if covered_codes and ("DK", dk_code) in covered_codes:
                if not quiet:
                    print(f"  ⏭️ [DK Open-Tab Skip] {sport}: {away_team} @ {home_team} ({dk_code}) — already updated from open tab.")
            elif os.path.exists(dk_gz) and os.path.getsize(dk_gz) > 0:
                if not quiet:
                    print(f"  ⏭️ [DK Skip] {sport}: {away_team} @ {home_team} ({dk_code}) — final {os.path.basename(dk_gz)} already exists.")
            else:
                sources_to_poll.append(("DK", dk_code, dk_gz))

        c_code = None
        if circa_id and str(circa_id).strip() and str(circa_id).strip() != "n/a":
            c_code = str(circa_id).strip()
        elif dk_id and str(dk_id).strip().startswith("202"):
            c_code = str(dk_id).strip()
        if c_code:
            circa_gz = os.path.join(output_dir, f"circa-{c_code}.html.gz")
            alt_circa_gz = os.path.join(output_dir, f"circa-{dk_id}.html.gz") if dk_id else None
            if covered_codes and ("CIRCA", c_code) in covered_codes:
                if not quiet:
                    print(f"  ⏭️ [Circa Open-Tab Skip] {sport}: {away_team} @ {home_team} ({c_code}) — already updated from open tab.")
            elif (os.path.exists(circa_gz) and os.path.getsize(circa_gz) > 0) or (
                alt_circa_gz and os.path.exists(alt_circa_gz) and os.path.getsize(alt_circa_gz) > 0
            ):
                if not quiet:
                    print(f"  ⏭️ [Circa Skip] {sport}: {away_team} @ {home_team} ({c_code}) — final {os.path.basename(circa_gz)} already exists.")
            else:
                sources_to_poll.append(("CIRCA", c_code, circa_gz))

        for source, code, gz_path in sources_to_poll:
            state_key = f"{source}:{code}"
            prev_entry = poll_state.get(state_key) or {}
            prev_count = int(prev_entry.get("count", 0))

            # If already grabbed once (prev_count >= 1), wait until the final 15m before kickoff for Grab #2
            if prev_count >= 1 and minutes_until_start > 15.0 and not db_has_score:
                if not quiet:
                    print(
                        f"  ⏳ [{source} Hold Grab #2] {sport}: {away_team} @ {home_team} ({code}) — "
                        f"already grabbed {prev_count}x; waiting for final 15m pre-kickoff window ({minutes_until_start:.0f}m to start)."
                    )
                continue

            req_count += 1

            try:
                html = fetch_splits_history_via_chrome(driver, code, source)
            except VsinCaptchaDetectedError:
                print("  🛑 [line-history] Aborting remaining splits_history requests due to VSiN CAPTCHA.")
                if state_dirty and not dry_run:
                    try:
                        with open(state_file, "w", encoding="utf-8") as sf:
                            json.dump(poll_state, sf, indent=2)
                    except Exception:
                        pass
                return {"dk_updated": dk_updated, "circa_updated": circa_updated, "files_saved": files_saved}
            if not html:
                continue

            parsed = parse_splits_history_html(html)
            if not parsed:
                continue

            new_count = prev_count + 1
            poll_state[state_key] = {
                "count": new_count,
                "date": today_str,
                "last_polled_at": now_ny.isoformat(),
            }
            state_dirty = True

            if not dry_run:
                if source == "DK":
                    cur.execute(
                        """
                        UPDATE sports.data
                        SET cash_dk = COALESCE(%s, cash_dk),
                            cash_dk_ml = COALESCE(%s, cash_dk_ml),
                            cash_dk_t = COALESCE(%s, cash_dk_t),
                            tickets_dk = COALESCE(%s, tickets_dk),
                            tickets_dk_ml = COALESCE(%s, tickets_dk_ml),
                            tickets_dk_t = COALESCE(%s, tickets_dk_t),
                            line_spread_dk = COALESCE(%s, line_spread_dk),
                            line_moneyline_dk = COALESCE(%s, line_moneyline_dk),
                            line_total_dk = COALESCE(%s, line_total_dk),
                            close_spread_pk = COALESCE(close_spread_pk, %s),
                            close_ml_pk = COALESCE(close_ml_pk, %s),
                            close_total_pk = COALESCE(close_total_pk, %s),
                            modified_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        (
                            parsed["spread_handle"],
                            parsed["ml_handle"],
                            parsed["total_handle"],
                            parsed["spread_bets"],
                            parsed["ml_bets"],
                            parsed["total_bets"],
                            parsed["spread_line"],
                            parsed["ml_line"],
                            parsed["total_line"],
                            parsed["spread_line"],
                            parsed["ml_line"],
                            parsed["total_line"],
                            gid,
                        ),
                    )
                    dk_updated += 1
                else:
                    cur.execute(
                        """
                        UPDATE sports.data
                        SET cash_circa = COALESCE(%s, cash_circa),
                            cash_circa_ml = COALESCE(%s, cash_circa_ml),
                            cash_circa_t = COALESCE(%s, cash_circa_t),
                            tickets_circa = COALESCE(%s, tickets_circa),
                            tickets_circa_ml = COALESCE(%s, tickets_circa_ml),
                            tickets_circa_t = COALESCE(%s, tickets_circa_t),
                            modified_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        (
                            parsed["spread_handle"],
                            parsed["ml_handle"],
                            parsed["total_handle"],
                            parsed["spread_bets"],
                            parsed["ml_bets"],
                            parsed["total_bets"],
                            gid,
                        ),
                    )
                    circa_updated += 1

            # Finalize if score detected, within 15m of kickoff, or reached max_grabs_per_game (2)
            is_final_update = (
                parsed["has_score"]
                or db_has_score
                or (minutes_until_start <= 15.0)
                or (new_count >= max_grabs_per_game)
            )
            if is_final_update:
                if parsed["has_score"] or db_has_score:
                    reason = "score detected"
                elif new_count >= max_grabs_per_game:
                    reason = f"grab {new_count}/{max_grabs_per_game} reached ({minutes_since_start:+.0f}m)"
                else:
                    reason = f"final pre-kickoff window ({minutes_since_start:+.0f}m, grab {new_count}/{max_grabs_per_game})"
                if not dry_run:
                    with gzip.open(gz_path, "wb") as f_gz:
                        f_gz.write(html.encode("utf-8"))
                    files_saved += 1
                print(
                    f"  💾 [{source} Final Line History ({reason})] {sport}: {away_team} @ {home_team} "
                    f"({code}) -> saved {os.path.basename(gz_path)} (polling complete)"
                )
            else:
                print(
                    f"  🔄 [{source} Line History Grab {new_count}/{max_grabs_per_game} ({minutes_since_start:+.0f}m)] {sport}: {away_team} @ {home_team} "
                    f"({code}, as of {parsed['record_time']})"
                )

    if state_dirty and not dry_run:
        try:
            with open(state_file, "w", encoding="utf-8") as sf:
                json.dump(poll_state, sf, indent=2)
        except Exception:
            pass

    return {"dk_updated": dk_updated, "circa_updated": circa_updated, "files_saved": files_saved}


def poll_splits_via_cookie_or_test5_fallback(output_dir="selenium", dry_run=False, quiet=False):
    """
    Fallback when both Playwright MCP ports (8932 and 8931) are unavailable:
    Attempts to fetch main DK and CIRCA betting splits pages via test_dk_gz_cookie.py
    (saved cookies) or test5.py (Selenium Chrome debugger on port 9222), then parses
    and enriches sports.data.
    """
    print("🔄 [browser-splits] Ports 8932 & 8931 unavailable — falling back to test_dk_gz_cookie.py / test5.py...", flush=True)
    from test_dk_gz_cookie import try_requests_fast_path
    from test5 import run_test5

    os.makedirs(output_dir, exist_ok=True)
    todays_splits_dir = REPO_DIR / "todays_splits"
    todays_splits_dir.mkdir(parents=True, exist_ok=True)

    now_ny = dt.datetime.now(ZoneInfo("America/New_York"))
    timestamp_str = now_ny.strftime("%Y-%m-%d_%H%M%S")
    today_str = now_ny.strftime("%Y-%m-%d")

    conn = None
    cur = None
    if not dry_run:
        try:
            conn = psycopg2.connect(DB_DSN)
            conn.autocommit = True
            cur = conn.cursor()
            ensure_dk_line_columns(cur)
        except Exception as exc:
            print(f"❌ [browser-splits-fallback] Database connection error: {exc}", file=sys.stderr)
            return 1

    total_inserted_dk = 0
    total_updated_dk = 0
    total_updated_circa = 0
    tabs_processed = 0
    all_dates_seen = set()
    covered_by_open_tabs = set()

    for source in ("DK", "CIRCA"):
        src_prefix = source.lower()
        url = f"https://data.vsin.com/betting-splits/?source={source}"
        archive_path = os.path.join(output_dir, f"{src_prefix}-{timestamp_str}.all.html.gz")
        daily_path = os.path.join(output_dir, f"{src_prefix}-{today_str}.all.html.gz")
        todays_html_path = todays_splits_dir / f"{src_prefix}.all.html"

        fetched = False
        try:
            if try_requests_fast_path(url, daily_path):
                fetched = True
        except Exception as e:
            print(f"  ⚠️ [browser-splits-fallback] test_dk_gz_cookie fast path failed for {source}: {e}", flush=True)

        if not fetched:
            try:
                if run_test5(url, daily_path, port="9222", sleep_time=5.0):
                    fetched = True
            except Exception as e:
                print(f"  ⚠️ [browser-splits-fallback] test5.py (port 9222) failed for {source}: {e}", flush=True)

        if not fetched or not os.path.exists(daily_path):
            print(f"  ⚠️ [browser-splits-fallback] Could not fetch {source} via test_dk_gz_cookie or test5.py.", flush=True)
            continue

        try:
            with gzip.open(daily_path, "rt", encoding="utf-8", errors="ignore") as f_gz:
                html = f_gz.read()
        except Exception:
            continue

        if "sp-table-wrap" not in html and "<table" not in html.lower():
            print(f"  ⚠️ [browser-splits-fallback] Fetched {source} HTML has no betting splits tables.", flush=True)
            continue

        if not dry_run:
            try:
                with gzip.open(archive_path, "wb") as f_gz:
                    f_gz.write(html.encode("utf-8"))
                todays_html_path.write_text(html, encoding="utf-8")
            except Exception:
                pass

        tabs_processed += 1
        soup = BeautifulSoup(html, "html.parser")
        stats = parse_tab_splits(soup, source, cur, dry_run=dry_run, quiet=quiet)
        total_inserted_dk += stats["inserted_dk"]
        total_updated_dk += stats["updated_dk"]
        total_updated_circa += stats["updated_circa"]
        for d in stats.get("dates", []):
            all_dates_seen.add(d)

    if not dry_run and cur is not None:
        try:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sports.source_feed_status (
                    source_key TEXT PRIMARY KEY,
                    last_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    note TEXT
                );
                """
            )
            for fk, cnt in (("dk", total_inserted_dk + total_updated_dk), ("circa", total_updated_circa)):
                if cnt > 0:
                    cur.execute(
                        """
                        INSERT INTO sports.source_feed_status (source_key, last_updated_at)
                        VALUES (%s, NOW())
                        ON CONFLICT (source_key) DO UPDATE SET last_updated_at = NOW();
                        """,
                        (fk,),
                    )
        except Exception as hb_exc:
            print(f"[dk_circa_browser] Warning updating source_feed_status: {hb_exc}")

    if cur:
        cur.close()
    if conn:
        conn.close()

    print(f"🏁 [browser-splits-fallback] Processed {tabs_processed} source(s) via fallback.")
    print(f"   DK New Games Inserted: {total_inserted_dk} | DK Games Updated: {total_updated_dk} | CIRCA Games Updated: {total_updated_circa}")
    return 0


def poll_browser_splits(host="127.0.0.1", port=8932, mcp_url=None, output_dir="selenium", reload_tabs=True, sleep_min=15.0, sleep_max=18.0, dry_run=False, quiet=False, force=False, rotate_vpn=False):
    """
    Connects to the Playwright MCP server (default http://127.0.0.1:8932/mcp, falling back to 8931,
    and then to test_dk_gz_cookie.py / test5.py), ensures both permanent main tabs (DK & CIRCA)
    are open and seeded in order, archives DOM snapshots, and enriches the database.
    """
    if not force and not is_dk_circa_active_hours():
        now_est = dt.datetime.now(ZoneInfo("America/New_York"))
        print(f"⏰ [browser-splits] Overnight break window (2:00 AM - 7:00 AM EST). Current time {now_est.strftime('%I:%M %p %Z')} is on break. update_dk_circa_browser.py is taking a break. Exiting cleanly.")
        return 0

    import fcntl
    try:
        with open("/tmp/betsy_bootstrap_tabs_running.lock", "a+") as b_lock:
            fcntl.flock(b_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(b_lock.fileno(), fcntl.LOCK_UN)
    except BlockingIOError:
        print("⏭️ [browser-splits] bootstrap_dk_circa_tabs.py is actively bootstrapping view=all tabs; skipping overlapping 15m poll.")
        return 0

    import time
    from playwright_mcp_driver import connect_playwright_mcp, resolve_mcp_url
    from vsin_chrome_manager import (
        inject_vsin_cookies_into_driver,
        load_saved_vsin_cookies,
        rotate_proton_vpn_server,
    )

    eff_mcp_url = resolve_mcp_url(host=host, port=port, mcp_url=mcp_url)
    print(f"🌐 [browser-splits] Connecting to Playwright MCP server at {eff_mcp_url} (with 8931 fallback)...")
    try:
        driver = connect_playwright_mcp(host=host, port=port, mcp_url=mcp_url)
    except Exception as exc:
        print(f"⚠️ [browser-splits] Unable to connect to Playwright MCP server on 8932 or 8931: {exc}")
        return poll_splits_via_cookie_or_test5_fallback(output_dir=output_dir, dry_run=dry_run, quiet=quiet)

    if reload_tabs and rotate_vpn and not dry_run:
        try:
            rotate_proton_vpn_server(driver)
        except Exception as vpn_exc:
            print(f"  ⚠️ [browser-splits] Proton VPN rotation note: {vpn_exc}", flush=True)

    try:
        handles = list(driver.window_handles)
    except Exception as exc:
        print(f"⚠️ [browser-splits] Error querying window handles: {exc}")
        try:
            driver.quit()
        except Exception:
            pass
        return 0

    print(f"✅ [browser-splits] Attached to Playwright MCP. Found {len(handles)} window handles/tabs (reload={reload_tabs}).")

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
    covered_by_open_tabs = set()
    vsin_tab_handle = None
    captcha_aborted = False
    cookies_saved_this_run = False

    # Passively inspect open VSiN tabs BEFORE refreshing any tab
    if inspect_open_vsin_tabs_passively(driver, caller="update_dk_circa_browser.py"):
        print("🛑 [browser-splits] Open VSiN tab has active CAPTCHA challenge. Aborting before any tab refresh.")
        try:
            driver.quit()
        except Exception:
            pass
        if cur:
            cur.close()
        if conn:
            conn.close()
        return 0

    # Discover existing main DK / CIRCA tabs and any extra league tabs in a single MCP call
    if hasattr(driver, "prune_blank_tabs"):
        pruned_n = driver.prune_blank_tabs()
        if pruned_n:
            print(f"🧹 [browser-splits] Pruned {pruned_n} stray about:blank tab(s).")
            handles = list(driver.window_handles)

    main_tabs_by_source = {}  # "DK" -> handle, "CIRCA" -> handle
    duplicate_main_handles = []
    extra_vsin_handles = []
    if hasattr(driver, "list_tabs_metadata"):
        tabs_meta = driver.list_tabs_metadata()
        tab_pairs = [(t.get("handle"), t.get("url") or "") for t in tabs_meta if t.get("handle")]
    else:
        tab_pairs = []
        for h in handles:
            try:
                driver.switch_to.window(h)
                tab_pairs.append((h, driver.current_url or ""))
            except Exception:
                continue

    for h, u in tab_pairs:
        if not u.startswith("http") or "betting-splits" not in u:
            continue
        parsed_u = urllib.parse.urlparse(u)
        qs_u = urllib.parse.parse_qs(parsed_u.query)
        src_p = qs_u.get("source", [""])[0].upper()
        src = "CIRCA" if ("CIRCA" in src_p or "source=circa" in u.lower()) else "DK"
        sp_p = qs_u.get("sport", [""])[0].strip()
        lg_p = qs_u.get("league", [""])[0].strip()
        if not sp_p and not lg_p:
            if src not in main_tabs_by_source:
                main_tabs_by_source[src] = h
            else:
                duplicate_main_handles.append(h)
        else:
            extra_vsin_handles.append(h)

    # Ensure both permanent main tabs (DK and CIRCA) exist so all games are seeded from both tabs
    newly_opened_handles = set()
    for src in ("DK", "CIRCA"):
        if src not in main_tabs_by_source and not captcha_aborted and not is_vsin_captcha_tripped():
            default_main_url = f"https://data.vsin.com/betting-splits/?source={src}&view=updated"
            eff_min = max(15.0, float(sleep_min or 15.0))
            eff_max = max(eff_min, float(sleep_max or 18.0))
            target_interval = round(random.uniform(eff_min, eff_max), 2) if sleep_max > 0 else 15.0
            enforce_vsin_rate_limit(
                min_interval=target_interval,
                caller=f"update_dk_circa_browser open missing {src} main tab",
            )
            print(f"  🆕 [browser-splits] Opening missing permanent {src} main tab: {default_main_url}...", flush=True)
            try:
                reused_handle = None
                while duplicate_main_handles and not reused_handle:
                    cand_h = duplicate_main_handles.pop(0)
                    try:
                        driver.switch_to.window(cand_h)
                        reused_handle = cand_h
                    except Exception:
                        continue
                if not reused_handle:
                    for bh in driver.window_handles:
                        if bh not in main_tabs_by_source.values() and bh not in extra_vsin_handles and bh not in duplicate_main_handles:
                            try:
                                driver.switch_to.window(bh)
                                if (driver.current_url or "") in ("", "about:blank"):
                                    reused_handle = bh
                                    break
                            except Exception:
                                continue
                if not reused_handle:
                    driver.switch_to.new_window("tab")
                h = driver.current_window_handle
                driver.get(default_main_url)
                if hasattr(driver, "wait_for_selector"):
                    driver.wait_for_selector("div.sp-table-wrap, table.sp-table", timeout=15)
                time.sleep(1.5)
                # Ensure VSiN Pro cookies are present if subscriber wall is shown
                try:
                    auth_c = driver.get_cookie("vsin_auth")
                    saved_cookies = load_saved_vsin_cookies()
                    if (not auth_c or str(auth_c.get("value", "")).lower() not in ("premium", "pro")) and saved_cookies:
                        inject_vsin_cookies_into_driver(driver)
                        enforce_vsin_rate_limit(
                            min_interval=target_interval,
                            caller=f"update_dk_circa_browser reload {src} after cookie restore",
                        )
                        driver.get(default_main_url)
                        if hasattr(driver, "wait_for_selector"):
                            driver.wait_for_selector("div.sp-table-wrap, table.sp-table", timeout=15)
                        time.sleep(1.5)
                except Exception as c_exc:
                    print(f"     ⚠️ Warning checking/restoring VSiN cookies: {c_exc}")
                main_tabs_by_source[src] = h
                newly_opened_handles.add(h)
            except Exception as open_exc:
                print(f"     ⚠️ Error opening permanent {src} main tab: {open_exc}")

    # Close any excess duplicate main overview tabs so we never double-reload the same book
    if not dry_run and duplicate_main_handles:
        for dup_h in duplicate_main_handles:
            try:
                if len(driver.window_handles) > 2:
                    driver.switch_to.window(dup_h)
                    print(f"  🧹 [browser-splits] Closing duplicate main VSiN tab: {driver.current_url}")
                    driver.close()
            except Exception:
                pass

    # Order handles: DK main tab first (to seed/insert games), then CIRCA main tab, then any extra tabs
    ordered_handles = []
    for src in ("DK", "CIRCA"):
        if src in main_tabs_by_source:
            ordered_handles.append(main_tabs_by_source[src])
    for eh in extra_vsin_handles:
        if eh not in ordered_handles:
            ordered_handles.append(eh)

    for idx, handle in enumerate(ordered_handles):
        try:
            driver.switch_to.window(handle)
            url = driver.current_url or ""
        except Exception as exc:
            print(f"  [Tab {idx+1}] Warning switching to window: {exc}")
            continue

        if not url.startswith("http") or "betting-splits" not in url:
            continue

        if check_driver_for_vsin_captcha(driver, caller="update_dk_circa_browser.py", context_url=url):
            captcha_aborted = True
            break

        if vsin_tab_handle is None:
            vsin_tab_handle = handle

        if reload_tabs and handle not in newly_opened_handles:
            eff_min = max(15.0, float(sleep_min or 15.0))
            eff_max = max(eff_min, float(sleep_max or 18.0))
            target_interval = round(random.uniform(eff_min, eff_max), 2) if sleep_max > 0 else 15.0
            enforce_vsin_rate_limit(
                min_interval=target_interval,
                caller=f"update_dk_circa_browser Tab {idx+1}",
            )

            print(f"  🔄 [Tab {idx+1}] Reloading page: {url}...")
            try:
                driver.refresh()
                if hasattr(driver, "wait_for_selector"):
                    driver.wait_for_selector("div.sp-table-wrap, table.sp-table", timeout=15)
                else:
                    from selenium.webdriver.common.by import By
                    from selenium.webdriver.support.ui import WebDriverWait
                    from selenium.webdriver.support import expected_conditions as EC

                    try:
                        WebDriverWait(driver, 15).until(
                            EC.presence_of_element_located((By.CSS_SELECTOR, "div.sp-table-wrap, table.sp-table"))
                        )
                    except Exception as wait_exc:
                        print(f"     ⚠️ Timeout waiting for betting splits table: {wait_exc}")
                time.sleep(1.5)
            except Exception as ref_exc:
                print(f"     ⚠️ Error refreshing tab: {ref_exc}")

            if check_driver_for_vsin_captcha(driver, caller="update_dk_circa_browser.py", context_url=url):
                captcha_aborted = True
                break

        try:
            html = driver.page_source or ""
        except Exception as exc:
            print(f"  [Tab {idx+1}] Warning reading DOM for {url}: {exc}")
            continue

        if "sp-table-wrap" not in html and "<table" not in html.lower():
            if check_driver_for_vsin_captcha(driver, caller="update_dk_circa_browser.py", context_url=url):
                captcha_aborted = True
                break
            print(f"  [Tab {idx+1}] Skipping {url}: No betting splits tables found in DOM.")
            continue

        if not dry_run and not cookies_saved_this_run and "sp-table-wrap" in html and hasattr(driver, "save_vsin_cookies"):
            try:
                saved = driver.save_vsin_cookies()
                cookies_saved_this_run = True
                if saved and not quiet:
                    print(f"  🍪 [vsin-cookies] Saved {len(saved)} live vsin.com cookies to vsin_cookies.pkl & vsin_cookies.json.")
            except Exception:
                pass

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

        # Safety guard: ensure CIRCA and DK tabs actually rendered the expected book's splits (not cross-book fallback/tab mixup)
        if source == "CIRCA" and "book-dk active" in html and "book-circa active" not in html:
            print(f"  ⚠️ [Tab {idx+1}] CIRCA URL rendered DraftKings active button; re-navigating to {url}...")
            try:
                driver.switch_to.window(handle)
                driver.get(url)
                time.sleep(2.0)
                html = driver.page_source or ""
            except Exception as renav_exc:
                print(f"     ⚠️ Re-navigation error on CIRCA tab: {renav_exc}")
            if "book-dk active" in html and "book-circa active" not in html:
                print(f"  🛑 [Tab {idx+1}] Skipping CIRCA DB update on {url} because DOM still shows DraftKings active (prevents DK->Circa contamination)!")
                continue
        elif source == "DK" and "book-circa active" in html and "book-dk active" not in html:
            dk_fix_url = url if "source=" in url.lower() else "https://data.vsin.com/betting-splits/?source=DK&view=updated"
            print(f"  ⚠️ [Tab {idx+1}] DK URL rendered Circa active button; re-navigating to {dk_fix_url}...")
            try:
                driver.switch_to.window(handle)
                driver.get(dk_fix_url)
                time.sleep(2.0)
                html = driver.page_source or ""
            except Exception as renav_exc:
                print(f"     ⚠️ Re-navigation error on DK tab: {renav_exc}")
            if "book-circa active" in html and "book-dk active" not in html:
                print(f"  🛑 [Tab {idx+1}] Skipping DK DB update on {url} because DOM still shows Circa active (prevents Circa->DK contamination)!")
                continue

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

        if sport_tag == "all":
            for gcode in stats.get("gameids", set()):
                covered_by_open_tabs.add((source, gcode))
        else:
            today_tab_games = stats.get("games_by_date", {}).get(today_str, 0)
            keep_extra_tab = today_tab_games > 5
            if keep_extra_tab:
                for gcode in stats.get("gameids", set()):
                    covered_by_open_tabs.add((source, gcode))
                print(f"   📌 Keeping {source} {sport_tag.upper()} tab open ({today_tab_games} games today > 5): {url}")
            elif not dry_run:
                try:
                    if len(driver.window_handles) > 2:
                        print(f"   🔒 Closing extra league tab ({sport_tag.upper()}, {today_tab_games} games today <= 5 -> line history): {url}")
                        driver.close()
                except Exception as close_exc:
                    print(f"   ⚠️ Warning closing extra league tab: {close_exc}")

    # Poll per-game line history (splits_history.php) for upcoming/just-started "Other" games (and <=5 Soccer/Tennis tabs)
    if not captcha_aborted and not is_vsin_captcha_tripped():
        try:
            if vsin_tab_handle and vsin_tab_handle in driver.window_handles:
                driver.switch_to.window(vsin_tab_handle)
            elif driver.window_handles:
                driver.switch_to.window(driver.window_handles[0])
            hist_stats = poll_upcoming_game_line_histories(
                driver,
                cur,
                output_dir=output_dir,
                now_ny=now_ny,
                dry_run=dry_run,
                quiet=quiet,
                covered_codes=covered_by_open_tabs,
            )
            total_updated_dk += hist_stats.get("dk_updated", 0)
            total_updated_circa += hist_stats.get("circa_updated", 0)
        except Exception as hist_exc:
            print(f"  ⚠️ Warning polling per-game line histories: {hist_exc}")

    # Disconnect driver cleanly without closing Chrome or any tabs
    try:
        driver.quit()
    except Exception:
        pass

    if not dry_run and cur is not None:
        try:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sports.source_feed_status (
                    source_key TEXT PRIMARY KEY,
                    last_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    note TEXT
                );
                """
            )
            for fk, cnt in (("dk", total_inserted_dk + total_updated_dk), ("circa", total_updated_circa)):
                if cnt > 0:
                    cur.execute(
                        """
                        INSERT INTO sports.source_feed_status (source_key, last_updated_at)
                        VALUES (%s, NOW())
                        ON CONFLICT (source_key) DO UPDATE SET last_updated_at = NOW();
                        """,
                        (fk,),
                    )
        except Exception as hb_exc:
            print(f"[dk_circa_browser] Warning updating source_feed_status: {hb_exc}")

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
    from playwright_mcp_driver import get_configured_playwright_port
    parser = argparse.ArgumentParser(description="Poll betting splits directly from Playwright MCP browser session.")
    parser.add_argument("--port", type=int, default=get_configured_playwright_port(8932), help="Playwright MCP port (default: PLAYWRIGHT_PORT or 8932).")
    parser.add_argument("--host", type=str, default=os.environ.get("PLAYWRIGHT_MCP_HOST", "127.0.0.1"), help="Playwright MCP host (default: 127.0.0.1).")
    parser.add_argument("--mcp-url", type=str, default=os.environ.get("PLAYWRIGHT_MCP_URL"), help="Explicit Playwright MCP URL (e.g. http://127.0.0.1:8932/mcp).")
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
    parser.add_argument("--sleep-min", type=float, default=15.0, help="Minimum random sleep between tab refreshes in seconds (default: 15.0, floor: 15.0).")
    parser.add_argument("--sleep-max", type=float, default=18.0, help="Maximum random sleep between tab refreshes in seconds (default: 18.0).")
    parser.add_argument("--rotate-vpn", action="store_true", help="Rotate Proton VPN server before polling tabs.")
    parser.add_argument("--no-vpn-rotate", action="store_true", help="Do not rotate Proton VPN server before polling tabs (default).")
    parser.add_argument("--dry-run", action="store_true", help="Inspect and parse DOM without modifying DB or writing files.")
    parser.add_argument("--quiet", action="store_true", help="Suppress individual matchup printouts.")
    parser.add_argument("--force", action="store_true", help="Bypass the 2:00 AM - 7:00 AM EST overnight break.")
    args = parser.parse_args()

    pause_reason = vsin_pause_reason("update_dk_circa_browser.py")
    if pause_reason:
        print(f"⏸️ [VSiN Pause] update_dk_circa_browser.py is PAUSED ({pause_reason}). Exiting cleanly.")
        sys.exit(0)

    if not args.force and not is_dk_circa_active_hours():
        now_est = dt.datetime.now(ZoneInfo("America/New_York"))
        print(f"⏰ [browser-splits] Overnight break window (2:00 AM - 7:00 AM EST). Current time {now_est.strftime('%I:%M %p %Z')} is on break. update_dk_circa_browser.py is taking a break. Exiting cleanly.")
        sys.exit(0)

    sys.exit(poll_browser_splits(
        host=args.host,
        port=args.port,
        mcp_url=args.mcp_url,
        output_dir=args.output_dir,
        reload_tabs=args.reload,
        sleep_min=args.sleep_min,
        sleep_max=args.sleep_max,
        dry_run=args.dry_run,
        quiet=args.quiet,
        force=args.force,
        rotate_vpn=bool(args.rotate_vpn and not args.no_vpn_rotate),
    ))


if __name__ == "__main__":
    main()

