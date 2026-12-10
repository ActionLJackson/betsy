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
SICScore NFL Health Grades Data Miner & Comparator (Match-Ups Endpoint)
======================================================================
Mines 2025 NFL gametime team matchup health scores from:
  https://sicscore.com/dashboard/match-ups?tab=game-matchups&season={season}&week={week}&season_type={season_type}
Extracts overall team health, offense/defense, rush/pass unit matchups, odds, and SIC edge.
Matches games against PostgreSQL sports.data, exports to CSV, imports into sports.health_grades_gametime,
and runs comparative analytics against baseline Tuesday health grades in sports.health_grades.
"""

import argparse
import csv
import datetime
import json
import os
import re
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(line_buffering=True)

from bs4 import BeautifulSoup
from curl_cffi import requests
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent
COOKIES_FILE = REPO_DIR / "sicscore_cookies.json"
DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

TEAM_CODE_TO_NAMES = {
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

NAME_TO_TEAM_CODE = {}
for code, aliases in TEAM_CODE_TO_NAMES.items():
    NAME_TO_TEAM_CODE[code.lower()] = code
    for a in aliases:
        NAME_TO_TEAM_CODE[a.lower()] = code

SEASON_KICKOFF_TUESDAYS = {
    2021: datetime.date(2021, 9, 7),
    2022: datetime.date(2022, 9, 6),
    2023: datetime.date(2023, 9, 5),
    2024: datetime.date(2024, 9, 3),
    2025: datetime.date(2025, 9, 2),
    2026: datetime.date(2026, 9, 8),
}


def normalize_nfl_team(name: str) -> str:
    if not name:
        return ''
    cleaned = re.sub(r'[\(\)]', '', name).strip().lower()
    if cleaned.upper() in TEAM_CODE_TO_NAMES:
        return cleaned.upper()
    for alias, code in NAME_TO_TEAM_CODE.items():
        if alias in cleaned or cleaned in alias:
            return code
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
            
    session.cookies.set("league", "nfl", domain="sicscore.com")
    return session


def to_float_or_none(val):
    if val is None or str(val).strip() in ('', '-', 'N/A', 'None'):
        return None
    try:
        return float(str(val).replace('+', '').strip())
    except ValueError:
        return None


def fetch_nfl_matchups_week(session, season: int, week: int, season_type: int = 1, retries: int = 3) -> list[dict]:
    """
    Fetches and parses NFL game cards from the lighter match-ups endpoint:
    https://sicscore.com/dashboard/match-ups?tab=game-matchups&season={season}&week={week}&season_type={season_type}
    """
    url = f"https://sicscore.com/dashboard/match-ups?tab=game-matchups&season={season}&week={week}&season_type={season_type}"
    
    for attempt in range(retries):
        try:
            r = session.get(url, timeout=15)
            if r.status_code != 200:
                print(f"⚠️ [Week {week} (type {season_type})] HTTP {r.status_code}", file=sys.stderr)
                return []
                
            soup = BeautifulSoup(r.text, "html.parser")
            tables = soup.find_all("table")
            
            games = []
            
            # Match-ups structure has 4 tables per game:
            # Table 1 (Team/Off/Def), Table 2 (Run/Pass), Table 3 (Odds), Table 4 (Full Consolidated)
            # If 4 tables per game exist, we iterate by 4; otherwise fallback to single tables
            step = 4 if len(tables) >= 4 else 1
            
            for idx in range(0, len(tables), step):
                # Prefer consolidated table (idx + 3) if available, else primary table (idx)
                target_table = tables[idx + 3] if (step == 4 and idx + 3 < len(tables)) else tables[idx]
                
                # Extract Gametime datetime string from card header
                card_parent = target_table.find_parent("div")
                while card_parent and not card_parent.find(string=re.compile(r"Gametime:|AM|PM|vs")):
                    if card_parent.parent:
                        card_parent = card_parent.parent
                    else:
                        break

                game_dt_str = ""
                if card_parent:
                    dt_match = re.search(r"Gametime:\s*([A-Za-z]+,\s+[A-Za-z]+\s+\d+,\s+\d+:\d+\s*[AP]M)", card_parent.get_text())
                    if dt_match:
                        game_dt_str = dt_match.group(1).strip()
                    else:
                        time_match = re.search(r"([A-Za-z]+,\s+[A-Za-z]+\s+\d+).*?(\d+:\d+\s*[AP]M)", card_parent.get_text())
                        if time_match:
                            game_dt_str = f"{time_match.group(1)} {time_match.group(2)}".strip()

                rows = target_table.find_all("tr")
                if len(rows) < 3:
                    continue

                headers = [c.get_text(strip=True) for c in rows[0].find_all(["th", "td"])]
                away_cols = [c.get_text(strip=True) for c in rows[1].find_all(["th", "td"])]
                home_cols = [c.get_text(strip=True) for c in rows[2].find_all(["th", "td"])]
                
                # Remove empty spacers created by Mantine visual dividers
                # Consolidated Table columns: Teams, SIC Edge, Team SIC Score, Offense, Defense, Off. Run, Def. Run, Off. Pass, Def. Pass, Spread, Moneyline, Total
                a_clean = [c for c in away_cols]
                h_clean = [c for c in home_cols]
                
                away_raw = a_clean[0] if len(a_clean) > 0 else ""
                home_raw = h_clean[0] if len(h_clean) > 0 else ""
                
                away_abbr = normalize_nfl_team(away_raw)
                home_abbr = normalize_nfl_team(home_raw)
                
                # Extract values from consolidated table
                if len(a_clean) >= 12 and len(h_clean) >= 12:
                    away_edge = a_clean[1]
                    home_edge = h_clean[1]
                    
                    away_score = to_float_or_none(a_clean[2])
                    home_score = to_float_or_none(h_clean[2])
                    
                    away_off = to_float_or_none(a_clean[3])
                    home_off = to_float_or_none(h_clean[3])
                    
                    # Columns might have '' in place 4 or 5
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
                    # Fallback for simple table format
                    away_edge = a_clean[1] if len(a_clean) > 1 else ""
                    home_edge = h_clean[1] if len(h_clean) > 1 else ""
                    away_score = to_float_or_none(a_clean[2] if len(a_clean) > 2 else None)
                    home_score = to_float_or_none(h_clean[2] if len(h_clean) > 2 else None)
                    away_off = to_float_or_none(a_clean[3] if len(a_clean) > 3 else None)
                    home_off = to_float_or_none(h_clean[3] if len(h_clean) > 3 else None)
                    away_def = to_float_or_none(a_clean[4] if len(a_clean) > 4 else None)
                    home_def = to_float_or_none(h_clean[4] if len(h_clean) > 4 else None)
                    away_off_run = None
                    home_off_run = None
                    away_def_run = None
                    home_def_run = None
                    away_off_pass = None
                    home_off_pass = None
                    away_def_pass = None
                    home_def_pass = None
                    away_spread = ""
                    home_spread = ""
                    away_ml = ""
                    home_ml = ""
                    over_under = ""

                sic_edge_val = None
                if away_edge and away_edge not in ('-', ''):
                    sic_edge_val = to_float_or_none(away_edge)
                elif home_edge and home_edge not in ('-', ''):
                    sic_edge_val = to_float_or_none(home_edge)

                games.append({
                    "season": season,
                    "season_type": season_type,
                    "season_type_desc": "Regular Season" if season_type == 1 else "Postseason",
                    "week": week,
                    "game_datetime": game_dt_str,
                    "away_team_raw": away_raw,
                    "away_team": away_abbr,
                    "away_score": away_score,
                    "away_offense": away_off,
                    "away_defense": away_def,
                    "away_off_run": away_off_run,
                    "away_def_run": away_def_run,
                    "away_off_pass": away_off_pass,
                    "away_def_pass": away_def_pass,
                    "away_edge": away_edge,
                    "away_spread": away_spread,
                    "away_ml": away_ml,
                    "home_team_raw": home_raw,
                    "home_team": home_abbr,
                    "home_score": home_score,
                    "home_offense": home_off,
                    "home_defense": home_def,
                    "home_off_run": home_off_run,
                    "home_def_run": home_def_run,
                    "home_off_pass": home_off_pass,
                    "home_def_pass": home_def_pass,
                    "home_edge": home_edge,
                    "home_spread": home_spread,
                    "home_ml": home_ml,
                    "over_under": over_under,
                    "sic_edge": sic_edge_val,
                    "sports_data_id": None
                })
                
            return games
        except Exception as e:
            if attempt == retries - 1:
                print(f"❌ Error fetching week {week} (type {season_type}): {e}", file=sys.stderr)
            time.sleep(1)
            
    return []


def get_week_date_window(season: int, week: int, season_type: int = 1):
    kickoff_tue = SEASON_KICKOFF_TUESDAYS.get(season)
    if not kickoff_tue:
        kickoff_tue = datetime.date(season, 9, 2)

    if season_type == 1:
        w_start = kickoff_tue + datetime.timedelta(days=(week - 1) * 7)
        w_end = w_start + datetime.timedelta(days=7)
    else:
        # Postseason: Week 1 (Wild Card) starts after Reg Week 18
        post_start = kickoff_tue + datetime.timedelta(days=18 * 7)
        w_start = post_start + datetime.timedelta(days=(week - 1) * 7)
        w_end = w_start + datetime.timedelta(days=7)
    return w_start, w_end


def find_matching_game(cur, season: int, week: int, season_type: int, away_abbr: str, home_abbr: str) -> int | None:
    w_start, w_end = get_week_date_window(season, week, season_type)
    
    cur.execute("""
        SELECT id, away_team, home_team, date
        FROM sports.data
        WHERE UPPER(sport) = 'NFL'
          AND date::date >= %s - INTERVAL '3 days'
          AND date::date <= %s + INTERVAL '3 days'
        ORDER BY date ASC;
    """, (w_start, w_end))
    games = cur.fetchall()

    away_patterns = TEAM_CODE_TO_NAMES.get(away_abbr, [away_abbr.lower()])
    home_patterns = TEAM_CODE_TO_NAMES.get(home_abbr, [home_abbr.lower()])

    for gid, db_away, db_home, gdate in games:
        db_away_clean = (db_away or '').lower()
        db_home_clean = (db_home or '').lower()
        
        away_match = any(p in db_away_clean for p in away_patterns)
        home_match = any(p in db_home_clean for p in home_patterns)
        
        if away_match and home_match:
            return gid
            
    # Fallback to single team match
    for gid, db_away, db_home, gdate in games:
        db_away_clean = (db_away or '').lower()
        db_home_clean = (db_home or '').lower()
        if any(p in db_away_clean for p in away_patterns) or any(p in db_home_clean for p in home_patterns):
            return gid

    return None


def ensure_gametime_table(cur):
    """Creates/alters cloned sports.health_grades_gametime table."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sports.health_grades_gametime (
            id SERIAL PRIMARY KEY,
            sports_data_id INTEGER REFERENCES sports.data(id) ON DELETE SET NULL,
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
            CONSTRAINT uq_health_grades_gametime UNIQUE (season, season_type, week, team)
        );

        CREATE INDEX IF NOT EXISTS idx_hg_gt_sports_data_id ON sports.health_grades_gametime (sports_data_id);
        CREATE INDEX IF NOT EXISTS idx_hg_gt_season_week ON sports.health_grades_gametime (season, season_type, week);
        CREATE INDEX IF NOT EXISTS idx_hg_gt_team ON sports.health_grades_gametime (team);
    """)


def match_and_import_db(db_cur, games: list[dict]):
    """Matches games to sports.data and upserts into sports.health_grades_gametime."""
    ensure_gametime_table(db_cur)
    
    matched = 0
    inserted = 0
    
    upsert_sql = """
        INSERT INTO sports.health_grades_gametime (
            sports_data_id, season, season_type, week, team, team_overall, offense, defense,
            run_offense, pass_offense, run_defense, pass_defense,
            sic_edge, spread, moneyline, over_under, game_datetime, created_at, modified_at
        ) VALUES (
            %(sports_data_id)s, %(season)s, %(season_type)s, %(week)s, %(team)s, %(team_overall)s,
            %(offense)s, %(defense)s, %(run_offense)s, %(pass_offense)s, %(run_defense)s, %(pass_defense)s,
            %(sic_edge)s, %(spread)s, %(moneyline)s, %(over_under)s,
            %(game_datetime)s, NOW(), NOW()
        )
        ON CONFLICT (season, season_type, week, team) DO UPDATE SET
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
            modified_at = NOW();
    """
    
    for g in games:
        gid = find_matching_game(
            db_cur, g["season"], g["week"], g["season_type"], g["away_team"], g["home_team"]
        )
        g["sports_data_id"] = gid
        if gid:
            matched += 1
            
        # Insert Away Team
        if g["away_score"] is not None:
            db_cur.execute(upsert_sql, {
                "sports_data_id": gid,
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

        # Insert Home Team
        if g["home_score"] is not None:
            db_cur.execute(upsert_sql, {
                "sports_data_id": gid,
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
            
    return matched, inserted


def compare_gametime_vs_tuesday(db_cur, season: int = 2025):
    """Compares sports.health_grades_gametime with original sports.health_grades (Tuesday data)."""
    print("\n" + "=" * 80)
    print(f"📊 COMPARATIVE ANALYSIS: 2025 NFL Gametime vs Tuesday Health Grades")
    print("=" * 80)

    db_cur.execute("""
        SELECT 
            gt.week,
            gt.team,
            tue.team_overall AS tuesday_score,
            gt.team_overall AS gametime_score,
            (gt.team_overall - tue.team_overall) AS score_drift,
            gt.offense AS gametime_offense,
            tue.offense AS tuesday_offense,
            gt.defense AS gametime_defense,
            tue.defense AS tuesday_defense,
            d.away_team || ' @ ' || d.home_team AS matchup,
            d.date::date AS game_date
        FROM sports.health_grades_gametime gt
        JOIN sports.health_grades tue 
          ON gt.season = tue.season 
         AND gt.week = tue.week 
         AND gt.team = tue.team
        LEFT JOIN sports.data d ON gt.sports_data_id = d.id
        WHERE gt.season = %s AND gt.season_type = 1
        ORDER BY ABS(gt.team_overall - tue.team_overall) DESC;
    """, (season,))
    
    comparisons = db_cur.fetchall()
    
    if not comparisons:
        print("⚠️ No overlapping records found between Tuesday and Gametime health grades for season", season)
        return

    print(f"Found {len(comparisons)} overlapping team-weeks for comparison.\n")
    print("--- Top 15 Biggest Health Score Movers from Tuesday -> Gametime ---")
    print(f"{'Week':<5} {'Team':<6} {'Tuesday':<8} {'Gametime':<9} {'Drift':<8} {'Matchup':<32} {'Date'}")
    print("-" * 80)
    
    drift_values = []
    for row in comparisons[:15]:
        wk, team, tue_s, gt_s, drift, gt_off, tue_off, gt_def, tue_def, matchup, gdate = row
        drift_str = f"{drift:+.1f}" if drift is not None else "0.0"
        matchup_str = matchup[:30] if matchup else "N/A"
        date_str = str(gdate) if gdate else ""
        print(f"Wk {wk:<2} {team:<6} {tue_s if tue_s else 0:<8.1f} {gt_s if gt_s else 0:<9.1f} {drift_str:<8} {matchup_str:<32} {date_str}")
        if drift is not None:
            drift_values.append(drift)

    all_drifts = [r[4] for r in comparisons if r[4] is not None]
    if all_drifts:
        import statistics
        abs_drifts = [abs(d) for d in all_drifts]
        print("\n📈 Summary Statistics on Health Score Movement:")
        print(f"   Mean Absolute Drift:   {statistics.mean(abs_drifts):.2f} pts")
        print(f"   Median Absolute Drift: {statistics.median(abs_drifts):.2f} pts")
        print(f"   Max Positive Upgrade:  {max(all_drifts):+.1f} pts")
        print(f"   Max Negative Downgrade:{min(all_drifts):+.1f} pts")
        print(f"   Teams with Drift > 3.0 pts: {sum(1 for d in abs_drifts if d >= 3.0)} / {len(all_drifts)} ({sum(1 for d in abs_drifts if d >= 3.0)/len(all_drifts)*100:.1f}%)")


def main():
    parser = argparse.ArgumentParser(description="Mine 2025 NFL Gametime health grades using dashboard/match-ups.")
    parser.add_argument("--season", type=int, default=2025, help="Season year (default: 2025)")
    parser.add_argument("--start-week", type=int, default=1, help="Start week for regular season (default: 1)")
    parser.add_argument("--end-week", type=int, default=18, help="End week for regular season (default: 18)")
    parser.add_argument("--post-start", type=int, default=1, help="Start week for postseason (default: 1)")
    parser.add_argument("--post-end", type=int, default=4, help="End week for postseason (default: 4)")
    parser.add_argument("--import-db", action="store_true", default=True, help="Import into sports.health_grades_gametime (default: True)")
    parser.add_argument("--compare", action="store_true", default=True, help="Run comparative analysis vs Tuesday data (default: True)")
    parser.add_argument("--out-csv", default="sicscore_nfl_2025_gametime.csv", help="CSV filename to save mined records")
    parser.add_argument("--delay", type=float, default=0.20, help="Delay between HTTP calls in seconds (default: 0.20)")
    args = parser.parse_args()

    load_dotenv()
    session = get_session()
    
    all_games = []
    
    print("=" * 80)
    print("🏈 SICScore NFL Match-Ups Miner & Gametime Comparator (Lightweight Endpoint)")
    print(f"Season:       {args.season}")
    print(f"Endpoint:     https://sicscore.com/dashboard/match-ups?tab=game-matchups")
    print(f"Regular Wks:  Weeks {args.start_week} -> {args.end_week} (season_type=1)")
    print(f"Postseason:   Weeks {args.post_start} -> {args.post_end} (season_type=3)")
    print(f"Output CSV:   {args.out_csv}")
    print(f"Database:     sports.health_grades_gametime")
    print("=" * 80 + "\n")

    # 1. Mine Regular Season Weeks
    print("▶️ [1/2] Mining Regular Season Weeks (dashboard/match-ups)...")
    for wk in range(args.start_week, args.end_week + 1):
        wk_games = fetch_nfl_matchups_week(session, args.season, wk, season_type=1)
        valid_cnt = sum(1 for g in wk_games if g["away_score"] is not None or g["home_score"] is not None)
        print(f"   ↳ Reg Week {wk:2d}: {len(wk_games):2d} matchups found ({valid_cnt} with active health scores)")
        all_games.extend(wk_games)
        time.sleep(args.delay)

    # 2. Mine Postseason Weeks
    print("\n▶️ [2/2] Mining Postseason Weeks (dashboard/match-ups)...")
    for wk in range(args.post_start, args.post_end + 1):
        wk_games = fetch_nfl_matchups_week(session, args.season, wk, season_type=3)
        valid_cnt = sum(1 for g in wk_games if g["away_score"] is not None or g["home_score"] is not None)
        print(f"   ↳ Post Week {wk:2d}: {len(wk_games):2d} matchups found ({valid_cnt} with active health scores)")
        all_games.extend(wk_games)
        time.sleep(args.delay)

    print(f"\nTotal NFL 2025 Matchups Mined: {len(all_games)}")

    # 3. Match & Import to PostgreSQL
    db_conn = None
    db_cur = None
    if args.import_db or args.compare:
        try:
            import psycopg2
            db_conn = psycopg2.connect(DB_DSN)
            db_conn.autocommit = True
            db_cur = db_conn.cursor()
            
            matched, inserted = match_and_import_db(db_cur, all_games)
            print(f"✅ Database Import Complete: {matched}/{len(all_games)} games matched to sports.data, {inserted} team health grade records upserted into sports.health_grades_gametime.")
        except Exception as e:
            print(f"⚠️ DB Error: {e}", file=sys.stderr)

    # 4. Save to CSV
    csv_fields = [
        "season", "season_type", "season_type_desc", "week", "game_datetime",
        "away_team_raw", "away_team", "away_score", "away_offense", "away_defense",
        "away_off_run", "away_def_run", "away_off_pass", "away_def_pass",
        "away_edge", "away_spread", "away_ml",
        "home_team_raw", "home_team", "home_score", "home_offense", "home_defense",
        "home_off_run", "home_def_run", "home_off_pass", "home_def_pass",
        "home_edge", "home_spread", "home_ml",
        "over_under", "sic_edge", "sports_data_id"
    ]
    with open(args.out_csv, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=csv_fields)
        writer.writeheader()
        for g in all_games:
            writer.writerow(g)
    print(f"📁 Saved all {len(all_games)} records to {args.out_csv}")

    # 5. Run Comparison Analysis
    if args.compare and db_cur:
        compare_gametime_vs_tuesday(db_cur, season=args.season)

    if db_conn:
        db_conn.close()


if __name__ == "__main__":
    main()
