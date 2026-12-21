#!/usr/bin/env bash
""":"
_sc_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
if [ -x "$_sc_dir/.venv/bin/python" ]; then
    exec "$_sc_dir/.venv/bin/python" "$0" "$@"
else
    exec python3 "$0" "$@"
fi
":"""
"""
Targeted SICScore NFL & NBA Gametime Health Grades Monitor & Updater
====================================================================
Designed for automated execution in run_all.py.

Rules:
1. NFL: Looks ahead up to 8 days.
   - Triggers scrape if an NFL game in sports.data has NO linked health_grades_gametime record.
   - OR if the game starts within 12 hours and hasn't been refreshed in the last 1 hour.
2. NBA: Looks ONLY at today's games (date::date = CURRENT_DATE).
   - Scrapes team health scores from https://sicscore.com/dashboard/teams (even without matchup page).
   - Only updates records for teams playing today.
   - Games playing tomorrow are updated after midnight going forward to gametime.
3. If no games qualify, exits immediately in < 0.1s.
"""

import argparse
import datetime
import json
import os
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(line_buffering=True)

from bs4 import BeautifulSoup
from curl_cffi import requests
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent
COOKIES_FILE = REPO_DIR / "sicscore_cookies.json"
DB_DSN = (
    os.environ.get("SPORTS_DB_DSN")
    or os.environ.get("DATABASE_URL")
    or "dbname='sports' user='postgres' host='localhost' port='5432'"
)

# NFL Team Mapping
NFL_TEAM_CODE_TO_NAMES = {
    'ARI': ['arizona cardinals', 'az cardinals', 'cardinals'],
    'ATL': ['atlanta falcons', 'atl falcons', 'falcons'],
    'BAL': ['baltimore ravens', 'bal ravens', 'ravens'],
    'BUF': ['buffalo bills', 'buf bills', 'bills'],
    'CAR': ['carolina panthers', 'car panthers', 'panthers'],
    'CHI': ['chicago bears', 'chi bears', 'bears'],
    'CIN': ['cincinnati bengals', 'cin bengals', 'bengals'],
    'CLE': ['cleveland browns', 'cle browns', 'browns'],
    'DAL': ['dallas cowboys', 'dal cowboys', 'cowboys'],
    'DEN': ['denver broncos', 'den broncos', 'broncos'],
    'DET': ['detroit lions', 'det lions', 'lions'],
    'GB':  ['green bay packers', 'gb packers', 'packers'],
    'HOU': ['houston texans', 'hou texans', 'texans'],
    'IND': ['indianapolis colts', 'ind colts', 'colts'],
    'JAX': ['jacksonville jaguars', 'jax jaguars', 'jaguars'],
    'KC':  ['kansas city chiefs', 'kc chiefs', 'chiefs'],
    'LAC': ['los angeles chargers', 'la chargers', 'lac chargers', 'chargers'],
    'LAR': ['los angeles rams', 'la rams', 'lar rams', 'rams'],
    'LV':  ['las vegas raiders', 'lv raiders', 'oakland raiders', 'raiders'],
    'MIA': ['miami dolphins', 'mia dolphins', 'dolphins'],
    'MIN': ['minnesota vikings', 'min vikings', 'vikings'],
    'NE':  ['new england patriots', 'ne patriots', 'patriots'],
    'NO':  ['new orleans saints', 'no saints', 'saints'],
    'NYG': ['new york giants', 'ny giants', 'nyg giants', 'giants'],
    'NYJ': ['new york jets', 'ny jets', 'nyj jets', 'jets'],
    'PHI': ['philadelphia eagles', 'phi eagles', 'eagles'],
    'PIT': ['pittsburgh steelers', 'pit steelers', 'steelers'],
    'SEA': ['seattle seahawks', 'sea seahawks', 'seahawks'],
    'SF':  ['san francisco 49ers', 'sf 49ers', '49ers', 'niners', 'forty niners'],
    'TB':  ['tampa bay buccaneers', 'tb buccaneers', 'bucs', 'buccaneers'],
    'TEN': ['tennessee titans', 'ten titans', 'titans'],
    'WAS': ['washington commanders', 'wash commanders', 'washington football', 'commanders', 'redskins']
}

NFL_NAME_TO_CODE = {}
for code, aliases in NFL_TEAM_CODE_TO_NAMES.items():
    NFL_NAME_TO_CODE[code.lower()] = code
    for a in aliases:
        NFL_NAME_TO_CODE[a.lower()] = code

# NBA Team Mapping
NBA_TEAM_MAP = {
    "atlanta hawks": "ATL", "hawks": "ATL", "atl": "ATL",
    "boston celtics": "BOS", "celtics": "BOS", "bos": "BOS",
    "brooklyn nets": "BKN", "nets": "BKN", "bkn": "BKN",
    "charlotte hornets": "CHA", "hornets": "CHA", "cha": "CHA",
    "chicago bulls": "CHI", "bulls": "CHI", "chi": "CHI",
    "cleveland cavaliers": "CLE", "cavaliers": "CLE", "cavs": "CLE", "cle": "CLE",
    "dallas mavericks": "DAL", "mavericks": "DAL", "mavs": "DAL", "dal": "DAL",
    "denver nuggets": "DEN", "nuggets": "DEN", "den": "DEN",
    "detroit pistons": "DET", "pistons": "DET", "det": "DET",
    "golden state warriors": "GSW", "warriors": "GSW", "gsw": "GSW", "gs warriors": "GSW", "gs": "GSW",
    "houston rockets": "HOU", "rockets": "HOU", "hou": "HOU",
    "indiana pacers": "IND", "pacers": "IND", "ind": "IND",
    "la clippers": "LAC", "los angeles clippers": "LAC", "clippers": "LAC", "lac": "LAC",
    "la lakers": "LAL", "los angeles lakers": "LAL", "lakers": "LAL", "lal": "LAL",
    "memphis grizzlies": "MEM", "grizzlies": "MEM", "mem": "MEM",
    "miami heat": "MIA", "heat": "MIA", "mia": "MIA",
    "milwaukee bucks": "MIL", "bucks": "MIL", "mil": "MIL",
    "minnesota timberwolves": "MIN", "timberwolves": "MIN", "wolves": "MIN", "min": "MIN", "twolves": "MIN", "t'wolves": "MIN",
    "new orleans pelicans": "NOP", "pelicans": "NOP", "nop": "NOP", "no pelicans": "NOP", "no": "NOP",
    "new york knicks": "NYK", "knicks": "NYK", "nyk": "NYK", "ny knicks": "NYK", "ny": "NYK",
    "oklahoma city thunder": "OKC", "thunder": "OKC", "okc": "OKC",
    "orlando magic": "ORL", "magic": "ORL", "orl": "ORL",
    "philadelphia 76ers": "PHI", "76ers": "PHI", "sixers": "PHI", "phi": "PHI",
    "phoenix suns": "PHX", "suns": "PHX", "phx": "PHX", "pho suns": "PHX", "pho": "PHX",
    "portland trail blazers": "POR", "trail blazers": "POR", "blazers": "POR", "trailblazers": "POR", "portland trailblazers": "POR", "por": "POR",
    "sacramento kings": "SAC", "kings": "SAC", "sac": "SAC",
    "san antonio spurs": "SAS", "spurs": "SAS", "sas": "SAS", "sa spurs": "SAS", "sa": "SAS",
    "toronto raptors": "TOR", "raptors": "TOR", "tor": "TOR",
    "utah jazz": "UTA", "jazz": "UTA", "uta": "UTA",
    "washington wizards": "WAS", "wizards": "WAS", "was": "WAS"
}

