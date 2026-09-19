#!/usr/bin/env python3
"""
insert_sharpapi_games.py

Seeds and ingests games from SharpAPI for today's date (or target date).
Data Flow:
1. Splits API Selection: Queries /api/v1/splits to determine which games have actionable betting data.
   (Only events that have corresponding data in the Splits API are processed for insertion).
2. Events API Enrichment: Queries /api/v1/events/{eid} for each split event to enrich it with
   confirmed start times, game status, and DraftKings event identifiers (external_ids.draftkings -> dk_id).
3. Odds & Closing Juice Enrichment: Queries /api/v1/odds/closing?event_id={eid} to capture lines and juice.
4. Deduplicating UPSERT: Matches against sports.data using dk_id and (date::date, sport, away_team, home_team).
   - If candidate exists -> UPDATE the existing record with confirmed start time, status, dk_id, splits, lines, juice.
   - If not exists -> INSERT new row into sports.data (with ON CONFLICT (home_team, away_team, date) DO UPDATE).

Designed for automated execution in run_all.py during the 7:00 AM EST morning seeding window.
"""

import argparse
import datetime as dt
import gzip
import json
import os
from pathlib import Path
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo
import requests
import psycopg2

REPO_DIR = Path(__file__).resolve().parent
TODAYS_SPLITS_DIR = REPO_DIR / "todays_splits"

API_BASE_URL = "https://api.sharpapi.io/api/v1"

MLB_TEAMS = {
    "Arizona Diamondbacks": "ARI", "Atlanta Braves": "ATL", "Baltimore Orioles": "BAL",
    "Boston Red Sox": "BOS", "Chicago Cubs": "CHC", "Chicago White Sox": "CWS",
    "Cincinnati Reds": "CIN", "Cleveland Guardians": "CLE", "Colorado Rockies": "COL",
    "Detroit Tigers": "DET", "Houston Astros": "HOU", "Kansas City Royals": "KAN",
    "Los Angeles Angels": "LAA", "Los Angeles Dodgers": "LAD", "Miami Marlins": "MIA",
    "Milwaukee Brewers": "MIL", "Minnesota Twins": "MIN", "New York Mets": "NYM",
    "New York Yankees": "NYY", "Oakland Athletics": "OAK", "Philadelphia Phillies": "PHI",
    "Pittsburgh Pirates": "PIT", "San Diego Padres": "SDG", "San Francisco Giants": "SFO",
    "Seattle Mariners": "SEA", "St. Louis Cardinals": "STL", "Tampa Bay Rays": "TAM",
    "Texas Rangers": "TEX", "Toronto Blue Jays": "TOR", "Washington Nationals": "WAS",
    "Athletics": "OAK", "The Athletics": "OAK", "A's": "OAK", "D-backs": "ARI"
}

MLB_NICKNAMES = {
    "Diamondbacks": "ARI", "Braves": "ATL", "Orioles": "BAL", "Red Sox": "BOS",
    "Cubs": "CHC", "White Sox": "CWS", "Reds": "CIN", "Guardians": "CLE",
    "Rockies": "COL", "Tigers": "DET", "Astros": "HOU", "Royals": "KAN",
    "Angels": "LAA", "Dodgers": "LAD", "Marlins": "MIA", "Brewers": "MIL",
    "Twins": "MIN", "Mets": "NYM", "Yankees": "NYY", "Athletics": "OAK",
    "Phillies": "PHI", "Pirates": "PIT", "Padres": "SDG", "Giants": "SFO",
    "Mariners": "SEA", "Cardinals": "STL", "Rays": "TAM", "Rangers": "TEX",
    "Blue Jays": "TOR", "Nationals": "WAS"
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
    "atp": "TEN",
    "wta": "TEN",
    "davis_cup": "TEN",
    "itf": "TEN",
    "tennis": "TEN",
    "ufc": "UFC",
    "mma": "UFC",
    "bellator": "UFC",
    "pfl": "UFC",
    "soccer": "SOC",
    "mls": "SOC",
    "epl": "SOC"
}


def load_api_key():
    """Find and return SHARP_API_KEY from environment or .env.local without exposing it."""
    if os.environ.get("SHARP_API_KEY"):
        return os.environ.get("SHARP_API_KEY")
    candidates = [
        "/home/ubuntu/git/betsy/.env.local",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env.local"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env.local"),
    ]
    for p in candidates:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("SHARP_API_KEY="):
                            return line.split("=", 1)[1].strip().strip('"').strip("'")
            except Exception:
                pass
    return None


def get_db_connection():
    """Establish and return connection to Betsy's PostgreSQL database."""
    dsn = os.environ.get("SPORTS_DB_DSN")
    if dsn:
        return psycopg2.connect(dsn)
    try:
        return psycopg2.connect(dbname="sports", user="postgres", host="localhost", port="5432")
    except Exception:
        return psycopg2.connect(dbname="sports")


def clean_team_name(name):
    """Clean rankings, picks metadata, and extraneous whitespace from team strings."""
    if not name:
        return ""
    name = re.sub(r"^\(\d+\)\s*", "", name)
    name = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", name, flags=re.IGNORECASE)
    cleaned = name.strip()
    if cleaned.lower() == "miami florida":
        return "Miami FL"
    return cleaned


