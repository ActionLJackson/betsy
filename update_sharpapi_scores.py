#!/usr/bin/env python3
"""
update_sharpapi_scores.py

Fast, official live scores and game status synchronizer powered by SharpAPI
(/api/v1/gamestate/{sport} and /api/v1/events?status=final).
Updates in-progress game clocks, periods, live scores, halftimes, and final results in sports.data.

Usage:
    python update_sharpapi_scores.py [--today] [--only-started] [--date YYYY-MM-DD] [--sport SPORT] [--force] [--dry-run]
"""

import os
import sys
import re
import argparse
import datetime as dt
from zoneinfo import ZoneInfo
import requests
import psycopg2
from dotenv import dotenv_values

API_BASE_URL = "https://api.sharpapi.io/api/v1"
NY_TZ = ZoneInfo("America/New_York")

SPORTS_TO_POLL = ["baseball", "football", "basketball", "tennis", "hockey", "soccer"]

MLB_TEAMS = {
    "Atlanta Braves": "ATL", "Arizona Diamondbacks": "ARI", "Chicago Cubs": "CHC",
    "Cincinnati Reds": "CIN", "San Francisco Giants": "SFO", "Houston Astros": "HOU",
    "St. Louis Cardinals": "STL", "St Louis Cardinals": "STL", "Colorado Rockies": "COL",
    "Kansas City Royals": "KAN", "Los Angeles Angels": "LAA", "Los Angeles Dodgers": "LAD",
    "Miami Marlins": "MIA", "Detroit Tigers": "DET", "New York Yankees": "NYY",
    "Athletics": "OAK", "Oakland Athletics": "OAK", "The Athletics": "OAK", "A's": "OAK",
    "Tampa Bay Rays": "TAM", "Pittsburgh Pirates": "PIT", "Minnesota Twins": "MIN",
    "Toronto Blue Jays": "TOR", "Philadelphia Phillies": "PHI", "Washington Nationals": "WAS",
    "Chicago White Sox": "CWS", "Cleveland Guardians": "CLE", "San Diego Padres": "SDG",
    "Texas Rangers": "TEX", "Boston Red Sox": "BOS", "New York Mets": "NYM",
    "Milwaukee Brewers": "MIL", "Baltimore Orioles": "BAL", "Seattle Mariners": "SEA"
}

LEAGUE_TO_SPORT = {
    "mlb": "MLB",
    "ncaaf": "CFB",
    "cfb": "CFB",
    "nfl": "NFL",
    "wnba": "WNBA",
    "nba": "NBA",
    "nhl": "NHL",
    "cfl": "CFL",
    "kbo": "KBO",
    "npb": "NPB",
    "davis_cup": "TEN",
    "atp": "TEN",
    "wta": "TEN",
    "itf": "TEN",
}


def load_api_key():
    """Load SHARP_API_KEY from environment or .env.local without exposing it."""
    if os.environ.get("SHARP_API_KEY"):
        return os.environ.get("SHARP_API_KEY")

    candidates = [
        "/home/ubuntu/git/betsy/.env.local",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env.local"),
        ".env.local",
        os.path.expanduser("~/.env.local")
    ]
    for p in candidates:
        if os.path.exists(p):
            vals = dotenv_values(p)
            if vals.get("SHARP_API_KEY"):
                return vals.get("SHARP_API_KEY")
    return None


def get_db_connection():
    """Connect to PostgreSQL sports database."""
    dsn_options = [
        "dbname='sports' user='postgres' host='localhost' port='5432'",
        "dbname='sports' user='ubuntu' host='localhost' port='5432'",
        "dbname='sports' user='joe' host='localhost' port='5432'",
        os.environ.get("DATABASE_URL")
    ]
    for dsn in dsn_options:
        if not dsn:
            continue
        try:
            conn = psycopg2.connect(dsn)
            conn.autocommit = True
            return conn
        except Exception:
            continue
    raise RuntimeError("Could not connect to PostgreSQL sports database using standard DSN options.")


def clean_team_name(name):
    """Normalize team names for fuzzy matching."""
    if not name:
        return ""
    name = re.sub(r"^\(\d+\)\s*", "", name)
    name = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s*\(W\)$", "", name, flags=re.IGNORECASE)
    name = name.replace(".", "").replace("-", " ")
    return " ".join(name.split()).strip()


