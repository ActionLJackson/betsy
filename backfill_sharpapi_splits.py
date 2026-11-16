#!/usr/bin/env python3
"""
backfill_sharpapi_splits.py

Backfills missing betting splits (DraftKings, Circa Sports, BetMGM) in sports.data using SharpAPI.
Strict Rules & Strategy:
1. Queries candidate games from PostgreSQL sports.data that have missing DraftKings, Circa, or BetMGM splits.
2. Checks /api/v1/splits first for current or recent reported records.
3. Pre-discovers completed and upcoming events across leagues via /api/v1/events (with strict date matching).
4. If not found or missing requested books, queries the Splits History API:
   /api/v1/splits/history?event_id={eid}
   Paginates through history and captures the TRUE CLOSING RECORD right at kickoff (ts <= kickoff + 15 min).
5. Compares with what is currently stored in sports.data:
   - ONLY updates the DB if the DB field is NULL.
   - If the DB field is NOT NULL and differs from SharpAPI closing snapshot:
     - Prints the discrepancy to stdout.
     - Records the discrepancy (game id, date, sport, teams, column, DB value, Sharp value, event_id, cache_file)
       into a CSV file.
     - Leaves the DB value intact.
6. All full API responses (with complete history series) are cached in compressed .json.gz files in cache_sharpapi/.
7. Captures reported lines, odds, and volume data.
8. Logs all stdout/stderr to backfill_sharpapi_splits.log.
"""

import argparse
import csv
import datetime as dt
import gzip
import json
import os
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
import psycopg2


API_BASE_URL = "https://api.sharpapi.io/api/v1"

SUPPORTED_SPLITS_SPORTS = {"MLB", "CFB", "NCAAF", "NFL", "WNBA", "NBA", "NHL", "CBB", "NCAAB", "WCBB", "NCAAW", "UFC", "TEN"}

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