def get_mlb_code(name):
    """Translate MLB team string to standard 3-letter abbreviation."""
    if not name:
        return ""
    cleaned = clean_team_name(name)
    # Check if already 3-letter abbreviation
    if cleaned.upper() in MLB_TEAMS.values():
        return cleaned.upper()
    # Check prefix if formatted like 'TOR Blue Jays' or 'BOS Red Sox'
    prefix = cleaned.split()[0].upper()
    if prefix in MLB_TEAMS.values():
        return prefix
    # Check exact full name
    for full_name, code in MLB_TEAMS.items():
        if cleaned.lower() == full_name.lower():
            return code
    # Check nickname ending (e.g. 'Blue Jays', 'White Sox')
    for nickname, code in MLB_NICKNAMES.items():
        if cleaned.lower().endswith(nickname.lower()) or nickname.lower() in cleaned.lower():
            return code
    return cleaned


def to_percentage_int(val):
    """Convert decimal 0.0-1.0 to 0-100 integer percentage."""
    if val is None:
        return None
    try:
        return int(round(float(val) * 100.0))
    except (ValueError, TypeError):
        return None


DEFAULT_TARGET_LEAGUES = ["mlb", "ncaaf", "nfl", "wnba", "ufc", "nhl", "ncaab"]


def fetch_fixtures_for_date(api_key, target_date, target_leagues=None):
    """
    Fetch all scheduled match fixtures directly from /api/v1/events for target leagues.
    Paginates cleanly through all offsets and extracts confirmed start times, teams, and external IDs.
    Returns: dict mapping eid -> event dict
    """
    headers = {"X-API-Key": api_key}
    leagues = target_leagues or DEFAULT_TARGET_LEAGUES
    events_by_id = {}

    for lg in leagues:
        offset = 0
        while True:
            params = {"date": target_date, "league": lg.lower(), "limit": 100, "offset": offset}
            try:
                resp = requests.get(f"{API_BASE_URL}/events", headers=headers, params=params, timeout=15)
                if resp.status_code != 200:
                    break
                payload = resp.json()
                items = payload.get("data") or []
                if not items:
                    break
                for it in items:
                    eid = it.get("id") or ""
                    if it.get("event_type") == "outright" or eid.startswith("kalshi_fut_") or "_fut_" in eid:
                        continue
                    if not it.get("away_team") or not it.get("home_team"):
                        continue
                    events_by_id[eid] = it
                    base_eid = re.sub(r"_b\d+$", "", eid)
                    events_by_id.setdefault(base_eid, it)

                pagination = payload.get("pagination") or {}
                if not pagination.get("has_more") or not pagination.get("next_offset"):
                    break
                next_offset = pagination.get("next_offset")
                if next_offset <= offset:
                    break
                offset = next_offset
            except Exception as e:
                print(f"⚠️ Error fetching {lg} events from SharpAPI: {e}")
                break

    return events_by_id


def fetch_splits_for_date(api_key, target_date):
    """
    Fetch betting splits from SharpAPI across all sportsbooks and filter for records matching target_date.
    Returns: dict mapping base_event_id -> list of split dicts
    """
    headers = {"X-API-Key": api_key}
    all_splits = []
    offset = 0

    while True:
        params = {"limit": 100, "offset": offset}
        try:
            resp = requests.get(f"{API_BASE_URL}/splits", headers=headers, params=params, timeout=15)
            if resp.status_code != 200:
                print(f"⚠️ SharpAPI /splits returned HTTP {resp.status_code}")
                break
            payload = resp.json()
            items = payload.get("data") or []
            all_splits.extend(items)
            pagination = payload.get("pagination") or {}
            if pagination.get("has_more") and pagination.get("next_offset") is not None:
                next_offset = pagination.get("next_offset")
                if next_offset <= offset:
                    break
                offset = next_offset
            else:
                break
        except Exception as e:
            print(f"⚠️ Error fetching splits: {e}")
            break

    # Save fetched splits to todays_splits/sharp_api.<datestring>.json.gz
    if all_splits:
        try:
            TODAYS_SPLITS_DIR.mkdir(parents=True, exist_ok=True)
            date_str = target_date or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
            gz_path = TODAYS_SPLITS_DIR / f"sharp_api.{date_str}.json.gz"
            with gzip.open(gz_path, "wt", encoding="utf-8") as f:
                json.dump(all_splits, f, indent=2)
            print(f"💾 Saved {len(all_splits)} SharpAPI split records to {gz_path}")
        except Exception as e:
            print(f"⚠️ Error saving splits to gz file: {e}")

    # Group splits matching target_date
    splits_by_event = {}
    for s in all_splits:
        eid = s.get("event_id") or ""
        m = re.search(r"(\d{4}-\d{2}-\d{2})", eid)
        event_date = m.group(1) if m else None
        if event_date and target_date and event_date != target_date:
            continue
        base_eid = re.sub(r"_b\d+$", "", eid)
        splits_by_event.setdefault(eid, []).append(s)
        if base_eid != eid:
            splits_by_event.setdefault(base_eid, []).append(s)

    return splits_by_event, all_splits


def enrich_event_details(api_key, event_ids):
    """
    Fetch event details concurrently from /api/v1/events/{eid}.
    Returns: dict mapping eid -> event dict
    """
    headers = {"X-API-Key": api_key}
    event_details = {}

    def fetch_single(eid):
        try:
            resp = requests.get(f"{API_BASE_URL}/events/{eid}", headers=headers, timeout=10)
            if resp.status_code == 200:
                return eid, resp.json().get("data") or {}
        except Exception:
            pass
        return eid, None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = pool.map(fetch_single, event_ids)
        for eid, ev in results:
            if ev:
                event_details[eid] = ev
                base_eid = re.sub(r"_b\d+$", "", eid)
                event_details.setdefault(base_eid, ev)

    return event_details


