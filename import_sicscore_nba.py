#!/usr/bin/env python3
"""
SICScore NBA Health Grades Data Miner & Importer
================================================
Mines NBA team matchup health scores from sicscore.com via direct HTTP API calls,
saves to CSV, and imports into PostgreSQL (sports.health_grades) matching sports_data_id.
"""

import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from bs4 import BeautifulSoup
from curl_cffi import requests
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent
COOKIES_FILE = REPO_DIR / "sicscore_cookies.json"

NBA_TEAM_MAP = {
    "hawks": "ATL", "celtics": "BOS", "nets": "BKN", "hornets": "CHA",
    "bulls": "CHI", "cavaliers": "CLE", "mavericks": "DAL", "nuggets": "DEN",
    "pistons": "DET", "warriors": "GSW", "rockets": "HOU", "pacers": "IND",
    "clippers": "LAC", "lakers": "LAL", "grizzlies": "MEM", "heat": "MIA",
    "bucks": "MIL", "timberwolves": "MIN", "pelicans": "NOP", "knicks": "NYK",
    "thunder": "OKC", "magic": "ORL", "76ers": "PHI", "suns": "PHX",
    "trail blazers": "POR", "blazers": "POR", "kings": "SAC", "spurs": "SAS",
    "raptors": "TOR", "jazz": "UTA", "wizards": "WAS"
}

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
            
    session.cookies.set("league", "nba", domain="sicscore.com")
    return session


def fetch_nba_date(session, date_str: str, season: str = "2025", retries: int = 3) -> list[dict]:
    """Fetches and parses NBA game cards for a specific date."""
    url = f"https://sicscore.com/dashboard/game-views?season={season}&date={date_str}&timezone=America%2FNew_York"
    
    for attempt in range(retries):
        try:
            r = session.get(url, timeout=15)
            if r.status_code == 401 or r.status_code == 403 or "login" in r.url:
                print(f"⚠️ [{date_str}] Authentication expired or login required.", file=sys.stderr)
                return []
            if r.status_code != 200:
                print(f"⚠️ [{date_str}] HTTP {r.status_code}", file=sys.stderr)
                return []
                
            soup = BeautifulSoup(r.text, "html.parser")
            tables = soup.find_all("table")
            
            games = []
            for t in tables:
                rows = t.find_all("tr")
                if len(rows) < 3:
                    continue
                away_cols = [c.get_text(strip=True) for c in rows[1].find_all(["th", "td"])]
                home_cols = [c.get_text(strip=True) for c in rows[2].find_all(["th", "td"])]
                
                if len(away_cols) < 3 or len(home_cols) < 3:
                    continue
                    
                away_raw = away_cols[0].replace("(", "").replace(")", "").strip()
                away_edge = away_cols[1].strip() if len(away_cols) > 1 else ""
                away_score = None
                if len(away_cols) > 2 and away_cols[2] and away_cols[2] not in ('-', 'N/A'):
                    try:
                        away_score = float(away_cols[2])
                    except ValueError:
                        pass
                        
                away_spread = away_cols[3] if len(away_cols) > 3 else ""
                away_ml = away_cols[4] if len(away_cols) > 4 else ""
                
                home_raw = home_cols[0].replace("(", "").replace(")", "").strip()
                home_edge = home_cols[1].strip() if len(home_cols) > 1 else ""
                home_score = None
                if len(home_cols) > 2 and home_cols[2] and home_cols[2] not in ('-', 'N/A'):
                    try:
                        home_score = float(home_cols[2])
                    except ValueError:
                        pass
                        
                home_spread = home_cols[3] if len(home_cols) > 3 else ""
                home_ml = home_cols[4] if len(home_cols) > 4 else ""
                ou_total = home_cols[5] if len(home_cols) > 5 else ""
                
                away_abbr = NBA_TEAM_MAP.get(away_raw.lower(), away_raw.upper()[:3])
                home_abbr = NBA_TEAM_MAP.get(home_raw.lower(), home_raw.upper()[:3])
                
                games.append({
                    "date": date_str,
                    "season": int(season),
                    "away_team_raw": away_raw,
                    "away_team": away_abbr,
                    "away_score": away_score,
                    "away_edge": away_edge,
                    "away_spread": away_spread,
                    "away_ml": away_ml,
                    "home_team_raw": home_raw,
                    "home_team": home_abbr,
                    "home_score": home_score,
                    "home_edge": home_edge,
                    "home_spread": home_spread,
                    "home_ml": home_ml,
                    "over_under": ou_total,
                })
                
            return games
        except Exception as e:
            if attempt == retries - 1:
                print(f"❌ Error fetching {date_str}: {e}", file=sys.stderr)
            time.sleep(1)
            
    return []