SEASON_KICKOFF_TUESDAYS = {
    2021: datetime.date(2021, 9, 7),
    2022: datetime.date(2022, 9, 6),
    2023: datetime.date(2023, 9, 5),
    2024: datetime.date(2024, 9, 3),
    2025: datetime.date(2025, 9, 2),
    2026: datetime.date(2026, 9, 8),
    2027: datetime.date(2027, 9, 7),
}


def normalize_nfl_team(name: str) -> str:
    if not name: return ''
    cleaned = re.sub(r'[\(\)]', '', name).strip().lower()
    if cleaned.upper() in NFL_TEAM_CODE_TO_NAMES:
        return cleaned.upper()
    if cleaned in NFL_NAME_TO_CODE:
        return NFL_NAME_TO_CODE[cleaned]
    # Check exact word boundary for aliases, sorted longest to shortest to prevent substring collisions
    for alias in sorted(NFL_NAME_TO_CODE.keys(), key=len, reverse=True):
        if len(alias) >= 3 and re.search(r'\b' + re.escape(alias) + r'\b', cleaned):
            return NFL_NAME_TO_CODE[alias]
    return cleaned.upper()[:3]


def normalize_nba_team(name: str) -> str:
    if not name: return ''
    cleaned = re.sub(r'[\(\)]', '', name).strip().lower()
    if cleaned.upper() in NBA_TEAM_MAP.values():
        return cleaned.upper()
    if cleaned in NBA_TEAM_MAP:
        return NBA_TEAM_MAP[cleaned]
    for alias in sorted(NBA_TEAM_MAP.keys(), key=len, reverse=True):
        if len(alias) >= 2 and re.search(r'\b' + re.escape(alias) + r'\b', cleaned):
            return NBA_TEAM_MAP[alias]
    return cleaned.upper()[:3]


def get_session():
    """Initializes curl_cffi session with saved cookies."""
    session = requests.Session(impersonate="chrome120")
    if COOKIES_FILE.exists():
        try:
            with open(COOKIES_FILE, "r", encoding="utf-8") as f:
                cookie_list = json.load(f)
            for c in cookie_list:
                session.cookies.set(c["name"], c["value"], domain="sicscore.com")
        except Exception as e:
            print(f"Warning loading cookies: {e}", file=sys.stderr)
    return session


def to_float_or_none(val):
    if val is None or str(val).strip() in ('', '-', 'N/A', 'None'):
        return None
    try:
        return float(str(val).replace('+', '').strip())
    except ValueError:
        return None


def get_nfl_season_and_week(game_date: datetime.date):
    """Calculates NFL season and week from a game date."""
    year = game_date.year
    # If game is in Jan/Feb, season belongs to previous calendar year
    season = year if game_date.month >= 7 else year - 1
    kickoff_tue = SEASON_KICKOFF_TUESDAYS.get(season, datetime.date(season, 9, 8))
    
    delta_days = (game_date - kickoff_tue).days
    if delta_days < 0:
        # Preseason or early Week 1
        return season, 1, 1
    
    week_num = (delta_days // 7) + 1
    if week_num <= 18:
        return season, week_num, 1
    else:
        # Postseason
        post_week = min(4, week_num - 18)
        return season, post_week, 3


def ensure_gametime_table(cur):
    """Ensures sports.health_grades_gametime schema is configured."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sports.health_grades_gametime (
            id SERIAL PRIMARY KEY,
            sports_data_id INTEGER REFERENCES sports.data(id) ON DELETE SET NULL,
            sport VARCHAR(10) NOT NULL DEFAULT 'NFL',
            season INTEGER NOT NULL,
            season_type INTEGER NOT NULL DEFAULT 1,
            week INTEGER NOT NULL,
            team VARCHAR(10) NOT NULL,
            team_overall NUMERIC(5,2),
            offense NUMERIC(5,2),
            defense NUMERIC(5,2),
            run_offense NUMERIC(5,2),
            pass_offense NUMERIC(5,2),
            run_defense NUMERIC(5,2),
            pass_defense NUMERIC(5,2),
            sic_edge NUMERIC(5,2),
            spread VARCHAR(20),
            moneyline VARCHAR(20),
            over_under VARCHAR(20),
            game_datetime VARCHAR(100),
            created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
            modified_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
            CONSTRAINT uq_health_grades_gametime UNIQUE (sport, season, season_type, week, team)
        );

        CREATE INDEX IF NOT EXISTS idx_hg_gt_sports_data_id ON sports.health_grades_gametime (sports_data_id);
        CREATE INDEX IF NOT EXISTS idx_hg_gt_season_week ON sports.health_grades_gametime (sport, season, season_type, week);
        CREATE INDEX IF NOT EXISTS idx_hg_gt_team ON sports.health_grades_gametime (team);

        ALTER TABLE sports.health_grades_gametime ADD COLUMN IF NOT EXISTS alert_sent BOOLEAN DEFAULT FALSE;
    """)


def _to_utc_dt(dt_val):
    if dt_val is None:
        return None
    if dt_val.tzinfo is None:
        dt_val = dt_val.replace(tzinfo=ZoneInfo("America/New_York"))
    return dt_val.astimezone(datetime.timezone.utc)