def enrich_closing_odds(api_key, event_ids):
    """
    Fetch closing/pre-match odds and juice concurrently from /api/v1/odds/closing?event_id={eid}.
    Returns: dict mapping eid -> parsed odds dict
    """
    headers = {"X-API-Key": api_key}
    odds_data = {}
    book_prio = ["draftkings", "betmgm", "bovada", "thescorebet", "betway", "pinnacle", "ballybet", "betonline", "onexbet"]

    def fetch_single(eid):
        try:
            resp = requests.get(f"{API_BASE_URL}/odds/closing?event_id={eid}", headers=headers, timeout=10)
            if resp.status_code != 200:
                return eid, None
            books = resp.json().get("data", {}).get("books", {})
            sp_line, sp_juice, sp_book = None, None, None
            tot_line, tot_juice, tot_book = None, None, None
            ml_val, ml_book = None, None

            for b in book_prio:
                if b in books and sp_line is None:
                    odds = books[b].get("odds", [])
                    sp_odds = [o for o in odds if o.get("market_type") in ("spread", "run_line", "point_spread") and o.get("selection_type") == "home"]
                    if sp_odds:
                        main_sp = [o for o in sp_odds if o.get("is_main_line")] or sp_odds
                        sp_line = float(main_sp[0].get("line") or 0.0)
                        sp_juice = main_sp[0].get("odds_american")
                        sp_book = b

            for b in book_prio:
                if b in books and tot_line is None:
                    odds = books[b].get("odds", [])
                    tot_odds = [o for o in odds if o.get("market_type") in ("total", "total_runs", "total_points") and o.get("selection_type") == "over"]
                    if tot_odds:
                        main_tot = [o for o in tot_odds if o.get("is_main_line")] or tot_odds
                        tot_line = float(main_tot[0].get("line") or 0.0)
                        tot_juice = main_tot[0].get("odds_american")
                        tot_book = b

            for b in book_prio:
                if b in books and ml_val is None:
                    odds = books[b].get("odds", [])
                    ml_odds = [o for o in odds if o.get("market_type") in ("moneyline", "ml") and o.get("selection_type") == "home"]
                    if ml_odds:
                        ml_val = ml_odds[0].get("odds_american")
                        ml_book = b

            return eid, {
                "spread_line": sp_line, "spread_juice": sp_juice, "spread_book": sp_book,
                "total_line": tot_line, "total_juice": tot_juice, "total_book": tot_book,
                "moneyline": ml_val, "moneyline_book": ml_book
            }
        except Exception:
            return eid, None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = pool.map(fetch_single, event_ids)
        for eid, od in results:
            if od:
                odds_data[eid] = od
                base_eid = re.sub(r"_b\d+$", "", eid)
                odds_data.setdefault(base_eid, od)

    return odds_data


def find_candidate_in_db(cur, sport, away_team, home_team, target_date, incoming_dk_id=None, incoming_sharpapi_id=None):
    """
    Search PostgreSQL sports.data for an existing candidate game to update.
    Deduplication rules:
    0. Match by sharpapi_id if provided.
    1. Match by dk_id (exact or sport-prefixed, e.g. '34689943' or 'MLB34689943' or 'UFC34609059').
    2. Match by date::date = target_date AND sport AND clean/abbreviated team names.
    Returns: (id, existing_date, existing_dk_id) or None
    """
    # 0. Search by sharpapi_id
    if incoming_sharpapi_id:
        cur.execute("""
            SELECT id, date, dk_id, away_team, home_team
            FROM sports.data
            WHERE sharpapi_id = %s
            ORDER BY id ASC
            LIMIT 1;
        """, (incoming_sharpapi_id,))
        row = cur.fetchone()
        if row:
            return row[0], row[1], row[2]

    # 1. Search by dk_id
    if incoming_dk_id:
        cur.execute("""
            SELECT id, date, dk_id, away_team, home_team
            FROM sports.data
            WHERE dk_id = %s
               OR dk_id = (%s || %s)
               OR dk_id LIKE ('%%' || %s)
            ORDER BY id ASC
            LIMIT 1;
        """, (incoming_dk_id, sport, incoming_dk_id, incoming_dk_id))
        row = cur.fetchone()
        if row:
            return row[0], row[1], row[2]

    # 2. Search by target_date and team names
    norm_sport = sport.upper()
    if norm_sport == "MLB":
        m_away = get_mlb_code(away_team)
        m_home = get_mlb_code(home_team)
    else:
        m_away = clean_team_name(away_team)
        m_home = clean_team_name(home_team)

    cur.execute("""
        SELECT id, date, dk_id, away_team, home_team
        FROM sports.data
        WHERE date::date = %s::date
          AND (UPPER(sport) = %s OR LEFT(UPPER(sport), 3) = LEFT(%s, 3))
          AND (
            (away_team = %s AND home_team = %s)
            OR (away_team ILIKE %s AND home_team ILIKE %s)
            OR (
                REGEXP_REPLACE(UPPER(away_team), '[^A-Z0-9]', '', 'g') = REGEXP_REPLACE(UPPER(%s), '[^A-Z0-9]', '', 'g')
                AND REGEXP_REPLACE(UPPER(home_team), '[^A-Z0-9]', '', 'g') = REGEXP_REPLACE(UPPER(%s), '[^A-Z0-9]', '', 'g')
            )
          )
        ORDER BY CASE WHEN date::time != '00:00:00' THEN 0 ELSE 1 END, id ASC
        LIMIT 1;
    """, (target_date, norm_sport, norm_sport, m_away, m_home, f"%{m_away}%", f"%{m_home}%", m_away, m_home))
    row = cur.fetchone()
    if row:
        return row[0], row[1], row[2]

    return None