def parse_tennis_name(name):
    """Return set of normalized name variants for tennis player matching."""
    cleaned = clean_team_name(name)
    parts = cleaned.split()
    if not parts:
        return set()
    variants = {cleaned.lower()}
    
    if "," in name:
        p = [x.strip() for x in name.split(",", 1)]
        variants.add(f"{p[1]} {p[0]}".lower())
        variants.add(f"{p[0]} {p[1]}".lower())
        variants.add(p[0].lower())
    
    variants.add(parts[-1].lower())
    if len(parts) >= 2:
        variants.add(f"{parts[0][0]} {parts[-1]}".lower())
        variants.add(f"{parts[0]} {parts[-1]}".lower())
    return variants


def fetch_all_gamestates(api_key, sports=None):
    """Fetch live gamestate objects from /api/v1/gamestate/{sport} across sports."""
    headers = {"X-API-Key": api_key}
    sports_list = sports if sports else SPORTS_TO_POLL
    all_games = {}

    for sp in sports_list:
        try:
            url = f"{API_BASE_URL}/gamestate/{sp.lower()}"
            r = requests.get(url, headers=headers, timeout=12)
            if r.status_code == 200:
                data = r.json().get("data", {}).get(sp.lower(), {})
                all_games.update(data)
            else:
                pass
        except Exception as e:
            print(f"Warning: error fetching gamestate for {sp}: {e}")

    return all_games


def fetch_final_events(api_key, target_date, max_pages=5):
    """Fetch completed games from /api/v1/events?date={target_date}&status=final."""
    headers = {"X-API-Key": api_key}
    final_events = []
    offset = 0
    pages = 0

    while pages < max_pages:
        pages += 1
        params = {"date": target_date, "status": "final", "limit": 100, "offset": offset}
        try:
            r = requests.get(f"{API_BASE_URL}/events", headers=headers, params=params, timeout=12)
            if r.status_code != 200:
                break
            res = r.json()
            items = res.get("data") or []
            if not items:
                break
            final_events.extend(items)
            pagination = res.get("pagination", {})
            if not pagination.get("has_more"):
                break
            next_offset = pagination.get("next_offset")
            if next_offset is None or next_offset <= offset:
                break
            offset = next_offset
        except Exception as e:
            print(f"Warning: error fetching final events: {e}")
            break

    return final_events


def match_game_to_db(db_games, event_data):
    """Match gamestate entry to a game in sports.data."""
    if event_data.get("event_type") == "outright":
        return None

    eid = (event_data.get("id") or "").lower()
    if eid.startswith("kalshi") or "_fut_" in eid or "future" in eid:
        return None

    raw_away = event_data.get("away_team") or ""
    raw_home = event_data.get("home_team") or ""
    if not raw_away.strip() or not raw_home.strip():
        return None

    e_away = clean_team_name(raw_away)
    e_home = clean_team_name(raw_home)
    if len(e_away) < 2 or len(e_home) < 2:
        return None

    e_sport = (event_data.get("sport") or "").lower()
    e_league = (event_data.get("league") or "").lower()
    norm_sport = LEAGUE_TO_SPORT.get(e_league, LEAGUE_TO_SPORT.get(e_sport, e_sport.upper()))

    for g in db_games:
        if g.get("matched"):
            continue
        g_sport = (g["sport"] or "").upper()
        if g_sport != norm_sport and not (g_sport == "TEN" and e_sport == "tennis"):
            continue

        db_away = clean_team_name(g["away_team"])
        db_home = clean_team_name(g["home_team"])
        if len(db_away) < 2 or len(db_home) < 2:
            continue

        if norm_sport == "MLB":
            e_away_code = MLB_TEAMS.get(event_data.get("away_team"), e_away)
            e_home_code = MLB_TEAMS.get(event_data.get("home_team"), e_home)
            if (db_away == e_away_code or db_away in e_away) and (db_home == e_home_code or db_home in e_home):
                return g

        elif norm_sport == "TEN":
            away_vars = parse_tennis_name(event_data.get("away_team"))
            home_vars = parse_tennis_name(event_data.get("home_team"))
            db_away_vars = parse_tennis_name(g["away_team"])
            db_home_vars = parse_tennis_name(g["home_team"])

            if bool(away_vars.intersection(db_away_vars)) and bool(home_vars.intersection(db_home_vars)):
                return g
            if bool(away_vars.intersection(db_home_vars)) and bool(home_vars.intersection(db_away_vars)):
                return g

        else:
            if (db_away.lower() in e_away.lower() or e_away.lower() in db_away.lower()) and \
               (db_home.lower() in e_home.lower() or e_home.lower() in db_home.lower()):
                return g

    return None