def check_qualifying_games(cur, force_all=False):
    """
    Checks if there are NFL (next 8 days) or NBA (next 4 days) games requiring scrape.
    Returns: (nfl_needs_scrape, nfl_target_weeks, nba_needs_scrape, nba_target_dates)
    """
    ensure_gametime_table(cur)

    # 1. Check NFL
    cur.execute("""
        SELECT 
            d.id, d.date::date, d.date, d.away_team, d.home_team,
            COUNT(h.id) as h_count,
            MAX(h.modified_at) as last_mod
        FROM sports.data d
        LEFT JOIN sports.health_grades_gametime h 
          ON h.sports_data_id = d.id AND h.sport = 'NFL'
        WHERE UPPER(d.sport) = 'NFL'
          AND d.date::date >= CURRENT_DATE - INTERVAL '1 day'
          AND d.date::date <= CURRENT_DATE + INTERVAL '8 days'
        GROUP BY d.id, d.date, d.away_team, d.home_team
        ORDER BY d.date ASC;
    """)
    nfl_games = cur.fetchall()

    nfl_targets = set()
    now_utc = datetime.datetime.now(datetime.timezone.utc)

    for gid, gdate, gdatetime, away, home, h_count, last_mod in nfl_games:
        needs_update = False
        if force_all or h_count == 0:
            needs_update = True
        elif gdatetime:
            # Check 12-hour window
            gdt_utc = _to_utc_dt(gdatetime)
            hours_to_game = (gdt_utc - now_utc).total_seconds() / 3600.0
            if -4.0 <= hours_to_game <= 12.0:
                # Refresh if older than 1 hour
                last_mod_utc = _to_utc_dt(last_mod)
                if not last_mod_utc or (now_utc - last_mod_utc).total_seconds() > 3600:
                    needs_update = True

        if needs_update and gdate:
            season, week, stype = get_nfl_season_and_week(gdate)
            nfl_targets.add((season, week, stype))

    # 2. Check NBA (TODAY ONLY)
    cur.execute("""
        SELECT 
            d.id, d.date::date, d.date, d.away_team, d.home_team,
            COUNT(h.id) as h_count,
            MAX(h.modified_at) as last_mod
        FROM sports.data d
        LEFT JOIN sports.health_grades_gametime h 
          ON h.sports_data_id = d.id AND h.sport = 'NBA'
        WHERE UPPER(d.sport) = 'NBA'
          AND d.date::date = CURRENT_DATE
        GROUP BY d.id, d.date, d.away_team, d.home_team
        ORDER BY d.date ASC;
    """)
    nba_games = cur.fetchall()

    nba_targets = set()
    for gid, gdate, gdatetime, away, home, h_count, last_mod in nba_games:
        needs_update = False
        if force_all or h_count < 2:
            needs_update = True
        elif gdatetime:
            gdt_utc = _to_utc_dt(gdatetime)
            hours_to_game = (gdt_utc - now_utc).total_seconds() / 3600.0
            if -4.0 <= hours_to_game <= 12.0:
                last_mod_utc = _to_utc_dt(last_mod)
                if not last_mod_utc or (now_utc - last_mod_utc).total_seconds() > 3600:
                    needs_update = True

        if needs_update and gdate:
            nba_targets.add(gdate.strftime("%Y-%m-%d"))

    return bool(nfl_targets), list(nfl_targets), bool(nba_targets), sorted(list(nba_targets))


def scrape_nfl_matchups(session, season: int, week: int, season_type: int = 1) -> list[dict]:
    """Scrapes NFL week from dashboard/match-ups."""
    session.cookies.set("league", "nfl", domain="sicscore.com")
    url = f"https://sicscore.com/dashboard/match-ups?tab=game-matchups&season={season}&week={week}&season_type={season_type}"
    try:
        r = session.get(url, timeout=15)
        if r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        tables = soup.find_all("table")
        games = []
        step = 4 if len(tables) >= 4 else 1

        for idx in range(0, len(tables), step):
            target_table = tables[idx + 3] if (step == 4 and idx + 3 < len(tables)) else tables[idx]
            card_parent = target_table.find_parent("div")
            while card_parent and not card_parent.find(string=re.compile(r"Gametime:|AM|PM|vs")):
                if card_parent.parent: card_parent = card_parent.parent
                else: break

            game_dt_str = ""
            if card_parent:
                dt_match = re.search(r"Gametime:\s*([A-Za-z]+,\s+[A-Za-z]+\s+\d+,\s+\d+:\d+\s*[AP]M)", card_parent.get_text())
                if dt_match:
                    game_dt_str = dt_match.group(1).strip()

            rows = target_table.find_all("tr")
            if len(rows) < 3: continue

            a_clean = [c.get_text(strip=True) for c in rows[1].find_all(["th", "td"])]
            h_clean = [c.get_text(strip=True) for c in rows[2].find_all(["th", "td"])]

            away_raw = a_clean[0] if len(a_clean) > 0 else ""
            home_raw = h_clean[0] if len(h_clean) > 0 else ""
            away_abbr = normalize_nfl_team(away_raw)
            home_abbr = normalize_nfl_team(home_raw)

            if len(a_clean) >= 12 and len(h_clean) >= 12:
                away_edge = a_clean[1]
                home_edge = h_clean[1]
                away_score = to_float_or_none(a_clean[2])
                home_score = to_float_or_none(h_clean[2])
                away_off = to_float_or_none(a_clean[3])
                home_off = to_float_or_none(h_clean[3])
                away_def = to_float_or_none(a_clean[5] if a_clean[4] == '' else a_clean[4])
                home_def = to_float_or_none(h_clean[4] if h_clean[4] != '' else h_clean[5])
                away_off_run = to_float_or_none(a_clean[6])
                home_off_run = to_float_or_none(h_clean[5] if len(h_clean)>5 else None)
                away_def_run = to_float_or_none(a_clean[8] if len(a_clean)>8 else None)
                home_def_run = to_float_or_none(h_clean[6] if len(h_clean)>6 else None)
                away_off_pass = to_float_or_none(a_clean[9] if len(a_clean)>9 else None)
                home_off_pass = to_float_or_none(h_clean[7] if len(h_clean)>7 else None)
                away_def_pass = to_float_or_none(a_clean[11] if len(a_clean)>11 else None)
                home_def_pass = to_float_or_none(h_clean[8] if len(h_clean)>8 else None)
                away_spread = a_clean[12] if len(a_clean) > 12 else ""
                home_spread = h_clean[9] if len(h_clean) > 9 else ""
                away_ml = a_clean[13] if len(a_clean) > 13 else ""
                home_ml = h_clean[10] if len(h_clean) > 10 else ""
                over_under = h_clean[11] if len(h_clean) > 11 else ""
            else:
                away_edge = a_clean[1] if len(a_clean) > 1 else ""
                home_edge = h_clean[1] if len(h_clean) > 1 else ""
                away_score = to_float_or_none(a_clean[2] if len(a_clean) > 2 else None)
                home_score = to_float_or_none(h_clean[2] if len(h_clean) > 2 else None)
                away_off = to_float_or_none(a_clean[3] if len(a_clean) > 3 else None)
                home_off = to_float_or_none(h_clean[3] if len(h_clean) > 3 else None)
                away_def = to_float_or_none(a_clean[4] if len(a_clean) > 4 else None)
                home_def = to_float_or_none(h_clean[4] if len(h_clean) > 4 else None)
                away_off_run = home_off_run = away_def_run = home_def_run = None
                away_off_pass = home_off_pass = away_def_pass = home_def_pass = None
                away_spread = home_spread = away_ml = home_ml = over_under = ""

            sic_edge_val = to_float_or_none(away_edge) or to_float_or_none(home_edge)

            games.append({
                "sport": "NFL",
                "season": season,
                "season_type": season_type,
                "week": week,
                "game_datetime": game_dt_str,
                "away_team": away_abbr,
                "away_score": away_score,
                "away_offense": away_off,
                "away_defense": away_def,
                "away_off_run": away_off_run,
                "away_def_run": away_def_run,
                "away_off_pass": away_off_pass,
                "away_def_pass": away_def_pass,
                "away_spread": away_spread,
                "away_ml": away_ml,
                "home_team": home_abbr,
                "home_score": home_score,
                "home_offense": home_off,
                "home_defense": home_def,
                "home_off_run": home_off_run,
                "home_def_run": home_def_run,
                "home_off_pass": home_off_pass,
                "home_def_pass": home_def_pass,
                "home_spread": home_spread,
                "home_ml": home_ml,
                "over_under": over_under,
                "sic_edge": sic_edge_val
            })
        return games
    except Exception as e:
        print(f"Error scraping NFL week {week}: {e}", file=sys.stderr)
        return []