MLB_CODE_TO_NAME = {
    "ARI": "arizona diamondbacks", "ATL": "atlanta braves", "BAL": "baltimore orioles", "BOS": "boston red sox",
    "CHC": "chicago cubs", "CWS": "chicago white sox", "CIN": "cincinnati reds", "CLE": "cleveland guardians",
    "COL": "colorado rockies", "DET": "detroit tigers", "HOU": "houston astros", "KAN": "kansas city royals",
    "LAA": "los angeles angels", "LAD": "los angeles dodgers", "MIA": "miami marlins", "MIL": "milwaukee brewers",
    "MIN": "minnesota twins", "NYM": "new york mets", "NYY": "new york yankees", "OAK": "athletics",
    "PHI": "philadelphia phillies", "PIT": "pittsburgh pirates", "SDG": "san diego padres", "SFO": "san francisco giants",
    "SEA": "seattle mariners", "STL": "st. louis cardinals", "TAM": "tampa bay rays", "TEX": "texas rangers",
    "TOR": "toronto blue jays", "WAS": "washington nationals"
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

MLB_CODE_TO_NICK = {
    "ARI": "diamondbacks", "ATL": "braves", "BAL": "orioles", "BOS": "redsox",
    "CHC": "cubs", "CWS": "whitesox", "CIN": "reds", "CLE": "guardians",
    "COL": "rockies", "DET": "tigers", "HOU": "astros", "KAN": "royals",
    "LAA": "angels", "LAD": "dodgers", "MIA": "marlins", "MIL": "brewers",
    "MIN": "twins", "NYM": "mets", "NYY": "yankees", "OAK": "athletics",
    "PHI": "phillies", "PIT": "pirates", "SDG": "padres", "SFO": "giants",
    "SEA": "mariners", "STL": "cardinals", "TAM": "rays", "TEX": "rangers",
    "TOR": "bluejays", "WAS": "nationals"
}

LEAGUE_TO_SPORT = {
    "mlb": "MLB", "ncaaf": "CFB", "cfb": "CFB", "nfl": "NFL", "wnba": "WNBA",
    "nba": "NBA", "nhl": "NHL", "cfl": "CFL", "kbo": "KBO", "npb": "NPB",
    "ncaab": "CBB", "cbb": "CBB", "ncaaw": "WCBB", "wcbb": "WCBB",
    "atp": "TEN", "wta": "TEN", "davis_cup": "TEN", "itf": "TEN", "tennis": "TEN",
    "ufc": "UFC", "mma": "UFC", "bellator": "UFC", "pfl": "UFC",
    "soccer": "SOC", "mls": "SOC", "epl": "SOC"
}

SPORT_TO_LEAGUE = {
    "MLB": "mlb", "CFB": "ncaaf", "NCAAF": "ncaaf", "NFL": "nfl", "WNBA": "wnba",
    "NBA": "nba", "NHL": "nhl", "CBB": "ncaab", "NCAAB": "ncaab",
    "WCBB": "ncaaw", "NCAAW": "ncaaw", "CFL": "cfl", "UFC": "ufc", "TEN": "atp"
}


class DualLogger:
    """Tee logger to write output to stdout and logfile concurrently."""
    def __init__(self, log_filepath):
        self.terminal = sys.__stdout__
        log_path = Path(log_filepath)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_file = open(log_path, "a", encoding="utf-8")

    def write(self, message):
        self.terminal.write(message)
        self.log_file.write(message)
        self.log_file.flush()

    def flush(self):
        self.terminal.flush()
        self.log_file.flush()


def load_api_key():
    """Load SHARP_API_KEY from environment or .env.local without exposing it."""
    if os.environ.get("SHARP_API_KEY"):
        return os.environ.get("SHARP_API_KEY")
    candidates = [
        "/home/ubuntu/git/betsy/.env.local",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env.local"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env.local"),
        os.path.expanduser("~/.env.local"),
        ".env.local"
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
    """Connect to PostgreSQL sports database."""
    dsn = os.environ.get("SPORTS_DB_DSN")
    if dsn:
        return psycopg2.connect(dsn)
    try:
        return psycopg2.connect(dbname="sports", user="postgres", host="localhost", port=5432)
    except Exception:
        return psycopg2.connect(dbname="sports")


def clean_team_name(name):
    """Clean rankings, picks tags, and extra whitespace from team name."""
    if not name:
        return ""
    name = re.sub(r"^\(\d+\)\s*", "", name)
    name = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", name, flags=re.IGNORECASE)
    cleaned = name.strip()
    if cleaned.lower() == "miami florida":
        return "Miami FL"
    return cleaned


def get_mlb_code(name):
    """Translate MLB team name or nickname to standard 3-letter code."""
    if not name:
        return ""
    cleaned = clean_team_name(name)
    if cleaned.upper() in MLB_TEAMS.values():
        return cleaned.upper()
    prefix = cleaned.split()[0].upper()
    if prefix in MLB_TEAMS.values():
        return prefix
    for full_name, code in MLB_TEAMS.items():
        if cleaned.lower() == full_name.lower():
            return code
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


def values_differ(v1, v2):
    """Check if DB value and SharpAPI value differ significantly."""
    if v1 is None or v2 is None:
        return False
    try:
        # Compare as floats rounded to 2 decimals to avoid floating point precision noise
        return abs(float(v1) - float(v2)) > 1e-4
    except (ValueError, TypeError):
        return str(v1).strip() != str(v2).strip()


def cache_json_gz(cache_dir, filename, payload):
    """Saves raw JSON payload into a compressed .json.gz file."""
    try:
        target_dir = Path(cache_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        filepath = target_dir / filename
        with gzip.open(filepath, "wt", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        return str(filepath.resolve())
    except Exception as e:
        print(f"⚠️ Warning: Failed to cache {filename}: {e}")
        return ""


def fetch_live_splits_pool(api_key, cache_dir):
    """Fetch all current splits from /api/v1/splits and cache to .json.gz."""
    headers = {"X-API-Key": api_key}
    all_splits = []
    offset = 0
    while True:
        params = {"limit": 100, "offset": offset}
        try:
            resp = requests.get(f"{API_BASE_URL}/splits", headers=headers, params=params, timeout=15)
            if resp.status_code != 200:
                break
            payload = resp.json()
            items = payload.get("data") or []
            all_splits.extend(items)
            pagination = payload.get("pagination") or {}
            if pagination.get("has_more") and pagination.get("next_offset") is not None:
                offset = pagination.get("next_offset")
            else:
                break
        except Exception:
            break

    if all_splits:
        today_str = dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        cache_json_gz(cache_dir, f"splits_pool_{today_str}.json.gz", all_splits)

    return all_splits


def discover_recent_events(api_key):
    """
    Pre-queries /api/v1/events across key leagues (MLB, NCAAF, NFL, WNBA, NBA, NHL, UFC)
    to discover exact event IDs directly without guessing candidate variants.
    Paginates to capture all active upcoming and recent final events.
    """
    headers = {"X-API-Key": api_key}
    discovered = []
    leagues = ["mlb", "ncaaf", "nfl", "wnba", "nba", "nhl", "ufc"]
    for lg in leagues:
        for st in ["final", "upcoming"]:
            offset = 0
            while True:
                try:
                    r = requests.get(f"{API_BASE_URL}/events?league={lg}&status={st}&limit=100&offset={offset}", headers=headers, timeout=10)
                    if r.status_code != 200:
                        break
                    payload = r.json()
                    items = payload.get("data") or []
                    for item in items:
                        eid = item.get("id")
                        if eid:
                            m = re.search(r"(\d{4}-\d{2}-\d{2})", eid)
                            ev_date = m.group(1) if m else ""
                            discovered.append({
                                "id": eid,
                                "league": lg,
                                "date": ev_date,
                                "away": (item.get("away_team") or "").lower().strip(),
                                "home": (item.get("home_team") or "").lower().strip(),
                                "start_time": item.get("start_time") or item.get("completed_at")
                            })
                    pagination = payload.get("pagination") or {}
                    if pagination.get("has_more") and pagination.get("next_offset") is not None:
                        offset = pagination.get("next_offset")
                        if offset > 300:  # Safety cap per league/status
                            break
                    else:
                        break
                except Exception:
                    break
    return discovered


# In-memory lookup cache to prevent redundant API queries across games sharing events
_HISTORY_CACHE = {}


def fetch_closing_splits_for_eid(api_key, eid, game_date_eastern, cache_dir):
    """
    Query /api/v1/splits/history?event_id={eid} with pagination.
    Collects full history, caches it in .json.gz format, and extracts the TRUE CLOSING SNAPSHOT
    right at/before kickoff (ts <= kickoff_utc + 15 min).
    If cached .json.gz exists on disk, loads directly from disk cache without network call.
    """
    if eid in _HISTORY_CACHE:
        return _HISTORY_CACHE[eid]

    safe_eid = re.sub(r"[^A-Za-z0-9_\-\.]", "_", str(eid))
    expected_cache_file = Path(cache_dir) / f"splits_history_{safe_eid}.json.gz"
    cache_file = str(expected_cache_file.resolve()) if expected_cache_file.exists() else ""

    kickoff_utc = game_date_eastern.replace(tzinfo=ZoneInfo("America/New_York")).astimezone(ZoneInfo("UTC"))
    kickoff_buffer = kickoff_utc + dt.timedelta(minutes=15)

    all_records = []
    if expected_cache_file.exists():
        try:
            with gzip.open(expected_cache_file, "rt", encoding="utf-8") as f:
                cached_payload = json.load(f)
                all_records = cached_payload.get("data") or []
        except Exception:
            all_records = []

    if not all_records:
        headers = {"X-API-Key": api_key}
        try:
            cur_start = None
            # Fetch all snapshots from opening to closing
            for _ in range(15):
                params = {"event_id": eid, "limit": 200}
                if cur_start:
                    params["start_time"] = cur_start
                resp = requests.get(f"{API_BASE_URL}/splits/history", headers=headers, params=params, timeout=12)

                remaining = resp.headers.get("X-Ratelimit-Remaining")
                if remaining and int(remaining) < 5:
                    print(f"⚠️ Low SharpAPI Rate Limit remaining ({remaining}). Throttling 2s...")
                    time.sleep(2)

                if resp.status_code != 200:
                    break

                items = resp.json().get("data") or []
                if not items:
                    break

                all_records.extend(items)
                last_ts = items[-1].get("ts")
                if len(items) < 200 or last_ts == cur_start:
                    break
                cur_start = last_ts

            if not all_records:
                _HISTORY_CACHE[eid] = (None, None)
                return None, None

            # Cache complete lifecycle history into .json.gz file
            cache_payload = {
                "event_id": eid,
                "cached_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "record_count": len(all_records),
                "data": all_records
            }
            cache_file = cache_json_gz(cache_dir, f"splits_history_{safe_eid}.json.gz", cache_payload)
        except Exception as e:
            _HISTORY_CACHE[eid] = (None, None)
            return None, None

    if not all_records:
        _HISTORY_CACHE[eid] = (None, None)
        return None, None

    try:
        # Sort chronologically by timestamp first so the last item per book is genuinely the latest
        sorted_records = sorted(all_records, key=lambda r: r.get("ts") or "")
        # Filter for snapshots strictly before/at kickoff, falling back to kickoff_buffer
        pregame_strict = []
        pregame_records = []
        for x in sorted_records:
            ts_str = x.get("ts")
            if ts_str:
                try:
                    ts_dt = dt.datetime.fromisoformat(ts_str)
                    if ts_dt <= kickoff_utc:
                        pregame_strict.append(x)
                    if ts_dt <= kickoff_buffer:
                        pregame_records.append(x)
                except Exception:
                    pregame_records.append(x)
            else:
                pregame_records.append(x)

        # If all records occurred after kickoff_buffer, fall back to sorted_records
        records_to_use = pregame_strict if pregame_strict else (pregame_records if pregame_records else sorted_records)

        # Group pregame snapshots by book and pick the latest pregame snapshot for each book
        closing_by_book = {}
        for item in records_to_use:
            book = (item.get("book") or item.get("sportsbook") or "").lower()
            if book:
                closing_by_book[book] = item

        res = (closing_by_book, cache_file)
        _HISTORY_CACHE[eid] = res
        return res
    except Exception as e:
        _HISTORY_CACHE[eid] = (None, None)
        return None, None


def construct_possible_eids(sport, away_team, home_team, game_date):
    """Generate high-probability candidate SharpAPI event IDs (_b3 then _b2)."""
    norm_sport = sport.upper()
    lg = SPORT_TO_LEAGUE.get(norm_sport, norm_sport.lower())
    d_str = game_date.strftime("%Y-%m-%d")
    eids = []

    if norm_sport == "MLB":
        a_nick = MLB_CODE_TO_NICK.get(away_team) or re.sub(r"[^a-z0-9]", "", away_team.lower())
        h_nick = MLB_CODE_TO_NICK.get(home_team) or re.sub(r"[^a-z0-9]", "", home_team.lower())
        eids.extend([
            f"mlb_{h_nick}_{a_nick}_{d_str}_b3",
            f"mlb_{a_nick}_{h_nick}_{d_str}_b3",
            f"mlb_{h_nick}_{a_nick}_{d_str}_b2",
            f"mlb_{a_nick}_{h_nick}_{d_str}_b2",
        ])
    elif norm_sport in ("CFB", "NCAAF"):
        c_a = re.sub(r"[^a-z0-9]", "", clean_team_name(away_team).lower())
        c_h = re.sub(r"[^a-z0-9]", "", clean_team_name(home_team).lower())
        eids.extend([
            f"ncaaf_{c_h}_{c_a}_{d_str}_b3",
            f"ncaaf_{c_a}_{c_h}_{d_str}_b3",
            f"ncaaf_{c_h}_{c_a}_{d_str}_b2",
            f"ncaaf_{c_a}_{c_h}_{d_str}_b2",
        ])
    elif norm_sport == "NFL":
        c_a = re.sub(r"[^a-z0-9]", "", clean_team_name(away_team).lower().split()[-1])
        c_h = re.sub(r"[^a-z0-9]", "", clean_team_name(home_team).lower().split()[-1])
        eids.extend([
            f"nfl_{c_h}_{c_a}_{d_str}_b3",
            f"nfl_{c_a}_{c_h}_{d_str}_b3",
            f"nfl_{c_h}_{c_a}_{d_str}_b2",
            f"nfl_{c_a}_{c_h}_{d_str}_b2",
        ])
    else:
        c_a = re.sub(r"[^a-z0-9]", "", clean_team_name(away_team).lower())
        c_h = re.sub(r"[^a-z0-9]", "", clean_team_name(home_team).lower())
        eids.extend([
            f"{lg}_{c_h}_{c_a}_{d_str}_b3",
            f"{lg}_{c_a}_{c_h}_{d_str}_b3",
        ])

    return eids


def resolve_sharp_splits_for_game(api_key, sport, away_team, home_team, game_date, splits_pool, discovered_events, cache_dir):
    """
    Find splits using:
    1. Current live splits pool (if game is today/upcoming)
    2. Exact pre-discovered events map from /events (strictly matching date and teams)
    3. Targeted candidate event ID lookups in /splits/history
    """
    date_str = game_date.strftime("%Y-%m-%d")
    norm_sport = sport.upper()
    resolved_books = {}
    matched_eid = None
    cache_filepath = ""

    # 1. Check live splits pool first
    for s in splits_pool:
        s_eid = s.get("event_id") or ""
        s_book = (s.get("sportsbook") or s.get("book") or "").lower()
        if date_str in s_eid and s_book in ("draftkings", "circa", "betmgm"):
            s_away = s.get("away_team") or ""
            s_home = s.get("home_team") or ""
            matched = False
            if norm_sport == "MLB":
                if get_mlb_code(s_away) == away_team and get_mlb_code(s_home) == home_team:
                    matched = True
            else:
                if (clean_team_name(s_away).lower() in away_team.lower() or away_team.lower() in clean_team_name(s_away).lower()) and \
                   (clean_team_name(s_home).lower() in home_team.lower() or home_team.lower() in clean_team_name(s_home).lower()):
                    matched = True
            if matched:
                resolved_books[s_book] = s
                matched_eid = s_eid

    if "draftkings" in resolved_books and "circa" in resolved_books and "betmgm" in resolved_books:
        return resolved_books, matched_eid, cache_filepath

    # 2. Check pre-discovered events map (STRICT DATE MATCHING)
    target_league = "ncaaf" if norm_sport in ("CFB", "NCAAF") else norm_sport.lower()
    away_lookup = MLB_CODE_TO_NAME.get(away_team, away_team.lower()) if norm_sport == "MLB" else clean_team_name(away_team).lower()
    home_lookup = MLB_CODE_TO_NAME.get(home_team, home_team.lower()) if norm_sport == "MLB" else clean_team_name(home_team).lower()

    for ev in discovered_events:
        # STRICT: Must match target league and game date!
        if ev["league"] == target_league and (ev.get("date") == date_str or date_str in ev["id"]):
            e_a = ev["away"]
            e_h = ev["home"]
            matched = False
            if (away_lookup in e_a or e_a in away_lookup) and (home_lookup in e_h or e_h in home_lookup):
                matched = True
            elif (home_lookup in e_a or e_a in home_lookup) and (away_lookup in e_h or e_h in away_lookup):
                matched = True
            if matched:
                matched_eid = ev["id"]
                hist_data, cf = fetch_closing_splits_for_eid(api_key, matched_eid, game_date, cache_dir)
                if hist_data:
                    cache_filepath = cf
                    for book, snap in hist_data.items():
                        if book not in resolved_books and book in ("draftkings", "circa", "betmgm"):
                            resolved_books[book] = snap
                    if "draftkings" in resolved_books and "circa" in resolved_books and "betmgm" in resolved_books:
                        return resolved_books, matched_eid, cache_filepath
                break

    if resolved_books:
        return resolved_books, matched_eid, cache_filepath

    # 3. If still missing, query candidate event IDs
    possible_eids = construct_possible_eids(sport, away_team, home_team, game_date)
    for eid in possible_eids:
        hist_data, cf = fetch_closing_splits_for_eid(api_key, eid, game_date, cache_dir)
        if hist_data:
            matched_eid = eid
            cache_filepath = cf
            for book, snap in hist_data.items():
                if book not in resolved_books and book in ("draftkings", "circa", "betmgm"):
                    resolved_books[book] = snap
            if "draftkings" in resolved_books and "circa" in resolved_books and "betmgm" in resolved_books:
                break

    return resolved_books, matched_eid, cache_filepath


def parse_split_item(item):
    """Extract standard split percentage ints and line numbers from split or history record."""
    if not item:
        return {}

    sp = item.get("spread") or {}
    tot = item.get("total") or {}
    ml = item.get("moneyline") or {}

    sp_tix = to_percentage_int(sp.get("bets_pct", {}).get("away") if isinstance(sp.get("bets_pct"), dict) else None)
    sp_cash = to_percentage_int(sp.get("handle_pct", {}).get("away") if isinstance(sp.get("handle_pct"), dict) else None)
    sp_line = sp.get("home_line") or sp.get("home_odds") or sp.get("line")

    tot_tix = to_percentage_int(tot.get("bets_pct", {}).get("over") if isinstance(tot.get("bets_pct"), dict) else None)
    tot_cash = to_percentage_int(tot.get("handle_pct", {}).get("over") if isinstance(tot.get("handle_pct"), dict) else None)
    tot_line = tot.get("line")

    ml_tix = to_percentage_int(ml.get("bets_pct", {}).get("away") if isinstance(ml.get("bets_pct"), dict) else None)
    ml_cash = to_percentage_int(ml.get("handle_pct", {}).get("away") if isinstance(ml.get("handle_pct"), dict) else None)
    ml_line = ml.get("home_odds")

    return {
        "sp_tix": sp_tix, "sp_cash": sp_cash, "sp_line": sp_line,
        "tot_tix": tot_tix, "tot_cash": tot_cash, "tot_line": tot_line,
        "ml_tix": ml_tix, "ml_cash": ml_cash, "ml_line": ml_line,
        "raw_ts": item.get("ts") or item.get("fetched_at")
    }


def compare_and_backfill_game(cur, game_row, splits_data, matched_eid, cache_file, dry_run=False, fix_discrepancies=False):
    """
    Compares database row against SharpAPI splits data:
    - Updates the DB if the DB field is NULL (or also when it differs if fix_discrepancies=True).
    - If DB field is NOT NULL and differs from SharpAPI:
      - Returns discrepancy details for stdout printing and CSV recording.
      - Updates DB value to SharpAPI value when fix_discrepancies=True.
    Returns: (was_enriched, discrepancies_list, enriched_descriptions)
    """
    (
        db_id, sport, game_date, away_team, home_team,
        db_tix_dk, db_cash_dk, db_tix_dk_t, db_cash_dk_t, db_tix_dk_ml, db_cash_dk_ml,
        db_sp_dk, db_tot_dk, db_ml_dk,
        db_tix_circa, db_cash_circa, db_tix_circa_t, db_cash_circa_t, db_tix_circa_ml, db_cash_circa_ml,
        db_tix_mgm, db_cash_mgm, db_tix_mgm_t, db_cash_mgm_t, db_tix_mgm_ml, db_cash_mgm_ml,
        db_sp_mgm, db_tot_mgm, db_ml_mgm
    ) = game_row

    dk_split = parse_split_item(splits_data.get("draftkings"))
    circa_split = parse_split_item(splits_data.get("circa"))
    mgm_split = parse_split_item(splits_data.get("betmgm"))

    if not dk_split and not circa_split and not mgm_split:
        return False, [], []

    fields_to_update = {}
    discrepancies = []
    enriched_fields = []

    # Comparisons for DraftKings
    dk_mapping = [
        ("tickets_dk", db_tix_dk, dk_split.get("sp_tix")),
        ("cash_dk", db_cash_dk, dk_split.get("sp_cash")),
        ("tickets_dk_t", db_tix_dk_t, dk_split.get("tot_tix")),
        ("cash_dk_t", db_cash_dk_t, dk_split.get("tot_cash")),
        ("tickets_dk_ml", db_tix_dk_ml, dk_split.get("ml_tix")),
        ("cash_dk_ml", db_cash_dk_ml, dk_split.get("ml_cash")),
        ("line_spread_dk", db_sp_dk, dk_split.get("sp_line")),
        ("line_total_dk", db_tot_dk, dk_split.get("tot_line")),
        ("line_moneyline_dk", db_ml_dk, dk_split.get("ml_line")),
    ]

    for col, db_val, sharp_val in dk_mapping:
        if sharp_val is None:
            continue
        if db_val is None:
            enriched_fields.append(f"{col}: [NULL -> {sharp_val}]")
            fields_to_update[col] = sharp_val
        elif values_differ(db_val, sharp_val):
            if fix_discrepancies:
                enriched_fields.append(f"{col}: [{db_val} -> {sharp_val}]")
                fields_to_update[col] = sharp_val
            discrepancies.append({
                "db_id": db_id, "game_date": game_date.strftime("%Y-%m-%d %H:%M"),
                "sport": sport, "away_team": away_team, "home_team": home_team,
                "sportsbook": "draftkings", "column_name": col,
                "db_value": db_val, "sharp_value": sharp_val,
                "event_id": matched_eid or "", "cache_file": cache_file or ""
            })

    # Comparisons for Circa
    circa_mapping = [
        ("tickets_circa", db_tix_circa, circa_split.get("sp_tix")),
        ("cash_circa", db_cash_circa, circa_split.get("sp_cash")),
        ("tickets_circa_t", db_tix_circa_t, circa_split.get("tot_tix")),
        ("cash_circa_t", db_cash_circa_t, circa_split.get("tot_cash")),
        ("tickets_circa_ml", db_tix_circa_ml, circa_split.get("ml_tix")),
        ("cash_circa_ml", db_cash_circa_ml, circa_split.get("ml_cash")),
    ]

    for col, db_val, sharp_val in circa_mapping:
        if sharp_val is None:
            continue
        if db_val is None:
            enriched_fields.append(f"{col}: [NULL -> {sharp_val}]")
            fields_to_update[col] = sharp_val
        elif values_differ(db_val, sharp_val):
            if fix_discrepancies:
                enriched_fields.append(f"{col}: [{db_val} -> {sharp_val}]")
                fields_to_update[col] = sharp_val
            discrepancies.append({
                "db_id": db_id, "game_date": game_date.strftime("%Y-%m-%d %H:%M"),
                "sport": sport, "away_team": away_team, "home_team": home_team,
                "sportsbook": "circa", "column_name": col,
                "db_value": db_val, "sharp_value": sharp_val,
                "event_id": matched_eid or "", "cache_file": cache_file or ""
            })

    # Comparisons for BetMGM
    mgm_mapping = [
        ("tickets_mgm", db_tix_mgm, mgm_split.get("sp_tix")),
        ("cash_mgm", db_cash_mgm, mgm_split.get("sp_cash")),
        ("tickets_mgm_t", db_tix_mgm_t, mgm_split.get("tot_tix")),
        ("cash_mgm_t", db_cash_mgm_t, mgm_split.get("tot_cash")),
        ("tickets_mgm_ml", db_tix_mgm_ml, mgm_split.get("ml_tix")),
        ("cash_mgm_ml", db_cash_mgm_ml, mgm_split.get("ml_cash")),
        ("line_spread_mgm", db_sp_mgm, mgm_split.get("sp_line")),
        ("line_total_mgm", db_tot_mgm, mgm_split.get("tot_line")),
        ("line_moneyline_mgm", db_ml_mgm, mgm_split.get("ml_line")),
    ]

    for col, db_val, sharp_val in mgm_mapping:
        if sharp_val is None:
            continue
        if db_val is None:
            enriched_fields.append(f"{col}: [NULL -> {sharp_val}]")
            fields_to_update[col] = sharp_val
        elif values_differ(db_val, sharp_val):
            if fix_discrepancies:
                enriched_fields.append(f"{col}: [{db_val} -> {sharp_val}]")
                fields_to_update[col] = sharp_val
            discrepancies.append({
                "db_id": db_id, "game_date": game_date.strftime("%Y-%m-%d %H:%M"),
                "sport": sport, "away_team": away_team, "home_team": home_team,
                "sportsbook": "betmgm", "column_name": col,
                "db_value": db_val, "sharp_value": sharp_val,
                "event_id": matched_eid or "", "cache_file": cache_file or ""
            })

    was_enriched = len(fields_to_update) > 0

    if was_enriched and not dry_run:
        set_clauses = [f"{col} = %s" for col in fields_to_update.keys()]
        set_clauses.append("modified_at = CURRENT_TIMESTAMP")
        sql = f"UPDATE sports.data SET {', '.join(set_clauses)} WHERE id = %s;"
        params = list(fields_to_update.values()) + [db_id]
        cur.execute(sql, params)

    return was_enriched, discrepancies, enriched_fields


def backfill_splits(target_date=None, start_date=None, end_date=None, target_sport=None,
                    all_missing=False, dry_run=False, limit=None,
                    csv_filepath="discrepancies_sharpapi.csv",
                    cache_dir="cache_sharpapi",
                    log_filepath="backfill_sharpapi_splits.log",
                    resume=False, restart=False,
                    lookback_days=7, fix_discrepancies=False):
    """
    Main backfill orchestration function.
    Finds games needing splits backfill, compares with SharpAPI, enriches NULLs,
    logs discrepancies to CSV without overwriting DB, and caches all JSON payloads.
    Supports --resume to continue from existing CSV, --restart to start clean,
    and --lookback-days to scope missing sweep within SharpAPI's retention window.
    """
    # Setup Tee Logger to pipe stdout to log file
    dual_logger = DualLogger(log_filepath)
    sys.stdout = dual_logger
    sys.stderr = dual_logger

    api_key = load_api_key()
    if not api_key:
        print("❌ Error: SHARP_API_KEY could not be loaded from environment or .env.local.")
        sys.exit(1)

    print("=" * 70)
    print("SharpAPI Betting Splits Backfill & Reconciliation")
    print(f"  Mode           : {'🔍 DRY-RUN (Preview Only)' if dry_run else '🚀 LIVE (Update NULLs Only)'}")
    print(f"  Cache Dir      : {Path(cache_dir).resolve()}")
    print(f"  Discrepancy CSV: {Path(csv_filepath).resolve()}")
    print(f"  Log File       : {Path(log_filepath).resolve()}")
    print(f"  Resume Mode    : {'✅ Enabled' if resume else '❌ Disabled'}")
    print(f"  Restart Mode   : {'⚠️ Clean Restart' if restart else '❌ Disabled'}")
    if target_date:
        print(f"  Target Date    : {target_date}")
    elif start_date and end_date:
        print(f"  Date Range     : {start_date} to {end_date}")
    elif all_missing:
        print(f"  Scope          : Missing games in sports.data (DK, Circa, BetMGM) [Lookback: {lookback_days or 'All Time'} days]")
    if target_sport:
        print(f"  Sport          : {target_sport.upper()}")
    print("=" * 70)

    # Initialize CSV file with header if not exists
    csv_path = Path(csv_filepath)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    csv_fields = [
        "db_id", "game_date", "sport", "away_team", "home_team",
        "sportsbook", "column_name", "db_value", "sharp_value",
        "event_id", "cache_file"
    ]

    processed_ids = set()
    if restart:
        print("🔄 Restart flag set: Truncating discrepancy CSV and starting fresh...")
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            csv_writer_init = csv.DictWriter(f, fieldnames=csv_fields)
            csv_writer_init.writeheader()
    elif resume and csv_path.exists():
        try:
            with open(csv_path, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    gid = row.get("db_id")
                    if gid:
                        processed_ids.add(int(gid))
            print(f"⏩ Resume active: Found {len(processed_ids)} already-recorded games in CSV to skip.")
        except Exception as e:
            print(f"⚠️ Warning reading resume CSV: {e}")

    write_header = not csv_path.exists() or csv_path.stat().st_size == 0
    csv_file = open(csv_path, "a", newline="", encoding="utf-8")
    csv_writer = csv.DictWriter(csv_file, fieldnames=csv_fields)
    if write_header:
        csv_writer.writeheader()
        csv_file.flush()

    # 1. Fetch current live splits pool
    print("\n📦 Fetching current splits pool from SharpAPI...")
    splits_pool = fetch_live_splits_pool(api_key, cache_dir)
    print(f"✅ Loaded {len(splits_pool)} live split records into memory.")

    # 2. Pre-discover recent events across major leagues
    print("🔍 Discovering completed & upcoming events across leagues from SharpAPI...")
    discovered_events = discover_recent_events(api_key)
    print(f"✅ Pre-discovered {len(discovered_events)} events with exact event IDs.")

    # 3. Query target games from PostgreSQL
    conn = get_db_connection()
    conn.autocommit = False
    cur = conn.cursor()

    where_clauses = ["1=1"]
    params = []

    # Restrict to sports that US sportsbooks actually offer splits for
    supported_sports_sql = ", ".join([f"'{s}'" for s in SUPPORTED_SPLITS_SPORTS])
    where_clauses.append(f"UPPER(sport) IN ({supported_sports_sql})")

    if target_date:
        where_clauses.append("date::date = %s::date")
        params.append(target_date)
    elif start_date and end_date:
        where_clauses.append("date::date >= %s::date AND date::date <= %s::date")
        params.extend([start_date, end_date])
    elif all_missing:
        where_clauses.append("""(
            tickets_dk IS NULL OR cash_dk IS NULL OR
            tickets_circa IS NULL OR cash_circa IS NULL OR
            tickets_mgm IS NULL OR cash_mgm IS NULL
        )""")
        if lookback_days is not None:
            where_clauses.append("date >= CURRENT_DATE - INTERVAL '%s days'")
            params.append(int(lookback_days))

    if target_sport:
        where_clauses.append("(UPPER(sport) = %s OR LEFT(UPPER(sport), 3) = LEFT(%s, 3))")
        params.extend([target_sport.upper(), target_sport.upper()])

    limit_sql = f"LIMIT {int(limit)}" if limit else ""

    # ORDER BY date DESC, id DESC to sweep backwards from newest games as far back as possible
    query = f"""
        SELECT
            id, sport, date, away_team, home_team,
            tickets_dk, cash_dk, tickets_dk_t, cash_dk_t, tickets_dk_ml, cash_dk_ml,
            line_spread_dk, line_total_dk, line_moneyline_dk,
            tickets_circa, cash_circa, tickets_circa_t, cash_circa_t, tickets_circa_ml, cash_circa_ml,
            tickets_mgm, cash_mgm, tickets_mgm_t, cash_mgm_t, tickets_mgm_ml, cash_mgm_ml,
            line_spread_mgm, line_total_mgm, line_moneyline_mgm
        FROM sports.data
        WHERE {' AND '.join(where_clauses)}
        ORDER BY date DESC, id DESC
        {limit_sql};
    """

    cur.execute(query, params)
    games = cur.fetchall()
    print(f"\n🔍 Found {len(games)} candidate games in PostgreSQL sports.data to evaluate.")

    if not games:
        print("No games match the specified criteria.")
        cur.close()
        conn.close()
        csv_file.close()
        return

    total_scanned = 0
    total_enriched_games = 0
    total_discrepancy_games = 0
    total_discrepancy_items = 0

    print("\nStarting evaluation against SharpAPI Splits & History (sweeping backwards)...")

    try:
        for g in games:
            db_id, sport, game_date, away_team, home_team = g[0], g[1], g[2], g[3], g[4]
            total_scanned += 1

            if resume and db_id in processed_ids:
                if total_scanned % 50 == 0:
                    print(f"  ... skipped {total_scanned}/{len(games)} (already recorded in CSV)")
                continue

            splits_data, matched_eid, cache_file = resolve_sharp_splits_for_game(
                api_key, sport, away_team, home_team, game_date, splits_pool, discovered_events, cache_dir
            )

            if not splits_data:
                if total_scanned % 25 == 0:
                    d_str = game_date.strftime("%Y-%m-%d")
                    print(f"  ... scanned {total_scanned}/{len(games)} games (currently at {d_str})")
                continue

            was_enriched, discrepancies, enriched_fields = compare_and_backfill_game(
                cur, g, splits_data, matched_eid, cache_file, dry_run=dry_run, fix_discrepancies=fix_discrepancies
            )

            date_str = game_date.strftime("%Y-%m-%d %I:%M %p")
            books_found = ", ".join(splits_data.keys()).upper()

            # Report Enrichments
            if was_enriched:
                total_enriched_games += 1
                status_prefix = "🔍 [DRY-RUN ENRICH]" if dry_run else "💾 [ENRICHED NULLs]"
                print(f"\n{status_prefix} Game #{db_id} [{sport}] {away_team} @ {home_team} ({date_str}) [Books: {books_found}] (EID: {matched_eid}):")
                for ef in enriched_fields:
                    print(f"    ✅ {ef}")

            # Report & Record Discrepancies
            if discrepancies:
                total_discrepancy_games += 1
                total_discrepancy_items += len(discrepancies)
                print(f"\n⚠️  [DISCREPANCY DETECTED] Game #{db_id} [{sport}] {away_team} @ {home_team} ({date_str}) (EID: {matched_eid}):")
                for d in discrepancies:
                    print(f"    ⚡ [{d['sportsbook'].upper()}] {d['column_name']}: DB={d['db_value']} vs SharpAPI={d['sharp_value']}")
                    csv_writer.writerow(d)
                csv_file.flush()

            # Commit periodically to keep transactions short
            if not dry_run and was_enriched:
                conn.commit()

        if not dry_run:
            conn.commit()
            print("\n💾 All enriched NULL fields committed successfully to PostgreSQL.")
        else:
            conn.rollback()
            print("\n🔍 Dry-run complete. Database remained untouched.")

    except Exception as e:
        conn.rollback()
        print(f"❌ Error during backfill: {e}")
        raise
    finally:
        cur.close()
        conn.close()
        csv_file.close()

    print("\n" + "=" * 70)
    print("SharpAPI Splits Backfill & Reconciliation Summary:")
    print(f"  • Total games evaluated          : {total_scanned}")
    print(f"  • Games enriched (NULLs populated): {total_enriched_games}")
    print(f"  • Games with discrepancies        : {total_discrepancy_games}")
    print(f"  • Total discrepancy items recorded: {total_discrepancy_items}")
    print(f"  • Discrepancies CSV saved to      : {csv_filepath}")
    print(f"  • Raw history cached in           : {cache_dir}/*.json.gz")
    print(f"  • Full stdout log saved to        : {log_filepath}")
    print("=" * 70)


def main():
    parser = argparse.ArgumentParser(description="Backfill missing betting splits (DK, Circa, BetMGM) from SharpAPI")
    parser.add_argument("--date", type=str, default=None, help="Target specific date (YYYY-MM-DD)")
    parser.add_argument("--start-date", type=str, default=None, help="Start date (YYYY-MM-DD)")
    parser.add_argument("--end-date", type=str, default=None, help="End date (YYYY-MM-DD)")
    parser.add_argument("--sport", type=str, default=None, help="Filter by sport (MLB, CFB, NFL, etc.)")
    parser.add_argument("--all-missing", action="store_true", help="Scan all games missing DK, Circa, or BetMGM splits")
    parser.add_argument("--dry-run", action="store_true", help="Preview without writing to DB")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of games to evaluate")
    parser.add_argument("--csv", type=str, default="discrepancies_sharpapi.csv", help="CSV path for discrepancies")
    parser.add_argument("--cache-dir", type=str, default="cache_sharpapi", help="Directory for cached .json.gz responses")
    parser.add_argument("--log", type=str, default="backfill_sharpapi_splits.log", help="Log filepath for stdout")
    parser.add_argument("--resume", action="store_true", help="Resume backfill skipping games already evaluated in CSV")
    parser.add_argument("--restart", action="store_true", help="Clear discrepancy CSV and restart backfill from scratch")
    parser.add_argument("--lookback-days", type=int, default=7, help="Lookback window in days when scanning all missing (default: 7)")
    parser.add_argument("--no-lookback-limit", action="store_true", help="Disable lookback limit and scan entire historical DB")
    parser.add_argument("--fix-discrepancies", action="store_true", help="Use SharpAPI as source of truth and update discrepant DB values")

    args = parser.parse_args()

    # If no date filters passed, default to all-missing
    all_missing = args.all_missing or (not args.date and not args.start_date)
    lookback = None if args.no_lookback_limit else args.lookback_days

    backfill_splits(
        target_date=args.date,
        start_date=args.start_date,
        end_date=args.end_date,
        target_sport=args.sport,
        all_missing=all_missing,
        dry_run=args.dry_run,
        limit=args.limit,
        csv_filepath=args.csv,
        cache_dir=args.cache_dir,
        log_filepath=args.log,
        resume=args.resume,
        restart=args.restart,
        lookback_days=lookback,
        fix_discrepancies=args.fix_discrepancies
    )


if __name__ == "__main__":
    main()