def upsert_game_record(cur, game, dry_run=False):
    """
    Executes UPSERT for a game dictionary into PostgreSQL sports.data.
    Prevents duplicates by checking candidate match first, then using ON CONFLICT as fallback.
    Returns: ('updated' | 'inserted', db_id)
    """
    sport = game["sport"]
    away_team = game["away_team"]
    home_team = game["home_team"]
    game_date = game["date"]
    target_date_str = game_date.strftime("%Y-%m-%d")
    incoming_dk_id = game["dk_id"]
    incoming_sharpapi_id = game.get("sharpapi_id")

    candidate = find_candidate_in_db(cur, sport, away_team, home_team, target_date_str, incoming_dk_id, incoming_sharpapi_id)

    if candidate:
        db_id, existing_date, existing_dk_id = candidate
        # Decide if start time should be updated
        update_date = game_date if (existing_date is None or existing_date.strftime("%H:%M:%S") == "00:00:00" or game["start_time_confirmed"]) else existing_date

        update_sql = """
            UPDATE sports.data
            SET date = %s,
                start_time_confirmed = TRUE,
                dk_id = COALESCE(sports.data.dk_id, %s),
                sharpapi_id = COALESCE(sports.data.sharpapi_id, %s),
                status = COALESCE(%s, sports.data.status),
                status_updated_at = CURRENT_TIMESTAMP,
                tickets_dk = COALESCE(%s, tickets_dk),
                cash_dk = COALESCE(%s, cash_dk),
                tickets_dk_ml = COALESCE(%s, tickets_dk_ml),
                cash_dk_ml = COALESCE(%s, cash_dk_ml),
                tickets_dk_t = COALESCE(%s, tickets_dk_t),
                cash_dk_t = COALESCE(%s, cash_dk_t),
                line_spread_dk = COALESCE(%s, line_spread_dk),
                line_total_dk = COALESCE(%s, line_total_dk),
                line_moneyline_dk = COALESCE(%s, line_moneyline_dk),
                tickets_circa = COALESCE(%s, tickets_circa),
                cash_circa = COALESCE(%s, cash_circa),
                tickets_circa_ml = COALESCE(%s, tickets_circa_ml),
                cash_circa_ml = COALESCE(%s, cash_circa_ml),
                tickets_circa_t = COALESCE(%s, tickets_circa_t),
                cash_circa_t = COALESCE(%s, cash_circa_t),
                tickets_mgm = COALESCE(%s, tickets_mgm),
                cash_mgm = COALESCE(%s, cash_mgm),
                tickets_mgm_ml = COALESCE(%s, tickets_mgm_ml),
                cash_mgm_ml = COALESCE(%s, cash_mgm_ml),
                tickets_mgm_t = COALESCE(%s, tickets_mgm_t),
                cash_mgm_t = COALESCE(%s, cash_mgm_t),
                line_spread_mgm = COALESCE(%s, line_spread_mgm),
                line_total_mgm = COALESCE(%s, line_total_mgm),
                line_moneyline_mgm = COALESCE(%s, line_moneyline_mgm),
                close_spread_pk = COALESCE(close_spread_pk, %s),
                close_total_pk = COALESCE(close_total_pk, %s),
                close_ml_pk = COALESCE(close_ml_pk, %s),
                juice_spread = COALESCE(juice_spread, %s),
                juice_spread_dk = CASE WHEN %s = 'draftkings' THEN COALESCE(juice_spread_dk, %s) ELSE juice_spread_dk END,
                juice_spread_mgm = CASE WHEN %s = 'betmgm' THEN COALESCE(juice_spread_mgm, %s) ELSE juice_spread_mgm END,
                juice_total = COALESCE(juice_total, %s),
                juice_total_dk = CASE WHEN %s = 'draftkings' THEN COALESCE(juice_total_dk, %s) ELSE juice_total_dk END,
                juice_total_mgm = CASE WHEN %s = 'betmgm' THEN COALESCE(juice_total_mgm, %s) ELSE juice_total_mgm END,
                juice_moneyline = COALESCE(juice_moneyline, %s),
                juice_moneyline_mgm = CASE WHEN %s = 'betmgm' THEN COALESCE(juice_moneyline_mgm, %s) ELSE juice_moneyline_mgm END,
                modified_at = CURRENT_TIMESTAMP
            WHERE id = %s;
        """
        params = (
            update_date, incoming_dk_id, incoming_sharpapi_id, game["status"],
            game["tickets_dk"], game["cash_dk"], game["tickets_dk_ml"], game["cash_dk_ml"], game["tickets_dk_t"], game["cash_dk_t"],
            game["line_spread_dk"], game["line_total_dk"], game["line_moneyline_dk"],
            game["tickets_circa"], game["cash_circa"], game["tickets_circa_ml"], game["cash_circa_ml"], game["tickets_circa_t"], game["cash_circa_t"],
            game["tickets_mgm"], game["cash_mgm"], game["tickets_mgm_ml"], game["cash_mgm_ml"], game["tickets_mgm_t"], game["cash_mgm_t"],
            game["line_spread_mgm"], game["line_total_mgm"], game["line_moneyline_mgm"],
            game["line_spread_dk"], game["line_total_dk"], game["line_moneyline_dk"],
            game["juice_spread"], game["juice_spread_book"], game["juice_spread"], game["juice_spread_book"], game["juice_spread"],
            game["juice_total"], game["juice_total_book"], game["juice_total"], game["juice_total_book"], game["juice_total"],
            game["juice_moneyline"], game["juice_ml_book"], game["juice_moneyline"],
            db_id
        )
        if not dry_run:
            cur.execute(update_sql, params)
        return "updated", db_id

    else:
        # Insert brand new game
        insert_sql = """
            INSERT INTO sports.data (
                sport, date, away_team, home_team, dk_id, sharpapi_id, status, start_time_confirmed,
                tickets_dk, cash_dk, tickets_dk_ml, cash_dk_ml, tickets_dk_t, cash_dk_t,
                line_spread_dk, line_total_dk, line_moneyline_dk,
                tickets_circa, cash_circa, tickets_circa_ml, cash_circa_ml, tickets_circa_t, cash_circa_t,
                tickets_mgm, cash_mgm, tickets_mgm_ml, cash_mgm_ml, tickets_mgm_t, cash_mgm_t,
                line_spread_mgm, line_total_mgm, line_moneyline_mgm,
                close_spread_pk, close_total_pk, close_ml_pk,
                juice_spread, juice_spread_dk, juice_spread_mgm,
                juice_total, juice_total_dk, juice_total_mgm,
                juice_moneyline, juice_moneyline_mgm,
                created_at, modified_at
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, TRUE,
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s,
                %s, %s,
                CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
            )
            ON CONFLICT (home_team, away_team, date) DO UPDATE SET
                dk_id = COALESCE(EXCLUDED.dk_id, sports.data.dk_id),
                sharpapi_id = COALESCE(EXCLUDED.sharpapi_id, sports.data.sharpapi_id),
                status = COALESCE(EXCLUDED.status, sports.data.status),
                tickets_dk = COALESCE(EXCLUDED.tickets_dk, sports.data.tickets_dk),
                cash_dk = COALESCE(EXCLUDED.cash_dk, sports.data.cash_dk),
                tickets_dk_ml = COALESCE(EXCLUDED.tickets_dk_ml, sports.data.tickets_dk_ml),
                cash_dk_ml = COALESCE(EXCLUDED.cash_dk_ml, sports.data.cash_dk_ml),
                tickets_dk_t = COALESCE(EXCLUDED.tickets_dk_t, sports.data.tickets_dk_t),
                cash_dk_t = COALESCE(EXCLUDED.cash_dk_t, sports.data.cash_dk_t),
                line_spread_dk = COALESCE(EXCLUDED.line_spread_dk, sports.data.line_spread_dk),
                line_total_dk = COALESCE(EXCLUDED.line_total_dk, sports.data.line_total_dk),
                line_moneyline_dk = COALESCE(EXCLUDED.line_moneyline_dk, sports.data.line_moneyline_dk),
                tickets_circa = COALESCE(EXCLUDED.tickets_circa, sports.data.tickets_circa),
                cash_circa = COALESCE(EXCLUDED.cash_circa, sports.data.cash_circa),
                tickets_circa_ml = COALESCE(EXCLUDED.tickets_circa_ml, sports.data.tickets_circa_ml),
                cash_circa_ml = COALESCE(EXCLUDED.cash_circa_ml, sports.data.cash_circa_ml),
                tickets_circa_t = COALESCE(EXCLUDED.tickets_circa_t, sports.data.tickets_circa_t),
                cash_circa_t = COALESCE(EXCLUDED.cash_circa_t, sports.data.cash_circa_t),
                tickets_mgm = COALESCE(EXCLUDED.tickets_mgm, sports.data.tickets_mgm),
                cash_mgm = COALESCE(EXCLUDED.cash_mgm, sports.data.cash_mgm),
                tickets_mgm_ml = COALESCE(EXCLUDED.tickets_mgm_ml, sports.data.tickets_mgm_ml),
                cash_mgm_ml = COALESCE(EXCLUDED.cash_mgm_ml, sports.data.cash_mgm_ml),
                tickets_mgm_t = COALESCE(EXCLUDED.tickets_mgm_t, sports.data.tickets_mgm_t),
                cash_mgm_t = COALESCE(EXCLUDED.cash_mgm_t, sports.data.cash_mgm_t),
                line_spread_mgm = COALESCE(EXCLUDED.line_spread_mgm, sports.data.line_spread_mgm),
                line_total_mgm = COALESCE(EXCLUDED.line_total_mgm, sports.data.line_total_mgm),
                line_moneyline_mgm = COALESCE(EXCLUDED.line_moneyline_mgm, sports.data.line_moneyline_mgm),
                close_spread_pk = COALESCE(sports.data.close_spread_pk, EXCLUDED.close_spread_pk),
                close_total_pk = COALESCE(sports.data.close_total_pk, EXCLUDED.close_total_pk),
                close_ml_pk = COALESCE(sports.data.close_ml_pk, EXCLUDED.close_ml_pk),
                juice_spread = COALESCE(sports.data.juice_spread, EXCLUDED.juice_spread),
                juice_spread_dk = COALESCE(sports.data.juice_spread_dk, EXCLUDED.juice_spread_dk),
                juice_spread_mgm = COALESCE(sports.data.juice_spread_mgm, EXCLUDED.juice_spread_mgm),
                juice_total = COALESCE(sports.data.juice_total, EXCLUDED.juice_total),
                juice_total_dk = COALESCE(sports.data.juice_total_dk, EXCLUDED.juice_total_dk),
                juice_total_mgm = COALESCE(sports.data.juice_total_mgm, EXCLUDED.juice_total_mgm),
                juice_moneyline = COALESCE(sports.data.juice_moneyline, EXCLUDED.juice_moneyline),
                juice_moneyline_mgm = COALESCE(sports.data.juice_moneyline_mgm, EXCLUDED.juice_moneyline_mgm),
                modified_at = CURRENT_TIMESTAMP
            RETURNING id;
        """
        dk_sp_j = game["juice_spread"] if game["juice_spread_book"] == "draftkings" else None
        mgm_sp_j = game["juice_spread"] if game["juice_spread_book"] == "betmgm" else None
        dk_tot_j = game["juice_total"] if game["juice_total_book"] == "draftkings" else None
        mgm_tot_j = game["juice_total"] if game["juice_total_book"] == "betmgm" else None
        mgm_ml_j = game["juice_moneyline"] if game["juice_ml_book"] == "betmgm" else None

        params = (
            sport, game_date, away_team, home_team, incoming_dk_id, incoming_sharpapi_id, game["status"],
            game["tickets_dk"], game["cash_dk"], game["tickets_dk_ml"], game["cash_dk_ml"], game["tickets_dk_t"], game["cash_dk_t"],
            game["line_spread_dk"], game["line_total_dk"], game["line_moneyline_dk"],
            game["tickets_circa"], game["cash_circa"], game["tickets_circa_ml"], game["cash_circa_ml"], game["tickets_circa_t"], game["cash_circa_t"],
            game["tickets_mgm"], game["cash_mgm"], game["tickets_mgm_ml"], game["cash_mgm_ml"], game["tickets_mgm_t"], game["cash_mgm_t"],
            game["line_spread_mgm"], game["line_total_mgm"], game["line_moneyline_mgm"],
            game["line_spread_dk"], game["line_total_dk"], game["line_moneyline_dk"],
            game["juice_spread"], dk_sp_j, mgm_sp_j,
            game["juice_total"], dk_tot_j, mgm_tot_j,
            game["juice_moneyline"], mgm_ml_j
        )
        if not dry_run:
            cur.execute(insert_sql, params)
            new_id = cur.fetchone()[0]
            return "inserted", new_id
        return "inserted", -1