def scrape_nba_date(session, date_str: str, season: int) -> list[dict]:
    """Scrapes NBA game health cards for a date."""
    session.cookies.set("league", "nba", domain="sicscore.com")
    url = f"https://sicscore.com/dashboard/game-views?season={season}&date={date_str}&timezone=America%2FNew_York"
    try:
        r = session.get(url, timeout=15)
        if r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        tables = soup.find_all("table")
        games = []

        for t in tables:
            rows = t.find_all("tr")
            if len(rows) < 3: continue
            a_cols = [c.get_text(strip=True) for c in rows[1].find_all(["th", "td"])]
            h_cols = [c.get_text(strip=True) for c in rows[2].find_all(["th", "td"])]
            if len(a_cols) < 3 or len(h_cols) < 3: continue

            away_raw = a_cols[0].replace("(", "").replace(")", "").strip()
            away_edge = a_cols[1].strip() if len(a_cols) > 1 else ""
            away_score = to_float_or_none(a_cols[2])
            away_spread = a_cols[3] if len(a_cols) > 3 else ""
            away_ml = a_cols[4] if len(a_cols) > 4 else ""

            home_raw = h_cols[0].replace("(", "").replace(")", "").strip()
            home_edge = h_cols[1].strip() if len(h_cols) > 1 else ""
            home_score = to_float_or_none(h_cols[2])
            home_spread = h_cols[3] if len(h_cols) > 3 else ""
            home_ml = h_cols[4] if len(h_cols) > 4 else ""
            ou_total = h_cols[5] if len(h_cols) > 5 else ""

            away_abbr = normalize_nba_team(away_raw)
            home_abbr = normalize_nba_team(home_raw)
            sic_edge_val = to_float_or_none(away_edge) or to_float_or_none(home_edge)

            week_int = int(date_str.replace("-", ""))

            games.append({
                "sport": "NBA",
                "season": season,
                "season_type": 1,
                "week": week_int,
                "date_str": date_str,
                "game_datetime": date_str,
                "away_team": away_abbr,
                "away_score": away_score,
                "away_offense": None,
                "away_defense": None,
                "away_off_run": None,
                "away_def_run": None,
                "away_off_pass": None,
                "away_def_pass": None,
                "away_spread": away_spread,
                "away_ml": away_ml,
                "home_team": home_abbr,
                "home_score": home_score,
                "home_offense": None,
                "home_defense": None,
                "home_off_run": None,
                "home_def_run": None,
                "home_off_pass": None,
                "home_def_pass": None,
                "home_spread": home_spread,
                "home_ml": home_ml,
                "over_under": ou_total,
                "sic_edge": sic_edge_val
            })
        return games
    except Exception as e:
        print(f"Error scraping NBA date {date_str}: {e}", file=sys.stderr)
        return []


def scrape_nba_teams_dashboard(session) -> dict[str, float]:
    """
    Scrapes all NBA team health scores from https://sicscore.com/dashboard/teams.
    Sets cookie league=nba and extracts latest_score for all 30 teams from Next.js payload.
    Returns: dict mapping normalized team abbreviation (e.g. 'BOS', 'NYK', 'SAS') to health score (float).
    """
    session.cookies.set("league", "nba", domain="sicscore.com")
    url = "https://sicscore.com/dashboard/teams"
    try:
        r = session.get(url, timeout=15)
        if r.status_code != 200:
            print(f"Warning: Failed to fetch NBA teams dashboard (status {r.status_code})", file=sys.stderr)
            return {}

        pattern = r'\\"name\\":\\"([^\\"]+)\\",\\"abbreviation\\":\\"([^\\"]+)\\",(?:\\"logo\\":\\"[^\\"]*\\",)?\\"league\\":\\"nba\\",[^}]*?\\"latest_score\\":([0-9.]+)'
        matches = re.findall(pattern, r.text)

        if not matches:
            pattern_fallback = r'\\"abbreviation\\":\\"([^\\"]+)\\"[^{}]*?\\"league\\":\\"nba\\"[^{}]*?\\"latest_score\\":([0-9.]+)'
            fallback_matches = re.findall(pattern_fallback, r.text)
            matches = [("", abbr, score) for abbr, score in fallback_matches]

        team_scores = {}
        for match in matches:
            abbr = match[1] if len(match) == 3 else match[0]
            score = match[2] if len(match) == 3 else match[1]
            norm_abbr = normalize_nba_team(abbr)
            try:
                team_scores[norm_abbr] = float(score)
            except (ValueError, TypeError):
                continue

        return team_scores
    except Exception as e:
        print(f"Error scraping NBA teams dashboard: {e}", file=sys.stderr)
        return {}


def get_todays_nba_games_with_health(cur, session, today_str: str) -> list[dict]:
    """
    Fetches NBA games playing TODAY from sports.data, scrapes https://sicscore.com/dashboard/teams
    for team health scores, and constructs health grade game objects for today only.
    Also incorporates any matchup card metadata if available from dashboard/game-views.
    """
    # 1. Scrape all 30 NBA team health scores from dashboard/teams
    team_scores = scrape_nba_teams_dashboard(session)
    if team_scores:
        print(f"  ↳ Scraped {len(team_scores)} NBA team health scores from sicscore.com/dashboard/teams")

    # 2. Try scraping matchup cards (dashboard/game-views) for extra line/spread data if present
    year = int(today_str.split("-")[0])
    season = year if int(today_str.split("-")[1]) >= 10 else year
    matchup_cards = scrape_nba_date(session, today_str, season)
    if matchup_cards:
        print(f"  ↳ Found {len(matchup_cards)} matchup cards on dashboard/game-views.")

    card_lookup = {}
    for card in matchup_cards:
        k = (card.get("away_team"), card.get("home_team"))
        card_lookup[k] = card

    # 3. Query ONLY games playing TODAY from sports.data
    cur.execute("""
        SELECT id, away_team, home_team, date
        FROM sports.data
        WHERE UPPER(sport) = 'NBA'
          AND date::date = %s::date
        ORDER BY date ASC;
    """, (today_str,))
    today_games = cur.fetchall()

    mined_games = []
    week_int = int(today_str.replace("-", ""))

    for gid, away_raw, home_raw, gdate in today_games:
        away_abbr = normalize_nba_team(away_raw)
        home_abbr = normalize_nba_team(home_raw)

        # Match card if available
        card = card_lookup.get((away_abbr, home_abbr)) or card_lookup.get((home_abbr, away_abbr)) or {}

        away_sc = team_scores.get(away_abbr) if team_scores.get(away_abbr) is not None else card.get("away_score")
        home_sc = team_scores.get(home_abbr) if team_scores.get(home_abbr) is not None else card.get("home_score")

        sic_edge_val = None
        if away_sc is not None and home_sc is not None:
            sic_edge_val = round(abs(away_sc - home_sc), 1)
        elif card.get("sic_edge") is not None:
            sic_edge_val = card.get("sic_edge")

        g_dt_str = gdate.strftime("%Y-%m-%d %H:%M:%S") if gdate else today_str

        mined_games.append({
            "sport": "NBA",
            "sports_data_id": gid,
            "season": season,
            "season_type": 1,
            "week": week_int,
            "date_str": today_str,
            "game_datetime": g_dt_str,
            "away_team": away_abbr,
            "away_score": away_sc,
            "away_offense": None,
            "away_defense": None,
            "away_off_run": None,
            "away_def_run": None,
            "away_off_pass": None,
            "away_def_pass": None,
            "away_spread": card.get("away_spread", ""),
            "away_ml": card.get("away_ml", ""),
            "home_team": home_abbr,
            "home_score": home_sc,
            "home_offense": None,
            "home_defense": None,
            "home_off_run": None,
            "home_def_run": None,
            "home_off_pass": None,
            "home_def_pass": None,
            "home_spread": card.get("home_spread", ""),
            "home_ml": card.get("home_ml", ""),
            "over_under": card.get("over_under", ""),
            "sic_edge": sic_edge_val
        })

    return mined_games