def match_and_import_db(db_cur, games: list[dict]):
    """Matches games to sports.data and upserts into sports.health_grades."""
    inserted = 0
    matched = 0
    
    upsert_sql = """
        INSERT INTO sports.health_grades (
            sports_data_id, season, week, team, team_overall, created_at, modified_at
        ) VALUES (
            %(sports_data_id)s, %(season)s, %(week)s, %(team)s, %(team_overall)s, NOW(), NOW()
        )
        ON CONFLICT (season, week, team) DO UPDATE SET
            sports_data_id = EXCLUDED.sports_data_id,
            team_overall = EXCLUDED.team_overall,
            modified_at = NOW();
    """
    
    for g in games:
        d_str = g["date"]
        away_raw = g["away_team_raw"]
        home_raw = g["home_team_raw"]
        away_abbr = g["away_team"]
        home_abbr = g["home_team"]
        season = g["season"]
        week_int = int(d_str.replace("-", "")) # e.g. 20250202
        
        # Match game in sports.data
        match_query = """
            SELECT id, away_team, home_team
            FROM sports.data
            WHERE sport ILIKE '%%NBA%%'
              AND date::date = %s::date
              AND (
                  away_team ILIKE %s OR away_team ILIKE %s OR
                  home_team ILIKE %s OR home_team ILIKE %s
              )
            LIMIT 1;
        """
        db_cur.execute(match_query, (
            d_str,
            f"%{away_raw}%", f"%{away_abbr}%",
            f"%{home_raw}%", f"%{home_abbr}%"
        ))
        row = db_cur.fetchone()
        sports_data_id = row[0] if row else None
        
        if sports_data_id:
            matched += 1
            g["sports_data_id"] = sports_data_id
            
        # Insert Away Team Health Grade if score exists
        if g["away_score"] is not None:
            db_cur.execute(upsert_sql, {
                "sports_data_id": sports_data_id,
                "season": season,
                "week": week_int,
                "team": away_abbr,
                "team_overall": g["away_score"]
            })
            inserted += 1
            
        # Insert Home Team Health Grade if score exists
        if g["home_score"] is not None:
            db_cur.execute(upsert_sql, {
                "sports_data_id": sports_data_id,
                "season": season,
                "week": week_int,
                "team": home_abbr,
                "team_overall": g["home_score"]
            })
            inserted += 1
            
    return matched, inserted


def main():
    parser = argparse.ArgumentParser(description="Mine NBA SIC health scores and import into PostgreSQL & CSV.")
    parser.add_argument("--date", default="", help="Single date to scrape (YYYY-MM-DD)")
    parser.add_argument("--start-date", default="2025-02-01", help="Start date (YYYY-MM-DD, default: 2025-02-01)")
    parser.add_argument("--end-date", default="2025-02-28", help="End date (YYYY-MM-DD, default: 2025-02-28)")
    parser.add_argument("--season", default="2025", help="Season year (default: 2025)")
    parser.add_argument("--import-db", action="store_true", help="Import matched games into PostgreSQL sports.health_grades")
    parser.add_argument("--out-csv", default="", help="CSV file to save mined games (default: sicscore_nba_<season>.csv)")
    parser.add_argument("--delay", type=float, default=0.2, help="Delay in seconds between requests (default: 0.2)")
    args = parser.parse_args()

    out_csv_file = args.out_csv or f"sicscore_nba_{args.season}.csv"

    load_dotenv()
    
    if args.date:
        dates = [args.date]
    else:
        d_start = datetime.strptime(args.start_date, "%Y-%m-%d")
        d_end = datetime.strptime(args.end_date, "%Y-%m-%d")
        dates = []
        curr = d_start
        while curr <= d_end:
            dates.append(curr.strftime("%Y-%m-%d"))
            curr += timedelta(days=1)
            
    print("=" * 70)
    print("🏀 SICScore NBA Health Grades Data Miner")
    print(f"Season:       {args.season}")
    print(f"Date Range:   {dates[0]} -> {dates[-1]} ({len(dates)} days)")
    print(f"Database:     {'PostgreSQL (sports.health_grades)' if args.import_db else 'CSV only'}")
    print(f"Output CSV:   {out_csv_file}")
    print("=" * 70 + "\n")

    db_conn = None
    db_cur = None
    if args.import_db:
        try:
            import psycopg2
            from importers.import_pikkit_raw_json import DB_DSN
            db_conn = psycopg2.connect(DB_DSN)
            db_conn.autocommit = True
            db_cur = db_conn.cursor()
            print("🗄️  Connected to PostgreSQL database.\n")
        except Exception as e:
            print(f"Warning: Could not connect to database: {e}", file=sys.stderr)

    session = get_session()
    all_games = []
    total_matched_db = 0
    total_inserted_db = 0

    for idx, d_str in enumerate(dates, 1):
        games = fetch_nba_date(session, d_str, season=args.season)
        if games:
            scores_found = sum(1 for g in games if g["away_score"] is not None or g["home_score"] is not None)
            print(f"[{idx}/{len(dates)}] {d_str}: Found {len(games)} games ({scores_found} with health scores)")
            for g in games:
                print(f"   ↳ 🏀 {g['away_team_raw']} ({g['away_score']}) @ {g['home_team_raw']} ({g['home_score']}) | Spread: {g['away_spread']}/{g['home_spread']} | O/U: {g['over_under']}")
                
            if db_cur and games:
                matched, inserted = match_and_import_db(db_cur, games)
                total_matched_db += matched
                total_inserted_db += inserted
                
            all_games.extend(games)
        else:
            print(f"[{idx}/{len(dates)}] {d_str}: No games found.")
            
        if args.delay > 0:
            time.sleep(args.delay)

    if db_conn:
        db_conn.close()

    # Save to CSV
    if all_games:
        csv_path = REPO_DIR / out_csv_file
        fieldnames = [
            "date", "season", "away_team_raw", "away_team", "away_score", "away_edge", "away_spread", "away_ml",
            "home_team_raw", "home_team", "home_score", "home_edge", "home_spread", "home_ml", "over_under", "sports_data_id"
        ]
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(all_games)
        print(f"\n📁 Saved {len(all_games)} games to {csv_path}")

    print("\n" + "=" * 50)
    print("Mining Summary:")
    print(f"  Days Scanned:       {len(dates)}")
    print(f"  Total Games:        {len(all_games)}")
    if args.import_db:
        print(f"  DB Games Matched:   {total_matched_db}")
        print(f"  DB Rows Upserted:   {total_inserted_db}")
    print("=" * 50)


if __name__ == "__main__":
    main()