def insert_sharpapi_games_for_date(target_date=None, target_sport=None, dry_run=False):
    """
    Main function to ingest and upsert games from SharpAPI for the specified date.
    Step 1: Uses Events API to discover scheduled fixtures across target leagues.
    Step 2: Uses Splits API to enrich events with DraftKings, Circa & BetMGM splits.
    Step 3: Uses Odds API to enrich lines and closing juice.
    Step 4: Executes safe deduplicating UPSERT into sports.data.
    """
    api_key = load_api_key()
    if not api_key:
        print("❌ Error: SHARP_API_KEY could not be loaded from environment or .env.local.")
        sys.exit(1)

    effective_date = target_date or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    print(f"🚀 [SharpAPI Ingestion] Starting game ingestion for {effective_date} (dry_run={dry_run})...")

    # Step 1: Discover fixtures directly from Events API
    target_leagues = None
    if target_sport:
        s_upper = target_sport.upper()
        if s_upper in ("CFB", "NCAAF", "NCAAFB"):
            target_leagues = ["ncaaf"]
        elif s_upper in ("NFL", "MLB", "WNBA", "NHL", "NBA"):
            target_leagues = [s_upper.lower()]
        elif s_upper in ("UFC", "MMA"):
            target_leagues = ["ufc"]
        elif s_upper in ("CBB", "NCAAB"):
            target_leagues = ["ncaab"]

    events_by_id = fetch_fixtures_for_date(api_key, effective_date, target_leagues=target_leagues)
    print(f"📅 Discovered {len(events_by_id)} fixture events across target leagues from SharpAPI Events API.")

    # Step 2: Fetch available splits from Splits API across all books
    splits_by_event, all_splits = fetch_splits_for_date(api_key, effective_date)
    print(f"📦 Fetched {len(all_splits)} total split records, identified {len(splits_by_event)} events with splits.")

    # Merge splits into events_by_id in case splits contain any valid event not yet in events_by_id
    if splits_by_event:
        missing_eids = [eid for eid in splits_by_event if eid not in events_by_id]
        if missing_eids:
            extra_details = enrich_event_details(api_key, missing_eids)
            for eid, ev in extra_details.items():
                if ev and ev.get("away_team") and ev.get("home_team"):
                    events_by_id[eid] = ev

    if not events_by_id:
        print(f"ℹ️ No events found for {effective_date}. Nothing to insert.")
        return 0, 0

    # Step 3: Fetch closing odds & juice
    unique_eids = list(set(re.sub(r"_b\d+$", "", eid) for eid in events_by_id.keys()))
    print(f"📈 Fetching closing odds & juice for {len(unique_eids)} events...")
    odds_details = enrich_closing_odds(api_key, unique_eids)
    print(f"✅ Resolved odds for {len(odds_details)} events.")

    # Connect to PostgreSQL
    conn = get_db_connection()
    conn.autocommit = False
    cur = conn.cursor()

    inserted_count = 0
    updated_count = 0
    skipped_count = 0
    processed_events = set()

    try:
        for eid, ev in events_by_id.items():
            base_eid = re.sub(r"_b\d+$", "", eid)
            if base_eid in processed_events:
                continue
            processed_events.add(base_eid)
            split_records = splits_by_event.get(eid) or splits_by_event.get(base_eid) or []
            raw_league = (ev.get("league") or split_records[0].get("league") or "").lower()
            sport = LEAGUE_TO_SPORT.get(raw_league, raw_league.upper())

            if target_sport and sport.lower() != target_sport.lower():
                continue

            raw_away = ev.get("away_team") or split_records[0].get("away_team") or ""
            raw_home = ev.get("home_team") or split_records[0].get("home_team") or ""

            if not raw_away or not raw_home:
                continue

            # Format team names
            if sport == "MLB":
                away_team = get_mlb_code(raw_away)
                home_team = get_mlb_code(raw_home)
            else:
                away_team = clean_team_name(raw_away)
                home_team = clean_team_name(raw_home)

            # Determine start time in America/New_York naive datetime
            raw_start = ev.get("start_time")
            start_confirmed = False
            if raw_start:
                try:
                    utc_dt = dt.datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
                    local_dt = utc_dt.astimezone(ZoneInfo("America/New_York"))
                    game_datetime = local_dt.replace(tzinfo=None)
                    start_confirmed = True
                except Exception:
                    game_datetime = dt.datetime.strptime(f"{effective_date} 00:00:00", "%Y-%m-%d %H:%M:%S")
            else:
                game_datetime = dt.datetime.strptime(f"{effective_date} 00:00:00", "%Y-%m-%d %H:%M:%S")

            # Extract external identifiers
            ext_ids = ev.get("external_ids") or {}
            raw_dk = ext_ids.get("draftkings")
            dk_id = str(raw_dk) if raw_dk is not None else None

            # Aggregate splits across sportsbooks
            tickets_dk, cash_dk = None, None
            tickets_dk_ml, cash_dk_ml = None, None
            tickets_dk_t, cash_dk_t = None, None
            line_spread_dk, line_total_dk, line_moneyline_dk = None, None, None

            tickets_circa, cash_circa = None, None
            tickets_circa_ml, cash_circa_ml = None, None
            tickets_circa_t, cash_circa_t = None, None

            tickets_mgm, cash_mgm = None, None
            tickets_mgm_ml, cash_mgm_ml = None, None
            tickets_mgm_t, cash_mgm_t = None, None
            line_spread_mgm, line_total_mgm, line_moneyline_mgm = None, None, None

            for s in split_records:
                book = (s.get("sportsbook") or "").lower()
                sp = s.get("spread") or {}
                tot = s.get("total") or {}
                ml = s.get("moneyline") or {}

                sp_cash = to_percentage_int(sp.get("handle_pct", {}).get("away") if isinstance(sp.get("handle_pct"), dict) else None)
                sp_tix = to_percentage_int(sp.get("bets_pct", {}).get("away") if isinstance(sp.get("bets_pct"), dict) else None)
                sp_line = sp.get("home_odds") or sp.get("home_line")

                tot_cash = to_percentage_int(tot.get("handle_pct", {}).get("over") if isinstance(tot.get("handle_pct"), dict) else None)
                tot_tix = to_percentage_int(tot.get("bets_pct", {}).get("over") if isinstance(tot.get("bets_pct"), dict) else None)
                tot_line = tot.get("line")

                ml_cash = to_percentage_int(ml.get("handle_pct", {}).get("away") if isinstance(ml.get("handle_pct"), dict) else None)
                ml_tix = to_percentage_int(ml.get("bets_pct", {}).get("away") if isinstance(ml.get("bets_pct"), dict) else None)
                ml_line = ml.get("home_odds")

                if book == "draftkings":
                    tickets_dk, cash_dk = sp_tix, sp_cash
                    tickets_dk_t, cash_dk_t = tot_tix, tot_cash
                    tickets_dk_ml, cash_dk_ml = ml_tix, ml_cash
                    line_spread_dk = sp_line
                    line_total_dk = tot_line
                    line_moneyline_dk = ml_line
                elif book == "circa":
                    tickets_circa, cash_circa = sp_tix, sp_cash
                    tickets_circa_t, cash_circa_t = tot_tix, tot_cash
                    tickets_circa_ml, cash_circa_ml = ml_tix, ml_cash
                elif book == "betmgm":
                    tickets_mgm, cash_mgm = sp_tix, sp_cash
                    tickets_mgm_t, cash_mgm_t = tot_tix, tot_cash
                    tickets_mgm_ml, cash_mgm_ml = ml_tix, ml_cash
                    line_spread_mgm = sp_line
                    line_total_mgm = tot_line
                    line_moneyline_mgm = ml_line

            # Odds & Closing Juice
            od = odds_details.get(eid) or odds_details.get(base_eid) or {}
            juice_spread = od.get("spread_juice")
            juice_spread_book = od.get("spread_book")
            juice_total = od.get("total_juice")
            juice_total_book = od.get("total_book")
            juice_moneyline = od.get("moneyline")
            juice_ml_book = od.get("moneyline_book")

            if line_spread_dk is None and od.get("spread_line") is not None:
                line_spread_dk = od.get("spread_line")
            if line_total_dk is None and od.get("total_line") is not None:
                line_total_dk = od.get("total_line")

            game_dict = {
                "sport": sport,
                "date": game_datetime,
                "start_time_confirmed": start_confirmed,
                "away_team": away_team,
                "home_team": home_team,
                "dk_id": dk_id,
                "sharpapi_id": ev.get("id"),
                "status": ev.get("status") or "upcoming",
                "tickets_dk": tickets_dk, "cash_dk": cash_dk,
                "tickets_dk_ml": tickets_dk_ml, "cash_dk_ml": cash_dk_ml,
                "tickets_dk_t": tickets_dk_t, "cash_dk_t": cash_dk_t,
                "line_spread_dk": line_spread_dk, "line_total_dk": line_total_dk, "line_moneyline_dk": line_moneyline_dk,
                "tickets_circa": tickets_circa, "cash_circa": cash_circa,
                "tickets_circa_ml": tickets_circa_ml, "cash_circa_ml": cash_circa_ml,
                "tickets_circa_t": tickets_circa_t, "cash_circa_t": cash_circa_t,
                "tickets_mgm": tickets_mgm, "cash_mgm": cash_mgm,
                "tickets_mgm_ml": tickets_mgm_ml, "cash_mgm_ml": cash_mgm_ml,
                "tickets_mgm_t": tickets_mgm_t, "cash_mgm_t": cash_mgm_t,
                "line_spread_mgm": line_spread_mgm, "line_total_mgm": line_total_mgm, "line_moneyline_mgm": line_moneyline_mgm,
                "juice_spread": juice_spread, "juice_spread_book": juice_spread_book,
                "juice_total": juice_total, "juice_total_book": juice_total_book,
                "juice_moneyline": juice_moneyline, "juice_ml_book": juice_ml_book
            }

            # Enforce requirement: Ingest if game has DK splits, or is a core scheduled sport with DK/event ID
            has_dk_splits = any(v is not None for v in [
                tickets_dk, cash_dk, tickets_dk_ml, cash_dk_ml, tickets_dk_t, cash_dk_t
            ])
            is_core_league = sport in ("CFB", "NFL", "MLB", "WNBA", "UFC", "NHL", "NBA", "CBB")
            if not (has_dk_splits or (is_core_league and (dk_id or ev.get("id")))):
                skipped_count += 1
                avail_books = ", ".join(set((s.get("sportsbook") or "unknown").upper() for s in split_records))
                print(f"  ⏭️ [SKIPPED - No DK Splits] [{sport}] {away_team} @ {home_team} (Only available books: {avail_books})")
                continue

            op, db_id = upsert_game_record(cur, game_dict, dry_run=dry_run)
            time_str = game_datetime.strftime("%I:%M %p")
            dk_str = f"DK: {dk_id}" if dk_id else "DK: None"

            if op == "updated":
                updated_count += 1
                print(f"  🔄 [UPDATED #{db_id}] [{sport}] {away_team} @ {home_team} | {time_str} | {dk_str} | Spread: {line_spread_dk} ({juice_spread or '-'}) | Total: {line_total_dk} ({juice_total or '-'})")
            else:
                inserted_count += 1
                print(f"  ✨ [INSERTED #{db_id}] [{sport}] {away_team} @ {home_team} | {time_str} | {dk_str} | Spread: {line_spread_dk} ({juice_spread or '-'}) | Total: {line_total_dk} ({juice_total or '-'})")

        if not dry_run:
            conn.commit()
            print("\n💾 Changes committed successfully to PostgreSQL.")
        else:
            conn.rollback()
            print("\n🔍 Dry-run complete. No database changes were made.")

    except Exception as exc:
        conn.rollback()
        print(f"❌ Error during game upsert: {exc}")
        raise
    finally:
        cur.close()
        conn.close()

    print("\n" + "=" * 55)
    print(f"SharpAPI Game Ingestion Summary ({effective_date}):")
    print(f"  • Games Inserted : {inserted_count}")
    print(f"  • Games Updated  : {updated_count}")
    print(f"  • Skipped (No DK): {skipped_count}")
    print(f"  • Total Ingested : {inserted_count + updated_count}")
    print("=" * 55)

    return inserted_count, updated_count


def main():
    parser = argparse.ArgumentParser(description="Insert/Upsert games from SharpAPI for today's date")
    parser.add_argument("--date", type=str, default=None, help="Target game date (YYYY-MM-DD), default: today")
    parser.add_argument("--sport", type=str, default=None, help="Filter by sport (MLB, CFB, NFL, etc.)")
    parser.add_argument("--dry-run", action="store_true", help="Preview matches without database writes")

    args = parser.parse_args()
    insert_sharpapi_games_for_date(
        target_date=args.date,
        target_sport=args.sport,
        dry_run=args.dry_run
    )


if __name__ == "__main__":
    main()