def upsert_games_db(cur, games: list[dict]):
    """Matches games to sports.data and upserts into sports.health_grades_gametime."""
    upsert_sql = """
        INSERT INTO sports.health_grades_gametime (
            sports_data_id, sport, season, season_type, week, team, team_overall, offense, defense,
            run_offense, pass_offense, run_defense, pass_defense,
            sic_edge, spread, moneyline, over_under, game_datetime, created_at, modified_at
        ) VALUES (
            %(sports_data_id)s, %(sport)s, %(season)s, %(season_type)s, %(week)s, %(team)s, %(team_overall)s,
            %(offense)s, %(defense)s, %(run_offense)s, %(pass_offense)s, %(run_defense)s, %(pass_defense)s,
            %(sic_edge)s, %(spread)s, %(moneyline)s, %(over_under)s, %(game_datetime)s, NOW(), NOW()
        )
        ON CONFLICT (sport, season, season_type, week, team) DO UPDATE SET
            sports_data_id = EXCLUDED.sports_data_id,
            team_overall = EXCLUDED.team_overall,
            offense = EXCLUDED.offense,
            defense = EXCLUDED.defense,
            run_offense = EXCLUDED.run_offense,
            pass_offense = EXCLUDED.pass_offense,
            run_defense = EXCLUDED.run_defense,
            pass_defense = EXCLUDED.pass_defense,
            sic_edge = EXCLUDED.sic_edge,
            spread = EXCLUDED.spread,
            moneyline = EXCLUDED.moneyline,
            over_under = EXCLUDED.over_under,
            game_datetime = EXCLUDED.game_datetime,
            alert_sent = CASE 
                WHEN sports.health_grades_gametime.team_overall IS DISTINCT FROM EXCLUDED.team_overall THEN FALSE 
                ELSE sports.health_grades_gametime.alert_sent 
            END,
            modified_at = NOW();
    """

    inserted = 0
    matched = 0

    for g in games:
        sport = g["sport"]
        gid = None

        if g.get("sports_data_id"):
            gid = g["sports_data_id"]
        elif sport == "NFL":
            # Match NFL game: both away and home must match (allowing either orientation)
            a_aliases = NFL_TEAM_CODE_TO_NAMES.get(g['away_team'], [])
            h_aliases = NFL_TEAM_CODE_TO_NAMES.get(g['home_team'], [])
            a_patterns = [f"%{alias}%" for alias in a_aliases] + [g['away_team']]
            h_patterns = [f"%{alias}%" for alias in h_aliases] + [g['home_team']]
            cur.execute("""
                SELECT id FROM sports.data
                WHERE UPPER(sport) = 'NFL'
                  AND (
                      (away_team ILIKE ANY(%s) AND home_team ILIKE ANY(%s))
                      OR (away_team ILIKE ANY(%s) AND home_team ILIKE ANY(%s))
                  )
                  AND date::date >= CURRENT_DATE - INTERVAL '14 days'
                  AND date::date <= CURRENT_DATE + INTERVAL '14 days'
                ORDER BY date ASC LIMIT 1;
            """, (a_patterns, h_patterns, h_patterns, a_patterns))
            row = cur.fetchone()
            gid = row[0] if row else None
        else:
            # Match NBA game: both away and home must match
            cur.execute("""
                SELECT id FROM sports.data
                WHERE UPPER(sport) = 'NBA'
                  AND date::date = %s::date
                  AND (
                      (away_team ILIKE %s AND home_team ILIKE %s)
                      OR (away_team ILIKE %s AND home_team ILIKE %s)
                  )
                LIMIT 1;
            """, (g.get("date_str", ""), f"%{g['away_team']}%", f"%{g['home_team']}%", f"%{g['home_team']}%", f"%{g['away_team']}%"))
            row = cur.fetchone()
            gid = row[0] if row else None

        if gid:
            matched += 1
        elif sport == "NBA":
            # Strict rule: NEVER upsert NBA health scores without a matched game scheduled today!
            continue

        # Upsert Away
        if g["away_score"] is not None:
            cur.execute(upsert_sql, {
                "sports_data_id": gid,
                "sport": sport,
                "season": g["season"],
                "season_type": g["season_type"],
                "week": g["week"],
                "team": g["away_team"],
                "team_overall": g["away_score"],
                "offense": g["away_offense"],
                "defense": g["away_defense"],
                "run_offense": g["away_off_run"],
                "pass_offense": g["away_off_pass"],
                "run_defense": g["away_def_run"],
                "pass_defense": g["away_def_pass"],
                "sic_edge": g["sic_edge"],
                "spread": g["away_spread"],
                "moneyline": g["away_ml"],
                "over_under": g["over_under"],
                "game_datetime": g["game_datetime"]
            })
            inserted += 1

        # Upsert Home
        if g["home_score"] is not None:
            cur.execute(upsert_sql, {
                "sports_data_id": gid,
                "sport": sport,
                "season": g["season"],
                "season_type": g["season_type"],
                "week": g["week"],
                "team": g["home_team"],
                "team_overall": g["home_score"],
                "offense": g["home_offense"],
                "defense": g["home_defense"],
                "run_offense": g["home_off_run"],
                "pass_offense": g["home_off_pass"],
                "run_defense": g["home_def_run"],
                "pass_defense": g["home_def_pass"],
                "sic_edge": g["sic_edge"],
                "spread": g["home_spread"],
                "moneyline": g["home_ml"],
                "over_under": g["over_under"],
                "game_datetime": g["game_datetime"]
            })
            inserted += 1

    # Strict rule: Delete any NBA health records linked to future games (only today's games should have health scores)
    cur.execute("""
        DELETE FROM sports.health_grades_gametime
        WHERE UPPER(sport) = 'NBA'
          AND sports_data_id IN (
              SELECT id FROM sports.data
              WHERE UPPER(sport) = 'NBA'
                AND date::date > CURRENT_DATE
          );
    """)

    return matched, inserted