def run_scores_update(target_date=None, sport_filter=None, only_started=False, force=False, dry_run=False):
    api_key = load_api_key()
    if not api_key:
        print("ERROR: SHARP_API_KEY could not be found.")
        sys.exit(1)

    if not target_date:
        target_date = dt.datetime.now(NY_TZ).strftime("%Y-%m-%d")

    print(f"📊 Fetching SharpAPI gamestates and final events (Date: {target_date}, Only Started: {only_started})...")
    gamestates = fetch_all_gamestates(api_key)
    final_events = fetch_final_events(api_key, target_date)
    print(f"✅ Loaded {len(gamestates)} active gamestates and {len(final_events)} final events.")

    conn = get_db_connection()
    cur = conn.cursor()

    query = """
        SELECT id, sport, date, away_team, home_team, status, is_final, home_score, away_score, sharpapi_id
        FROM sports.data
        WHERE date::date = %s
    """
    params = [target_date]
    if only_started:
        query += " AND date <= CURRENT_TIMESTAMP"
    if sport_filter:
        query += " AND (UPPER(sport) = UPPER(%s) OR LEFT(UPPER(sport), 3) = LEFT(UPPER(%s), 3))"
        params.extend([sport_filter, sport_filter])

    cur.execute(query, tuple(params))
    rows = cur.fetchall()

    db_games = []
    for r in rows:
        db_games.append({
            "id": r[0],
            "sport": r[1],
            "date": r[2],
            "away_team": r[3],
            "home_team": r[4],
            "status": r[5],
            "is_final": r[6],
            "home_score": r[7],
            "away_score": r[8],
            "sharpapi_id": r[9],
            "matched": False
        })

    print(f"🎯 Evaluating {len(db_games)} target games in sports.data.")

    update_query = """
        UPDATE sports.data
        SET is_final = CASE WHEN %s IS NOT NULL THEN %s ELSE is_final END,
            home_score = CASE WHEN %s IS NOT NULL THEN %s ELSE home_score END,
            away_score = CASE WHEN %s IS NOT NULL THEN %s ELSE away_score END,
            status = CASE WHEN %s IS NOT NULL AND %s <> '' THEN %s ELSE status END,
            status_updated_at = CASE 
                WHEN %s IS NOT NULL AND %s <> '' AND (status IS DISTINCT FROM %s OR status_updated_at IS NULL)
                THEN CURRENT_TIMESTAMP ELSE status_updated_at END,
            live_spread = CASE WHEN %s IS TRUE THEN NULL ELSE live_spread END,
            live_spread_juice = CASE WHEN %s IS TRUE THEN NULL ELSE live_spread_juice END,
            live_total = CASE WHEN %s IS TRUE THEN NULL ELSE live_total END,
            live_total_juice = CASE WHEN %s IS TRUE THEN NULL ELSE live_total_juice END,
            live_moneyline = CASE WHEN %s IS TRUE THEN NULL ELSE live_moneyline END,
            live_odds_book = CASE WHEN %s IS TRUE THEN NULL ELSE live_odds_book END,
            sharpapi_id = COALESCE(sharpapi_id, %s),
            modified_at = CURRENT_TIMESTAMP
        WHERE id = %s;
    """

    updated_count = 0

    # 1. Process active gamestates (in-progress, halftime, or recently final)
    for eid, gstate in gamestates.items():
        matched = match_game_to_db(db_games, gstate)
        if not matched:
            continue

        matched["matched"] = True

        raw_h = gstate.get("home_score")
        raw_a = gstate.get("away_score")
        is_live = bool(gstate.get("is_live"))
        g_status = (gstate.get("status") or "").lower()
        period = (gstate.get("game_period") or "").upper()
        clock = gstate.get("game_clock") or ""

        # Normalize status
        new_status = None
        new_is_final = None

        if g_status == "final" or not is_live and gstate.get("completed_at"):
            new_status = "finished"
            new_is_final = True
        elif is_live:
            if period in ("HALF", "HT", "HALFTIME"):
                new_status = "halftime"
            else:
                new_status = "inprogress"

        if not force and matched["is_final"] is True and matched["home_score"] is not None and (not eid or matched.get("sharpapi_id")):
            continue

        needs_update = False
        if new_status and new_status != matched["status"]:
            needs_update = True
        if raw_h is not None and raw_h != matched["home_score"]:
            needs_update = True
        if raw_a is not None and raw_a != matched["away_score"]:
            needs_update = True
        if new_is_final is not None and new_is_final != matched["is_final"]:
            needs_update = True
        if eid and not matched.get("sharpapi_id"):
            needs_update = True

        if needs_update:
            if not dry_run:
                cur.execute(update_query, (
                    new_is_final, new_is_final,
                    raw_h, raw_h,
                    raw_a, raw_a,
                    new_status, new_status, new_status,
                    new_status, new_status, new_status,
                    new_is_final, new_is_final, new_is_final,
                    new_is_final, new_is_final, new_is_final,
                    eid,
                    matched["id"]
                ))
            updated_count += 1
            clock_str = f" ({clock})" if clock else ""
            period_str = f" | Period: {period}{clock_str}" if period else ""
            final_tag = " (FINAL)" if new_is_final else ""
            print(f"  [SCORE UPDATE] #{matched['id']} [{matched['sport']}] {matched['away_team']} {raw_a} @ {matched['home_team']} {raw_h}{period_str} | Status: {new_status or matched['status']}{final_tag} | SharpID: {eid}")

    # 2. Process final events list
    for fev in final_events:
        matched = match_game_to_db(db_games, fev)
        if not matched:
            continue

        matched["matched"] = True
        fev_id = fev.get("id")
        if matched["is_final"] is True and matched["status"] == "finished" and (not fev_id or matched.get("sharpapi_id")):
            continue

        if not dry_run:
            cur.execute("""
                UPDATE sports.data
                SET is_final = TRUE,
                    status = 'finished',
                    status_updated_at = CASE WHEN status IS DISTINCT FROM 'finished' THEN CURRENT_TIMESTAMP ELSE status_updated_at END,
                    live_spread = NULL,
                    live_spread_juice = NULL,
                    live_total = NULL,
                    live_total_juice = NULL,
                    live_moneyline = NULL,
                    live_odds_book = NULL,
                    sharpapi_id = COALESCE(sharpapi_id, %s),
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """, (fev_id, matched["id"]))
        updated_count += 1
        print(f"  [FINAL EVENT] #{matched['id']} [{matched['sport']}] {matched['away_team']} @ {matched['home_team']} -> Status: finished (FINAL) | SharpID: {fev_id}")

    conn.close()
    print(f"\n🎉 Completed SharpAPI Scores Update: {updated_count} games updated.")


def main():
    parser = argparse.ArgumentParser(description="Update live game scores and final statuses from SharpAPI.")
    parser.add_argument("--today", action="store_true", help="Update scores for today.")
    parser.add_argument("--only-started", action="store_true", help="Only check games where start time <= now.")
    parser.add_argument("--date", type=str, default=None, help="Specific date YYYY-MM-DD.")
    parser.add_argument("--sport", type=str, default=None, help="Filter by sport (e.g. MLB, CFB, TEN).")
    parser.add_argument("--force", action="store_true", help="Force re-score final games.")
    parser.add_argument("--dry-run", action="store_true", help="Dry run without writing to DB.")
    args = parser.parse_args()

    run_scores_update(
        target_date=args.date,
        sport_filter=args.sport,
        only_started=args.only_started,
        force=args.force,
        dry_run=args.dry_run
    )


if __name__ == "__main__":
    main()