def get_team_display_name(team_code: str, sport: str = "NFL") -> str:
    sport_upper = (sport or "NFL").upper()
    if sport_upper == "NFL":
        aliases = NFL_TEAM_CODE_TO_NAMES.get(team_code.upper(), [])
        if aliases:
            name = aliases[0].title()
            return name.replace("49Ers", "49ers")
    elif sport_upper == "NBA":
        for name, code in NBA_TEAM_MAP.items():
            if code == team_code.upper() and len(name.split()) >= 2:
                return name.title()
    return team_code.upper()


def format_health_grades_alert(games: list[dict], is_update: bool = False) -> str:
    """
    Builds the Slack alert message for Dr. Chao's health grades.
    Header: 📢 🩺 Dr. Chao has [released|updated] his health grades for games:
    Bulleted list:
      - Gap >= 10: bold only the team with the higher score (*Team*)
      - Gap >= 5: italic only the team with the higher score (_Team_)
      - Gap < 5: normal text
    """
    valid_games = [g for g in games if g.get("away_score") is not None and g.get("home_score") is not None]
    if not valid_games:
        return ""

    action_word = "updated" if is_update else "released"
    lines = [f"📢 🩺 Dr. Chao has {action_word} his health grades for games:"]
    for g in valid_games:
        sport = g.get("sport", "NFL")
        away = get_team_display_name(g["away_team"], sport)
        home = get_team_display_name(g["home_team"], sport)
        a_sc = float(g["away_score"])
        h_sc = float(g["home_score"])
        diff = round(abs(a_sc - h_sc), 1)

        if diff >= 10.0:
            if a_sc > h_sc:
                a_str = f"*{away}* ({a_sc:.1f})"
                h_str = f"{home} ({h_sc:.1f})"
            elif h_sc > a_sc:
                a_str = f"{away} ({a_sc:.1f})"
                h_str = f"*{home}* ({h_sc:.1f})"
            else:
                a_str = f"{away} ({a_sc:.1f})"
                h_str = f"{home} ({h_sc:.1f})"
        elif diff >= 5.0:
            if a_sc > h_sc:
                a_str = f"_{away}_ ({a_sc:.1f})"
                h_str = f"{home} ({h_sc:.1f})"
            elif h_sc > a_sc:
                a_str = f"{away} ({a_sc:.1f})"
                h_str = f"_{home}_ ({h_sc:.1f})"
            else:
                a_str = f"{away} ({a_sc:.1f})"
                h_str = f"{home} ({h_sc:.1f})"
        else:
            a_str = f"{away} ({a_sc:.1f})"
            h_str = f"{home} ({h_sc:.1f})"

        lines.append(f"• {a_str} @ {h_str} - Gap: {diff:.1f}")

    return "\n".join(lines)


def fetch_unalerted_health_grades_from_db(cur, sport: str = "NFL", only_unalerted: bool = True) -> tuple[list[dict], bool]:
    """
    Fetches games from sports.health_grades_gametime that need alerting (alert_sent = FALSE).
    Returns (games, is_update).
    """
    unalerted_filter = "AND (h1.alert_sent = FALSE OR h2.alert_sent = FALSE)" if only_unalerted else ""
    cur.execute(f"""
        SELECT h1.sport, h1.season, h1.season_type, h1.week,
               h1.team as t1, h1.team_overall as s1,
               h2.team as t2, h2.team_overall as s2,
               COALESCE(h1.sic_edge, h2.sic_edge) as sic_edge,
               h1.game_datetime
        FROM sports.health_grades_gametime h1
        JOIN sports.health_grades_gametime h2 
          ON h1.sports_data_id = h2.sports_data_id 
         AND h1.id < h2.id
         AND h1.sport = h2.sport
         AND h1.season = h2.season
         AND h1.season_type = h2.season_type
         AND h1.week = h2.week
        WHERE UPPER(h1.sport) = %s
          AND h1.season = (SELECT MAX(season) FROM sports.health_grades_gametime WHERE UPPER(sport) = %s)
          AND h1.season_type = 1
          AND h1.week = (SELECT MAX(week) FROM sports.health_grades_gametime WHERE UPPER(sport) = %s AND season = (SELECT MAX(season) FROM sports.health_grades_gametime WHERE UPPER(sport) = %s) AND season_type = 1)
          {unalerted_filter}
        ORDER BY h1.game_datetime ASC, h1.id ASC;
    """, (sport.upper(), sport.upper(), sport.upper(), sport.upper()))
    rows = cur.fetchall()
    games = []
    for r in rows:
        games.append({
            "sport": r[0],
            "season": r[1],
            "season_type": r[2],
            "week": r[3],
            "away_team": r[4],
            "away_score": float(r[5]) if r[5] is not None else None,
            "home_team": r[6],
            "home_score": float(r[7]) if r[7] is not None else None,
            "sic_edge": float(r[8]) if r[8] is not None else None,
            "game_datetime": r[9]
        })

    # Check if this is an update vs initial release:
    # If there are already alerted games in this week, then any new unalerted records are updates!
    cur.execute("""
        SELECT COUNT(*) FROM sports.health_grades_gametime
        WHERE UPPER(sport) = %s AND alert_sent = TRUE 
          AND season = (SELECT MAX(season) FROM sports.health_grades_gametime WHERE UPPER(sport) = %s)
          AND season_type = 1
          AND week = (SELECT MAX(week) FROM sports.health_grades_gametime WHERE UPPER(sport) = %s AND season = (SELECT MAX(season) FROM sports.health_grades_gametime WHERE UPPER(sport) = %s) AND season_type = 1);
    """, (sport.upper(), sport.upper(), sport.upper(), sport.upper()))
    already_alerted_count = cur.fetchone()[0]
    is_update = bool(already_alerted_count > 0 and len(games) < 14)

    return games, is_update


def build_health_grades_slack_blocks(msg_text: str, target_channel: str = "sicsports", with_button: bool = False) -> list[dict]:
    """Builds Slack Block Kit blocks containing the message text and optional interactive button."""
    blocks = [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": msg_text[:3000]
            }
        }
    ]
    if with_button:
        val_payload = {
            "action": "send_chao_health_grades",
            "target_channel": target_channel,
        }
        if len(msg_text) < 1850:
            val_payload["message"] = msg_text

        blocks.append({
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {
                        "type": "plain_text",
                        "text": f"🚀 Send to #{target_channel}",
                        "emoji": True
                    },
                    "style": "primary",
                    "action_id": "send_to_sicsports_chao_health",
                    "value": json.dumps(val_payload)
                }
            ]
        })
    return blocks


def send_chao_health_grades_alert(
    games: list[dict],
    channel: str = "sicsports",
    with_button: bool = False,
    target_channel_for_button: str = "sicsports",
    is_update: bool = False,
    cur = None,
) -> bool:
    """
    Sends the formatted Dr. Chao health grades alert to the designated Slack channel via WebClient.
    """
    msg = format_health_grades_alert(games, is_update=is_update)
    if not msg:
        print("[SICScore Alert] No games with valid health scores to alert.")
        return False

    blocks = build_health_grades_slack_blocks(
        msg,
        target_channel=target_channel_for_button,
        with_button=with_button
    ) if with_button else None

    print(f"\n📢 [SICScore Alert] Posting Dr. Chao health grades alert to #{channel} (button={with_button})...")

    try:
        from post_slack import resolve_slack_token, CHANNEL_ID_MAP
        from slack_sdk import WebClient
        args_mock = type('Args', (), {
            'slack_provider': 'pickalerts',
            'update_score_db_openai': False,
            'update_score_db_gemini': False,
            'update_score_db_claude': False
        })()
        token, token_src = resolve_slack_token(args_mock)
        if not token:
            print("[SICScore Alert] Error: Slack token not found.", file=sys.stderr)
            return False

        client = WebClient(token=token)
        clean_channel = channel.lstrip('#')
        resolved_channel = CHANNEL_ID_MAP.get(clean_channel, f"#{clean_channel}")

        post_kwargs = {
            "channel": resolved_channel,
            "text": msg,
        }
        if blocks:
            post_kwargs["blocks"] = blocks

        resp = client.chat_postMessage(**post_kwargs)
        if resp.get("ok"):
            print(f"[SICScore Alert] Successfully posted alert to #{channel} (ts={resp.get('ts')}).")
            if cur:
                try:
                    for g in games:
                        cur.execute("""
                            UPDATE sports.health_grades_gametime
                            SET alert_sent = TRUE
                            WHERE sport = %s AND season = %s AND week = %s AND (team = %s OR team = %s)
                        """, (g.get("sport", "NFL"), g["season"], g["week"], g["away_team"], g["home_team"]))
                except Exception as db_err:
                    print(f"[SICScore Alert] Warning updating alert_sent in DB: {db_err}")
            return True
        else:
            print(f"[SICScore Alert] Slack API returned error: {resp}", file=sys.stderr)
            return False
    except Exception as e:
        print(f"[SICScore Alert] Exception posting to Slack: {e}", file=sys.stderr)
        return False


def check_todays_halftime_schedule(
    cur,
    pause_if_placeholder: bool = True,
    pause_seconds: int = 900,
    max_wait_seconds: int = 3600,
    sleeper=time.sleep,
) -> list[dict]:
    """
    Checks if there are any NFL, CFB, or NBA games today and determines their start times.
    If start time is 00:00:00, pauses for 15 minutes and re-checks as it may be filled out later.
    Calculates the expected halftime window starting 1 hour after kickoff/tipoff.
    """
    total_waited = 0

    while True:
        cur.execute("""
            SELECT d.id, d.sport, d.away_team, d.home_team, d.date, d.status,
                   EXISTS (
                       SELECT 1 FROM sports_gameanalysissnapshot s
                       WHERE s.sports_data_id = d.id AND s.second_half_deep_think_text IS NOT NULL
                   ) AS has_deep_think
            FROM sports.data d
            WHERE UPPER(d.sport) IN ('NFL', 'CFB', 'NBA')
              AND d.date::date = CURRENT_DATE
            ORDER BY d.date ASC, d.id ASC;
        """)
        rows = cur.fetchall()

        games = []
        has_placeholder = False
        for gid, sport, away, home, gdate, status, has_dt in rows:
            is_placeholder = False
            if gdate and hasattr(gdate, "hour"):
                if gdate.hour == 0 and gdate.minute == 0 and gdate.second == 0:
                    is_placeholder = True
                    has_placeholder = True

            poll_start = (gdate + datetime.timedelta(hours=1.0)) if gdate else None
            poll_end = (gdate + datetime.timedelta(hours=3.5)) if gdate else None
            in_window = False
            if poll_start and poll_end and not is_placeholder:
                if gdate.tzinfo is not None:
                    now_comp = datetime.datetime.now(gdate.tzinfo)
                else:
                    now_comp = datetime.datetime.now()
                in_window = (poll_start <= now_comp <= poll_end)

            games.append({
                "id": gid,
                "sport": sport.upper(),
                "away_team": away,
                "home_team": home,
                "date": gdate,
                "status": (status or "").lower(),
                "has_deep_think": bool(has_dt),
                "is_placeholder": is_placeholder,
                "poll_start": poll_start,
                "poll_end": poll_end,
                "in_window": in_window,
            })

        if not games or not has_placeholder or not pause_if_placeholder:
            return games

        if total_waited >= max_wait_seconds:
            print(f"[Halftime Schedule] Waited {total_waited // 60}m for 00:00:00 start times to populate; proceeding.")
            return games

        print(f"[Halftime Schedule] Found games today with placeholder 00:00:00 start time. Pausing {pause_seconds // 60}m for update_start_times...")
        sleeper(pause_seconds)
        total_waited += pause_seconds


def poll_halftime_deep_think_if_active(cur, dry_run: bool = None, poll_interval: int = 30) -> int:
    """
    Checks today's NFL/CFB/NBA games and if any are in their 1-hour post-kickoff window,
    triggers second-half Deep Think analysis.
    Google Deep Think browser automation is disabled by default unless ENABLE_GOOGLE_DEEP_THINK=1 is set.
    """
    deep_think_env = os.getenv("ENABLE_GOOGLE_DEEP_THINK", "0").strip().lower()
    if deep_think_env not in ("1", "true", "yes"):
        return 0

    if dry_run is None:
        dry_run = False

    games = check_todays_halftime_schedule(cur, pause_if_placeholder=False)
    in_window_games = [
        g for g in games
        if g.get("in_window") and not g.get("has_deep_think") and g.get("status") != "final"
    ]
    if not in_window_games:
        return 0

    mode_label = " [DRY RUN]" if dry_run else " [LIVE]"
    print(f"\n⚡ [Halftime Deep Think{mode_label}] Found {len(in_window_games)} game(s) in active halftime window:")
    for g in in_window_games:
        print(f"  • [{g['sport']}] {g['away_team']} @ {g['home_team']} (Status: {g['status']})")

    try:
        django_dir = REPO_DIR / "django"
        if str(django_dir) not in sys.path:
            sys.path.insert(0, str(django_dir))
        if str(REPO_DIR) not in sys.path:
            sys.path.insert(0, str(REPO_DIR))
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")
        import django
        django.setup()
        from sports.second_half_deep_think import run_once
        return run_once(dry_run=dry_run)
    except Exception as e:
        print(f"[Halftime Deep Think] Error executing deep think run: {e}", file=sys.stderr)
        return 1


def poll_halftime_live_handicap_if_active(
    cur,
    dry_run: bool = False,
    model: str = "claude_fable",
    channel: str = "betsy-live",
) -> int:
    """
    Checks active NFL/CFB/NBA games currently at halftime, triggers automatic live in-play
    handicap using the configured model (default: claude_fable), and posts to #betsy-live.
    """
    try:
        django_dir = REPO_DIR / "django"
        if str(django_dir) not in sys.path:
            sys.path.insert(0, str(django_dir))
        if str(REPO_DIR) not in sys.path:
            sys.path.insert(0, str(REPO_DIR))
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")
        import django
        django.setup()
        from sports.halftime_live_monitor import check_and_run_halftime_live_handicap
        res = check_and_run_halftime_live_handicap(dry_run=dry_run, model=model, channel=channel)
        return len(res) if isinstance(res, list) else 0
    except Exception as e:
        print(f"[Halftime Live In-Play] Error executing live handicap: {e}", file=sys.stderr)
        return 1


def main():
    parser = argparse.ArgumentParser(description="Targeted SICScore Gametime Health Grades Updater & Halftime Monitor for run_all.")
    parser.add_argument("--force", action="store_true", help="Force scrape without checking existing links.")
    parser.add_argument("--halftime-only", action="store_true", help="Only run halftime schedule & deep-think check.")
    parser.add_argument("--watch-halftime", action="store_true", help="Continuously poll halftime windows for today's NFL/CFB/NBA games.")
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", default=None, help="Force dry run for halftime handicaps.")
    parser.add_argument("--live", dest="dry_run", action="store_false", help="Force live execution for halftime handicaps.")
    parser.add_argument("--live-in-play", action="store_true", help="Run live in-play halftime handicap (NFL/CFB/NBA) instead of Deep Think.")
    parser.add_argument("--model", default="claude_fable", help="Model to use for live in-play halftime handicaps (default: claude_fable).")
    parser.add_argument("--deep-think", action="store_true", help="Explicitly enable Google Deep Think browser automation check.")
    parser.add_argument("--send-alert", action="store_true", help="Send Dr. Chao health grades alert to Slack.")
    parser.add_argument("--channel", default="sicsports", help="Channel to send alert to (default: sicsports).")
    parser.add_argument("--with-button", action="store_true", help="Include 'Send to #sicsports' interactive button.")
    parser.add_argument("--no-button", action="store_true", help="Do not include interactive button.")
    parser.add_argument("--preview", action="store_true", help="Send preview alert to #betsy-knn.")
    args = parser.parse_args()

    load_dotenv()

    deep_think_env = os.getenv("ENABLE_GOOGLE_DEEP_THINK", "0").strip().lower()
    is_live = deep_think_env in ("1", "true", "yes")
    dry_run = (not is_live) if args.dry_run is None else args.dry_run

    enable_live_in_play = (
        args.live_in_play
        or os.getenv("ENABLE_HALFTIME_LIVE_HANDICAP", "0") in ("1", "true", "yes")
        or os.getenv("HALFTIME_MODE", "").strip().lower() in ("live_in_play", "in_play", "live")
    )
    
    import psycopg2
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    if args.watch_halftime:
        mode_str = "DRY RUN" if dry_run else "LIVE"
        watcher_type = f"Live In-Play ({args.model})" if enable_live_in_play else "Halftime Deep Think"
        print(f"🏈 Starting continuous {watcher_type} schedule watcher ({mode_str})...")
        django_dir = REPO_DIR / "django"
        if str(django_dir) not in sys.path:
            sys.path.insert(0, str(django_dir))
        if str(REPO_DIR) not in sys.path:
            sys.path.insert(0, str(REPO_DIR))
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")
        import django
        django.setup()
        from sports.second_half_deep_think import run_halftime_scheduler
        ret = run_halftime_scheduler(
            dry_run=dry_run,
            use_live_in_play=enable_live_in_play,
            model=args.model,
        )
        conn.close()
        return ret

    if args.halftime_only:
        if enable_live_in_play:
            ret = poll_halftime_live_handicap_if_active(cur, dry_run=dry_run, model=args.model)
        else:
            ret = poll_halftime_deep_think_if_active(cur, dry_run=dry_run)
        conn.close()
        return ret

    # Halftime checks (only run if explicitly requested or configured)
    if enable_live_in_play:
        poll_halftime_live_handicap_if_active(cur, dry_run=dry_run, model=args.model)
    elif args.deep_think or os.getenv("ENABLE_GOOGLE_DEEP_THINK", "0") in ("1", "true", "yes"):
        poll_halftime_deep_think_if_active(cur, dry_run=dry_run)

    nfl_needs, nfl_weeks, nba_needs, nba_dates = check_qualifying_games(cur, force_all=args.force)

    # If --send-alert or --preview is explicitly requested, ensure we fetch the current week
    if (args.send_alert or args.preview) and not nfl_needs and not nba_needs:
        today = datetime.date.today()
        s, w, st = get_nfl_season_and_week(today)
        nfl_needs = True
        nfl_weeks = [(s, w, st)]

    if not nfl_needs and not nba_needs:
        print("⚡ [SICScore Gametime Monitor] No upcoming NFL/NBA games requiring health updates (all linked & outside 12h kickoff window).")
        conn.close()
        return

    print("=" * 80)
    print("🏥 SICScore NFL/NBA Gametime Health Updater")
    print(f"Time: {datetime.datetime.now().strftime('%Y-%m-%d %I:%M:%S %p')}")
    if nfl_needs:
        print(f"🏈 NFL Weeks to Scrape: {nfl_weeks} (Next 8 days / <12h kickoff)")
    if nba_needs:
        print(f"🏀 NBA Dates to Scrape: {nba_dates} (TODAY ONLY / <12h tipoff)")
    print("=" * 80)

    session = get_session()
    all_mined = []

    # 1. Scrape NFL
    if nfl_needs:
        for season, week, stype in nfl_weeks:
            print(f"Scraping NFL Season {season} Week {week} (type {stype})...")
            games = scrape_nfl_matchups(session, season, week, season_type=stype)
            print(f"  ↳ Found {len(games)} games.")
            all_mined.extend(games)
            time.sleep(0.2)

    # 2. Scrape NBA (TODAY ONLY)
    if nba_needs:
        for d_str in nba_dates:
            print(f"Scraping NBA Health for Today: {d_str}...")
            games = get_todays_nba_games_with_health(cur, session, d_str)
            print(f"  ↳ Prepared {len(games)} NBA game health records for today.")
            all_mined.extend(games)
            time.sleep(0.2)

    if all_mined:
        matched, inserted = upsert_games_db(cur, all_mined)
        print(f"✅ Upsert Complete: {matched} games matched to sports.data, {inserted} team health grade records updated.")

    # Check if an alert should be sent:
    # 1. args.send_alert or args.preview is specified
    # 2. OR there are unalerted records in sports.health_grades_gametime (newly discovered or score updated)
    cur.execute("""
        SELECT COUNT(*) FROM sports.health_grades_gametime
        WHERE alert_sent = FALSE AND team_overall IS NOT NULL
    """)
    unalerted_count = cur.fetchone()[0]

    should_alert = args.send_alert or args.preview or (unalerted_count > 0)
    if should_alert:
        only_unalerted = not (args.send_alert or args.preview)
        alert_games, is_update = fetch_unalerted_health_grades_from_db(cur, sport="NFL", only_unalerted=only_unalerted)

        if alert_games:
            # Dr. Chao alerts go directly to #sicsports without interactive button by default
            target_channel = "betsy-knn" if args.preview else (args.channel or "sicsports")
            include_button = args.with_button and not args.no_button

            send_chao_health_grades_alert(
                alert_games,
                channel=target_channel,
                with_button=include_button,
                target_channel_for_button="sicsports",
                is_update=is_update,
                cur=cur
            )
        else:
            print("⚡ [SICScore Alert] All health scores up to date and alerted (no new games or score updates).")
    else:
        print("⚡ [SICScore Alert] All health scores up to date and alerted (no new games or score updates).")

    conn.close()


if __name__ == "__main__":
    main()

