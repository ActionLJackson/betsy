#!/usr/bin/env python3
"""
update_sharpapi_splits.py

Ingests public betting splits (DraftKings, Circa Sports, BetMGM) and 
live / closing odds with juice from SharpAPI into PostgreSQL (sports.data).

Usage:
    python update_sharpapi_splits.py [--date YYYY-MM-DD] [--sportsbook BOOK] [--sport SPORT] [--dry-run]
"""

import os
import sys
import re
import time
import gzip
import json
import argparse
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
import requests
import psycopg2
from dotenv import dotenv_values

from sharpapi_proxy import get_sharpapi_proxy_url, sharpapi_get

API_BASE_URL = "https://api.sharpapi.io/api/v1"
DEFAULT_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache_sharpapi")
DEFAULT_LAKE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data_lake", "splits")

try:
    from nhl_team_map import normalize_nhl_team
except ImportError:
    normalize_nhl_team = None

# MLB Team translation map (Full names -> 3-letter codes)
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
    "ncaab": "CBB",
    "cbb": "CBB",
    "nhl": "NHL",
    "cfl": "CFL",
    "kbo": "KBO",
    "npb": "NPB",
    "ufc": "UFC",
    "mma": "UFC",
    "atp": "TEN",
    "wta": "TEN",
    "davis_cup": "TEN",
    "itf": "TEN",
    "soccer": "SOC",
    "mls": "SOC",
    "epl": "SOC",
    "ucl": "SOC",
}

SUPPORTED_LIVE_LEAGUES = {
    "mlb", "ncaaf", "cfb", "nfl", "wnba", "nba", "ncaab", "cbb", "nhl", "cfl",
    "ufc", "mma", "atp", "wta", "davis_cup", "itf", "mls", "epl"
}

EXCLUDED_ODDS_BOOKS = {"polymarket", "kalshi", "manifold", "predictit"}

LIVE_BOOK_PRIORITY = {
    "betmgm": 1,
    "draftkings": 2,
    "fanduel": 3,
    "ballybet": 4,
    "bovada": 5,
    "betway": 6,
    "pinnacle": 7,
    "betonline": 8,
    "onexbet": 9
}

SPREAD_MARKETS = ("spread", "run_line", "point_spread", "puck_line")
TOTAL_MARKETS = ("total", "total_runs", "total_points", "total_goals", "over_under")
ML_MARKETS = ("moneyline", "ml")


def load_api_key():
    """Find and return SHARP_API_KEY from env or .env.local without printing/exposing it."""
    # Check current env
    if os.environ.get("SHARP_API_KEY"):
        return os.environ.get("SHARP_API_KEY")

    # Search likely paths for .env.local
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
    raise RuntimeError("Could not connect to PostgreSQL sports database using any standard DSN.")


def clean_team_name(name):
    """Clean team rankings, pick metadata, and extraneous whitespace."""
    if not name:
        return ""
    # Remove rankings like (5), (#5), (#14) anywhere in the string
    name = re.sub(r"\s*\([#\d\w\s]+\)\s*", " ", name)
    name = re.sub(r"^\(\d+\)\s*", "", name)
    # Remove trailing picks/vsin tags
    name = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", name, flags=re.IGNORECASE)
    cleaned = name.strip()
    if cleaned.lower() == "miami florida":
        return "Miami FL"
    return cleaned


def get_mlb_code(name):
    """Translate full MLB team name to 3-letter abbreviation."""
    cleaned = clean_team_name(name)
    for full_name, code in MLB_TEAMS.items():
        if cleaned.lower() == full_name.lower() or full_name.lower() in cleaned.lower():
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


COLLEGE_SYNONYMS = {
    'utsa': 'texas-san antonio',
    'texas san antonio': 'texas-san antonio',
    'texas-san antonio': 'utsa',
    'uconn': 'connecticut',
    'connecticut': 'uconn',
    'umass': 'massachusetts',
    'massachusetts': 'umass',
    'miami oh': 'miami ohio',
    'miami (oh)': 'miami ohio',
    'miami fl': 'miami florida',
    'miami (fl)': 'miami florida',
}

COMMON_NICKNAMES = [
    'broncos', 'buckeyes', 'fighting illini', 'nittany lions', 'badgers', 'cyclones',
    'utes', 'rams', 'roadrunners', 'bulldogs', 'tigers', 'spartans', 'cornhuskers',
    'lobos', 'aggies', 'panthers', 'huskies', 'cowboys', 'mountaineers', 'beavers',
    'miners', 'aztecs', 'rockets', 'redhawks', 'minutemen', 'hornets', 'bobcats',
    'cardinals', 'runnin bulldogs', 'thundering herd', 'quakers', 'red foxes', 'blue hose',
    'pioneers', 'setters', 'chargers', 'big green', 'big red', 'wildcats', 'sycamores',
    'mountain hawks', 'golden bears', 'vulcans', 'fighting scots', 'golden eagles',
    'colonials', 'bison', 'eagles', 'chippewas', 'hurricanes', 'volunteers', 'commodores',
    'longhorns', 'razorbacks', 'rebels', 'gators', 'yellow jackets', 'tar heels',
    'demon deacons', 'blue devils', 'hokies', 'cavaliers', 'terrapins', 'blackhawks',
    'golden knights', 'oilers', 'canucks', 'sabres', 'bruins', 'flames', 'flyers',
    'penguins', 'predators', 'maple leafs', 'islanders', 'rangers', 'devils', 'lightning'
]


def load_team_translations_map(conn_or_cur):
    """Load persistent translation dictionary from sports.team_translations."""
    try:
        cur = conn_or_cur.cursor() if hasattr(conn_or_cur, 'cursor') else conn_or_cur
        cur.execute("SELECT UPPER(sport), raw_name, translated_name FROM sports.team_translations;")
        t_map = {}
        for sp, r_n, t_n in cur.fetchall():
            if r_n and t_n:
                t_map[(sp, r_n.lower().strip())] = t_n.strip()
                t_map[(sp, t_n.lower().strip())] = r_n.strip()
                # Also store explicit raw -> canonical mapping for seeding
                t_map[("CANONICAL", sp, r_n.lower().strip())] = t_n.strip()
        return t_map
    except Exception as e:
        print(f"Warning loading team translations: {e}")
        return {}


def canonicalize_dk_board_team(raw_name, sport, translations=None):
    """
    Convert a SharpAPI / DraftKings raw team name into Betsy's canonical board team name:
    - Checks sports.team_translations ('CANONICAL', sport, raw_name.lower()) first
    - MLB: 3-letter abbreviation (e.g. 'LAD', 'NYY')
    - NHL: City/Board name via normalize_nhl_team (e.g. 'Montreal', 'NY Rangers')
    - NFL / NBA / WNBA: Team nickname (e.g. 'Bills', 'Celtics', 'Trailblazers', '76ers')
    - CFB / CBB / UFC / TEN / SOC: Cleaned school/fighter/club name
    """
    if not raw_name:
        return ""
    norm_sport = (sport or "").upper().strip()
    cleaned = clean_team_name(raw_name)
    if translations:
        explicit = translations.get(("CANONICAL", norm_sport, cleaned.lower())) or translations.get(("CANONICAL", norm_sport, raw_name.lower().strip()))
        if explicit:
            return explicit

    if norm_sport == "MLB":
        return get_mlb_code(cleaned)
    if norm_sport in ("NHL", "HOCKEY") and normalize_nhl_team:
        return normalize_nhl_team(cleaned)
    if norm_sport in ("NFL", "NBA", "WNBA"):
        low = cleaned.lower()
        if "trail blazers" in low or "trailblazers" in low:
            return "Trailblazers"
        if "timberwolves" in low:
            return "Timberwolves"
        if "76ers" in low or "sixers" in low:
            return "76ers"
        return cleaned.split()[-1] if " " in cleaned else cleaned
    if norm_sport in ("UFC", "MMA") and cleaned.isupper():
        return cleaned.title()
    return cleaned


def fetch_events_metadata(api_key, leagues, target_date=None):
    """
    Fetch event start times and external IDs from SharpAPI /api/v1/events
    across active leagues so seeded DraftKings games get verified Eastern kickoff times.
    """
    headers = {"X-API-Key": api_key}
    meta_by_eid = {}
    eastern = ZoneInfo("America/New_York")
    dates_to_check = [target_date] if target_date else [
        dt.datetime.now(eastern).strftime("%Y-%m-%d"),
        (dt.datetime.now(eastern) + dt.timedelta(days=1)).strftime("%Y-%m-%d"),
    ]
    for d_str in dates_to_check:
        for lg in leagues:
            if not lg:
                continue
            try:
                params = {"date": d_str, "league": lg.lower(), "limit": 100}
                r = sharpapi_get(f"{API_BASE_URL}/events", headers=headers, params=params, timeout=12)
                if r.status_code != 200:
                    continue
                evs = r.json().get("data") or []
                for ev in evs:
                    eid = ev.get("id") or ev.get("canonical_event_id") or ev.get("event_id") or ""
                    if not eid:
                        continue
                    base_id = re.sub(r"_b\d+$", "", eid)
                    meta_by_eid[eid] = ev
                    meta_by_eid[base_id] = ev
            except Exception:
                continue
    return meta_by_eid


def parse_eastern_start_time(ev_meta_or_item, fallback_date_str):
    """
    Extract Eastern Time (naive datetime) and start_time_confirmed boolean from event metadata.
    """
    eastern = ZoneInfo("America/New_York")
    for key in ("start_time", "commence_time", "game_time", "scheduled_at", "date"):
        val = (ev_meta_or_item or {}).get(key)
        if not val or not isinstance(val, str) or len(val) < 10:
            continue
        try:
            iso = val.replace("Z", "+00:00")
            parsed_dt = dt.datetime.fromisoformat(iso)
            if parsed_dt.tzinfo is not None:
                est_dt = parsed_dt.astimezone(eastern).replace(tzinfo=None)
            else:
                est_dt = parsed_dt
            confirmed = (est_dt.time() != dt.time(0, 0))
            return est_dt, confirmed
        except Exception:
            continue
    try:
        d_obj = dt.date.fromisoformat(str(fallback_date_str)[:10])
        return dt.datetime.combine(d_obj, dt.time(0, 0)), False
    except Exception:
        now_est = dt.datetime.now(eastern).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        return now_est, False


def seed_dk_game_from_sharpapi(
    cur,
    sport,
    raw_away,
    raw_home,
    event_date,
    eid,
    ev_meta=None,
    translations=None,
    sp_tix=None,
    sp_cash=None,
    ml_tix=None,
    ml_cash=None,
    tot_tix=None,
    tot_cash=None,
    sp_line=None,
    ml_line=None,
    tot_line=None,
    dry_run=False,
):
    """
    Seeds a DraftKings baseline game from SharpAPI into sports.data (INSERT ... ON CONFLICT DO UPDATE)
    when the game is not yet present on the board.
    """
    norm_sport = (sport or "").upper().strip()
    if norm_sport in ("BOX", "BOXING", "CBASE"):
        return None

    c_away = canonicalize_dk_board_team(raw_away, norm_sport, translations=translations)
    c_home = canonicalize_dk_board_team(raw_home, norm_sport, translations=translations)
    if not c_away or not c_home:
        return None

    game_dt, st_confirmed = parse_eastern_start_time(ev_meta, event_date)
    ext_dk_id = (ev_meta or {}).get("external_event_id") or (ev_meta or {}).get("dk_id")
    dk_id_val = str(ext_dk_id) if ext_dk_id else eid

    if dry_run:
        print(f"  🌱 [DRY-RUN SEED DK] ({norm_sport}) {c_away} @ {c_home} on {game_dt} (eid={eid})")
        return (-1, norm_sport, game_dt.date(), c_away, c_home, dk_id_val)

    sql = """
        INSERT INTO sports.data (
            sport, date, start_time_confirmed, away_team, home_team,
            dk_id, sharpapi_id,
            tickets_dk, cash_dk, tickets_dk_ml, cash_dk_ml, tickets_dk_t, cash_dk_t,
            line_spread_dk, line_moneyline_dk, line_total_dk,
            close_spread_pk, close_ml_pk, close_total_pk,
            status, created_at, modified_at
        ) VALUES (
            %s, %s, %s, %s, %s,
            %s, %s,
            %s, %s, %s, %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s,
            'upcoming', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        )
        ON CONFLICT (home_team, away_team, date) DO UPDATE SET
            sharpapi_id = COALESCE(sports.data.sharpapi_id, EXCLUDED.sharpapi_id),
            dk_id = COALESCE(sports.data.dk_id, EXCLUDED.dk_id),
            start_time_confirmed = CASE WHEN EXCLUDED.start_time_confirmed IS TRUE THEN TRUE ELSE sports.data.start_time_confirmed END,
            tickets_dk = COALESCE(EXCLUDED.tickets_dk, sports.data.tickets_dk),
            cash_dk = COALESCE(EXCLUDED.cash_dk, sports.data.cash_dk),
            tickets_dk_ml = COALESCE(EXCLUDED.tickets_dk_ml, sports.data.tickets_dk_ml),
            cash_dk_ml = COALESCE(EXCLUDED.cash_dk_ml, sports.data.cash_dk_ml),
            tickets_dk_t = COALESCE(EXCLUDED.tickets_dk_t, sports.data.tickets_dk_t),
            cash_dk_t = COALESCE(EXCLUDED.cash_dk_t, sports.data.cash_dk_t),
            line_spread_dk = COALESCE(EXCLUDED.line_spread_dk, sports.data.line_spread_dk),
            line_moneyline_dk = COALESCE(EXCLUDED.line_moneyline_dk, sports.data.line_moneyline_dk),
            line_total_dk = COALESCE(EXCLUDED.line_total_dk, sports.data.line_total_dk),
            close_spread_pk = COALESCE(sports.data.close_spread_pk, EXCLUDED.close_spread_pk),
            close_ml_pk = COALESCE(sports.data.close_ml_pk, EXCLUDED.close_ml_pk),
            close_total_pk = COALESCE(sports.data.close_total_pk, EXCLUDED.close_total_pk),
            modified_at = CURRENT_TIMESTAMP
        RETURNING id, sport, date::date, away_team, home_team, dk_id;
    """
    try:
        cur.execute(
            sql,
            (
                norm_sport, game_dt, st_confirmed, c_away, c_home,
                dk_id_val, eid,
                sp_tix, sp_cash, ml_tix, ml_cash, tot_tix, tot_cash,
                sp_line, ml_line, tot_line,
                sp_line, ml_line, tot_line,
            ),
        )
        row = cur.fetchone()
        if row:
            save_team_translation(cur, norm_sport, raw_away, c_away)
            save_team_translation(cur, norm_sport, raw_home, c_home)
            print(f"  🌱 [SEEDED DK GAME] #{row[0]} ({norm_sport}) {c_away} @ {c_home} at {game_dt} (sharpapi_id={eid})")
            return row
    except Exception as exc:
        print(f"  ⚠️ Warning seeding DK game {c_away} @ {c_home} ({norm_sport}): {exc}")
    return None


def save_team_translation(conn_or_cur, sport, raw_name, translated_name, source='sharpapi'):
    """Record a newly resolved team alias in sports.team_translations."""
    if not raw_name or not translated_name or raw_name.strip().lower() == translated_name.strip().lower():
        return
    try:
        cur = conn_or_cur.cursor() if hasattr(conn_or_cur, 'cursor') else conn_or_cur
        cur.execute("""
            INSERT INTO sports.team_translations (sport, raw_name, translated_name, source, modified_at)
            VALUES (%s, %s, %s, %s, NOW())
            ON CONFLICT (sport, raw_name)
            DO UPDATE SET translated_name = EXCLUDED.translated_name, source = EXCLUDED.source, modified_at = NOW();
        """, (sport.upper().strip(), raw_name.strip(), translated_name.strip(), source))
    except Exception:
        pass


def normalize_team_for_matching(name, sport="CFB"):
    """Normalizes team names across State/ST, directions, nicknames, and school synonyms."""
    if not name:
        return ""
    n = name.strip().lower()
    # Replace hyphens with spaces
    n = n.replace("-", " ")
    # Rankings / seeds
    n = re.sub(r"\s*\([#\d\w\s]+\)\s*", " ", n)
    n = re.sub(r"^\(\d+\)\s*", "", n)
    # Common college State abbreviations
    n = re.sub(r"\bst\b", "state", n)
    # Common directions
    n = re.sub(r"\bw\b\.?", "western", n)
    n = re.sub(r"\be\b\.?", "eastern", n)
    n = re.sub(r"\bn\b\.?", "northern", n)
    n = re.sub(r"\bs\b\.?", "southern", n)
    n = re.sub(r"\bc\b\.?", "central", n)
    # Synonyms
    for k, v in COLLEGE_SYNONYMS.items():
        if k in n:
            n = n.replace(k, v)
    # Nicknames
    for nick in COMMON_NICKNAMES:
        n = re.sub(r"\b" + nick + r"\b", "", n)
    n = re.sub(r"[^a-z0-9\s]", "", n)
    return " ".join(n.split())


def match_game_in_db(cur, sport, away_team, home_team, event_date, eid=None, translations=None):
    """
    Find corresponding sports.data record matching sport, teams, and date.
    Uses multi-stage matching:
    1. Direct sharpapi_id or base ID match
    2. Exact / ILIKE / regex matching
    3. sports.team_translations dictionary
    4. Fuzzy school/team normalization (State/ST, directionals, nicknames)
    """
    if eid:
        cur.execute("""
            SELECT id, sport, date::date, away_team, home_team, dk_id
            FROM sports.data
            WHERE sharpapi_id = %s
               OR (sharpapi_id IS NOT NULL AND REGEXP_REPLACE(sharpapi_id, '_b[0-9]+$', '') = REGEXP_REPLACE(%s, '_b[0-9]+$', ''))
            LIMIT 1;
        """, (eid, eid))
        row = cur.fetchone()
        if row:
            return row

    norm_sport = sport.upper()
    if norm_sport == "MLB":
        m_away = get_mlb_code(away_team)
        m_home = get_mlb_code(home_team)
    elif norm_sport in ("NHL", "HOCKEY") and normalize_nhl_team:
        m_away = normalize_nhl_team(away_team)
        m_home = normalize_nhl_team(home_team)
    else:
        m_away = clean_team_name(away_team)
        m_home = clean_team_name(home_team)

    away_last = m_away.split()[-1] if " " in m_away else m_away
    home_last = m_home.split()[-1] if " " in m_home else m_home

    # Check translations map if provided
    t_away = translations.get((norm_sport, m_away.lower()), m_away) if translations else m_away
    t_home = translations.get((norm_sport, m_home.lower()), m_home) if translations else m_home

    query = """
        SELECT id, sport, date::date, away_team, home_team, dk_id
        FROM sports.data
        WHERE (date::date = %s::date OR %s IS NULL)
          AND (UPPER(sport) = UPPER(%s) OR LEFT(UPPER(sport), 3) = LEFT(UPPER(%s), 3))
          AND (
            (away_team = %s AND home_team = %s)
            OR (away_team ILIKE %s AND home_team ILIKE %s)
            OR (away_team ILIKE %s AND home_team ILIKE %s)
            OR (away_team = %s AND home_team = %s)
            OR (%s ILIKE ('%%' || away_team || '%%') AND %s ILIKE ('%%' || home_team || '%%'))
            OR (
                REGEXP_REPLACE(UPPER(away_team), '[^A-Z0-9]', '', 'g') = REGEXP_REPLACE(UPPER(%s), '[^A-Z0-9]', '', 'g')
                AND REGEXP_REPLACE(UPPER(home_team), '[^A-Z0-9]', '', 'g') = REGEXP_REPLACE(UPPER(%s), '[^A-Z0-9]', '', 'g')
            )
          )
        ORDER BY CASE WHEN date::date = %s::date THEN 0 ELSE 1 END, id ASC
        LIMIT 1;
    """
    cur.execute(query, (
        event_date, event_date,
        norm_sport, norm_sport,
        m_away, m_home,
        f"%{m_away}%", f"%{m_home}%",
        f"%{away_last}%", f"%{home_last}%",
        t_away, t_home,
        m_away, m_home,
        m_away, m_home,
        event_date
    ))
    row = cur.fetchone()
    if row:
        return row

    # Stage 4: Smart school / team normalization against candidate games for that sport and date
    cur.execute("""
        SELECT id, sport, date::date, away_team, home_team, dk_id
        FROM sports.data
        WHERE (date::date = %s::date OR %s IS NULL)
          AND (UPPER(sport) = UPPER(%s) OR LEFT(UPPER(sport), 3) = LEFT(UPPER(%s), 3));
    """, (event_date, event_date, norm_sport, norm_sport))
    candidates = cur.fetchall()

    norm_a = normalize_team_for_matching(m_away, norm_sport)
    norm_h = normalize_team_for_matching(m_home, norm_sport)

    for cand in candidates:
        c_id, c_sport, c_date, c_away, c_home, c_dk_id = cand
        cand_norm_a = normalize_team_for_matching(c_away, norm_sport)
        cand_norm_h = normalize_team_for_matching(c_home, norm_sport)

        away_match = (norm_a and cand_norm_a) and (norm_a in cand_norm_a or cand_norm_a in norm_a)
        home_match = (norm_h and cand_norm_h) and (norm_h in cand_norm_h or cand_norm_h in norm_h)

        if away_match and home_match:
            if translations is not None:
                translations[(norm_sport, m_away.lower())] = c_away
                translations[(norm_sport, m_home.lower())] = c_home
            save_team_translation(cur, norm_sport, m_away, c_away)
            save_team_translation(cur, norm_sport, m_home, c_home)
            return cand

    return None


def fetch_splits(api_key, sport=None, league=None, sportsbook=None):
    """Fetch all betting splits from SharpAPI."""
    headers = {"X-API-Key": api_key}
    all_data = []
    limit = 200
    offset = 0

    while True:
        params = {"limit": limit, "offset": offset}
        if sport and sport.lower() != "all":
            params["sport"] = sport.lower()
        if league and league.lower() != "all":
            params["league"] = league.lower()
        if sportsbook and sportsbook.lower() != "all":
            params["sportsbook"] = sportsbook.lower()

        resp = sharpapi_get(f"{API_BASE_URL}/splits", headers=headers, params=params, timeout=15)
        if resp.status_code != 200:
            print(f"⚠️ SharpAPI /splits returned HTTP {resp.status_code}: {resp.text[:200]}")
            break

        payload = resp.json()
        items = payload.get("data") or []
        all_data.extend(items)

        pagination = payload.get("pagination") or {}
        if pagination.get("has_more") and pagination.get("next_offset") is not None:
            offset = pagination.get("next_offset")
        else:
            break

    return all_data


def fetch_odds_for_leagues(api_key, leagues):
    """Fetch main market odds across requested leagues to capture juice & live odds."""
    headers = {"X-API-Key": api_key}
    odds_by_event = {}

    for league in leagues:
        params = {"league": league.lower(), "market": "main", "limit": 100}
        try:
            resp = sharpapi_get(f"{API_BASE_URL}/odds", headers=headers, params=params, timeout=15)
            if resp.status_code == 200:
                data = resp.json().get("data") or []
                for item in data:
                    eid = item.get("canonical_event_id") or item.get("event_id") or ""
                    # Strip trailing _b3 if present for clean grouping
                    base_id = re.sub(r"_b\d+$", "", eid)
                    odds_by_event.setdefault(base_id, []).append(item)
                    odds_by_event.setdefault(eid, []).append(item)
            elif resp.status_code == 403:
                # Dashboard selection restriction, fall back to querying without sportsbook filter
                pass
        except Exception as e:
            print(f"⚠️ Error fetching odds for league {league}: {e}")

    return odds_by_event


def get_best_market_line(candidates):
    """Pick the primary/main line from prioritized real sportsbooks, avoiding prediction markets."""
    if not candidates:
        return None, None, None
    valid = [c for c in candidates if (c.get("sportsbook") or "").lower() not in EXCLUDED_ODDS_BOOKS]
    if not valid:
        return None, None, None
    mains = [c for c in valid if c.get("is_main_line")]
    pool = mains if mains else valid

    def sort_key(c):
        b = (c.get("sportsbook") or "").lower()
        prio = LIVE_BOOK_PRIORITY.get(b, 20)
        try:
            j = float(c.get("odds_american") or -110)
            diff = abs(j - (-110))
        except (ValueError, TypeError):
            diff = 999
        return (prio, diff)

    best = sorted(pool, key=sort_key)[0]
    return best.get("line"), best.get("odds_american"), best.get("sportsbook")


def enrich_live_in_play_odds(cur, api_key, target_date=None, dry_run=False):
    """
    Pass 2: Fetch real-time live in-play odds for all active games across sports
    via SharpAPI gamestate and /odds?event_id={eid}&market=main.
    """
    headers = {"X-API-Key": api_key}
    effective_date = target_date or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    # Clear stale live odds for games that have ended today
    if not dry_run:
        cur.execute("""
            UPDATE sports.data
            SET live_spread = NULL,
                live_spread_juice = NULL,
                live_total = NULL,
                live_total_juice = NULL,
                live_moneyline = NULL,
                live_odds_book = NULL
            WHERE date::date = %s::date AND (is_final IS TRUE OR status = 'finished')
              AND (live_spread IS NOT NULL OR live_total IS NOT NULL OR live_moneyline IS NOT NULL);
        """, (effective_date,))

    print(f"\n⚡ [Live In-Play Odds Pass] Scanning active live odds for {effective_date}...")
    active_odds_by_eid = {}
    limit = 200
    offset = 0

    while True:
        try:
            params = {"is_live": "true", "limit": limit, "offset": offset}
            r = sharpapi_get(f"{API_BASE_URL}/odds", headers=headers, params=params, timeout=15)
            if r.status_code != 200:
                break
            payload = r.json()
            items = payload.get("data") or []
            for item in items:
                eid = item.get("canonical_event_id") or item.get("event_id") or ""
                base_id = re.sub(r"_b\d+$", "", eid)
                active_odds_by_eid.setdefault(base_id, []).append(item)
                if eid != base_id:
                    active_odds_by_eid.setdefault(eid, []).append(item)

            pagination = payload.get("pagination") or {}
            if pagination.get("has_more") and pagination.get("next_offset"):
                offset = pagination.get("next_offset")
            else:
                break
        except Exception as e:
            print(f"⚠️ Error fetching live in-play odds: {e}")
            break

    # Also check any in-progress games on today's board that have a sharpapi_id
    cur.execute("""
        SELECT id, sport, date, away_team, home_team, sharpapi_id, dk_id
        FROM sports.data
        WHERE date::date = %s::date
          AND (status IN ('inprogress', 'halftime') OR (date <= CURRENT_TIMESTAMP AND (is_final IS NOT TRUE OR is_final IS NULL)))
          AND sharpapi_id IS NOT NULL;
    """, (effective_date,))
    active_board_games = cur.fetchall()

    def fetch_board_game_live_odds(bg):
        s_id = bg[5]
        try:
            r = sharpapi_get(f"{API_BASE_URL}/odds?event_id={s_id}&market=main", headers=headers, timeout=10)
            if r.status_code == 200:
                return s_id, r.json().get("data") or []
        except Exception:
            pass
        return s_id, []

    if active_board_games:
        with ThreadPoolExecutor(max_workers=5) as pool:
            bg_results = list(pool.map(fetch_board_game_live_odds, active_board_games))
            for s_id, o_list in bg_results:
                if o_list:
                    base_id = re.sub(r"_b\d+$", "", s_id)
                    active_odds_by_eid.setdefault(base_id, []).extend(o_list)

    if not active_odds_by_eid:
        print("  No active in-play games with live odds found on today's board.")
        return 0

    print(f"  Loaded live odds across {len(active_odds_by_eid)} distinct events. Matching against today's board...")

    cur.execute("""
        SELECT id, sport, date, away_team, home_team, dk_id, sharpapi_id
        FROM sports.data
        WHERE date::date = %s::date AND (is_final IS NOT TRUE OR is_final IS NULL);
    """, (effective_date,))
    today_board = cur.fetchall()

    odds_results = []
    seen_db_ids = set()

    for eid, odds_list in active_odds_by_eid.items():
        sample = odds_list[0]
        ext_dk = sample.get("external_event_id")
        raw_away = sample.get("away_team") or ""
        raw_home = sample.get("home_team") or ""
        league = (sample.get("league") or "").lower()
        sport = LEAGUE_TO_SPORT.get(league, (sample.get("sport") or "").upper())

        matched_row = None

        # 1. Match by DraftKings external_event_id against dk_id
        if ext_dk:
            for tb in today_board:
                if tb[5] and str(ext_dk) in str(tb[5]):
                    matched_row = tb
                    break

        # 2. Match by sharpapi_id
        if not matched_row:
            for tb in today_board:
                if tb[6] and (eid in tb[6] or tb[6] in eid):
                    matched_row = tb
                    break

        # 3. Match using match_game_in_db
        if not matched_row and raw_away and raw_home:
            m_res = match_game_in_db(cur, sport, raw_away, raw_home, effective_date, eid=eid)
            if m_res:
                for tb in today_board:
                    if tb[0] == m_res[0]:
                        matched_row = tb
                        break

        if not matched_row:
            continue

        db_id = matched_row[0]
        if db_id in seen_db_ids:
            continue
        seen_db_ids.add(db_id)

        spread_c = [o for o in odds_list if o.get("is_live") and o.get("market_type") in SPREAD_MARKETS and o.get("selection_type") == "home"]
        total_c = [o for o in odds_list if o.get("is_live") and o.get("market_type") in TOTAL_MARKETS and o.get("selection_type") == "over"]
        ml_c = [o for o in odds_list if o.get("is_live") and o.get("market_type") in ML_MARKETS and o.get("selection_type") == "home"]

        sp_line, sp_juice, sp_book = get_best_market_line(spread_c)
        tot_line, tot_juice, tot_book = get_best_market_line(total_c)
        ml_line, ml_juice, ml_book = get_best_market_line(ml_c)
        chosen_book = sp_book or tot_book or ml_book

        odds_results.append({
            "db_id": db_id,
            "sport": matched_row[1],
            "away": matched_row[3],
            "home": matched_row[4],
            "eid": eid,
            "book": chosen_book,
            "live_spread": sp_line,
            "live_spread_juice": sp_juice,
            "live_total": tot_line,
            "live_total_juice": tot_juice,
            "live_moneyline": ml_juice,
        })

    update_count = 0
    update_sql = """
        UPDATE sports.data
        SET live_spread = %s,
            live_spread_juice = %s,
            live_total = %s,
            live_total_juice = %s,
            live_moneyline = %s,
            live_odds_book = %s,
            live_odds_updated_at = CURRENT_TIMESTAMP,
            sharpapi_id = COALESCE(sharpapi_id, %s)
        WHERE id = %s AND (is_final IS NOT TRUE OR is_final IS NULL);
    """

    for res in odds_results:
        if not res:
            continue
        db_id = res["db_id"]
        book = res["book"]
        sp_line = res["live_spread"]
        sp_juice = res["live_spread_juice"]
        tot_line = res["live_total"]
        tot_juice = res["live_total_juice"]
        ml_val = res["live_moneyline"]
        ev_id = res.get("eid")

        if sp_line is None and tot_line is None and ml_val is None:
            continue

        if not dry_run:
            cur.execute(update_sql, (sp_line, sp_juice, tot_line, tot_juice, ml_val, book, ev_id, db_id))
        update_count += 1

        parts = []
        if sp_line is not None:
            parts.append(f"Spread {sp_line:+g} ({sp_juice:+d})" if isinstance(sp_line, (int, float)) and isinstance(sp_juice, (int, float)) else f"Spread {sp_line} ({sp_juice})")
        if tot_line is not None:
            parts.append(f"Total {tot_line} ({tot_juice:+d})" if isinstance(tot_juice, (int, float)) else f"Total {tot_line} ({tot_juice})")
        if ml_val is not None:
            parts.append(f"ML {ml_val:+d}" if isinstance(ml_val, (int, float)) else f"ML {ml_val}")

        print(f"  ⚡ [LIVE IN-PLAY] #{db_id} [{res['sport']}] {res['away']} @ {res['home']} ({book or 'n/a'}) | {' | '.join(parts)}")

    print(f"✅ Enriched {update_count} games with live in-play lines.")
    return update_count


def enrich_closing_odds_and_juice(cur, api_key, target_date=None, dry_run=False):
    """
    Fetch and populate pre-game closing juice for spreads, totals, and moneylines
    using SharpAPI /odds/closing?event_id={eid} (prioritizing DraftKings, BetMGM, Bovada, etc.).
    """
    headers = {"X-API-Key": api_key}
    effective_date = target_date or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    # Find games on target date that are missing closing juice
    cur.execute("""
        SELECT id, sport, away_team, home_team, line_spread_dk, line_total_dk
        FROM sports.data
        WHERE date::date = %s::date
          AND (juice_spread IS NULL OR juice_total IS NULL OR juice_moneyline IS NULL)
        ORDER BY id;
    """, (effective_date,))
    missing_games = cur.fetchall()

    if not missing_games:
        return 0

    print(f"\n🏷️ [Closing Juice Pass] Resolving closing juice for {len(missing_games)} games on {effective_date}...")

    # Fetch event mappings from gamestate and events to resolve eids
    event_map = {}
    sports_to_scan = ["baseball", "football", "basketball", "tennis", "hockey"]
    for sp in sports_to_scan:
        try:
            r = sharpapi_get(f"{API_BASE_URL}/gamestate/{sp}", headers=headers, timeout=10)
            if r.status_code == 200:
                data = r.json().get("data", {}).get(sp, {})
                for eid, g in data.items():
                    lg = (g.get("league") or "").lower()
                    sport = LEAGUE_TO_SPORT.get(lg, lg.upper())
                    raw_a = g.get("away_team") or ""
                    raw_h = g.get("home_team") or ""
                    event_map[(sport, raw_a, raw_h)] = eid
        except Exception:
            pass

    target_leagues = ["mlb", "ncaaf", "nfl", "wnba", "nba", "nhl", "ufc", "cbb"]
    for lg in target_leagues:
        offset = 0
        while True:
            params = {"date": effective_date, "league": lg, "limit": 100, "offset": offset}
            try:
                r = sharpapi_get(f"{API_BASE_URL}/events", headers=headers, params=params, timeout=12)
                if r.status_code != 200:
                    break
                payload = r.json()
                evs = payload.get("data") or []
                if not evs:
                    break
                for ev in evs:
                    eid = ev.get("id") or ev.get("canonical_event_id")
                    ev_lg = (ev.get("league") or lg).lower()
                    sport = LEAGUE_TO_SPORT.get(ev_lg, ev_lg.upper())
                    raw_a = ev.get("away_team") or ""
                    raw_h = ev.get("home_team") or ""
                    if eid and raw_a and raw_h:
                        event_map[(sport, raw_a, raw_h)] = eid
                pagination = payload.get("pagination") or {}
                if not pagination.get("has_more") or not pagination.get("next_offset"):
                    break
                next_offset = pagination.get("next_offset")
                if next_offset <= offset:
                    break
                offset = next_offset
            except Exception:
                break

    tasks = []
    for g in missing_games:
        db_id, sport, away, home, target_sp, target_tot = g
        matched_eid = None
        for (e_sport, e_a, e_h), eid in event_map.items():
            if e_sport == sport:
                cleaned_a = clean_team_name(e_a)
                cleaned_h = clean_team_name(e_h)
                if sport == "MLB":
                    m_a = get_mlb_code(e_a)
                    m_h = get_mlb_code(e_h)
                    if (m_a == away and m_h == home) or (away in e_a and home in e_h):
                        matched_eid = eid
                        break
                elif sport == "NHL" and normalize_nhl_team:
                    m_a = normalize_nhl_team(e_a)
                    m_h = normalize_nhl_team(e_h)
                    if (m_a == away and m_h == home) or (away in e_a and home in e_h):
                        matched_eid = eid
                        break
                else:
                    if (cleaned_a.lower() in away.lower() or away.lower() in cleaned_a.lower()) and \
                       (cleaned_h.lower() in home.lower() or home.lower() in cleaned_h.lower()):
                        matched_eid = eid
                        break
        if matched_eid:
            tasks.append((db_id, sport, matched_eid, away, home, target_sp, target_tot))

    if not tasks:
        print("  No event mappings found for missing juice games.")
        return 0

    book_prio = ["draftkings", "betmgm", "bovada", "thescorebet", "betway", "pinnacle", "ballybet", "betonline", "onexbet"]

    def fetch_game_closing_juice(t):
        db_id, sport, eid, away, home, target_sp, target_tot = t
        try:
            r = sharpapi_get(f"{API_BASE_URL}/odds/closing?event_id={eid}", headers=headers, timeout=10)
            if r.status_code != 200:
                return None
            books = r.json().get("data", {}).get("books", {})
            sp_j, tot_j, ml_j, sp_b, tot_b = None, None, None, None, None

            for b in book_prio:
                if b in books and sp_j is None:
                    odds = books[b].get("odds", [])
                    sp_odds = [o for o in odds if o.get("market_type") in ("spread", "run_line", "point_spread") and o.get("selection_type") == "home"]
                    if sp_odds:
                        main_sp = [o for o in sp_odds if o.get("is_main_line") and -250 <= (o.get("odds_american") or 0) <= 250]
                        if main_sp:
                            sp_j = main_sp[0].get("odds_american")
                            sp_b = b
                        else:
                            exact = [o for o in sp_odds if target_sp is not None and abs(float(o.get("line") or 0) - float(target_sp)) < 0.01 and -250 <= (o.get("odds_american") or 0) <= 250]
                            if exact:
                                sp_j = exact[0].get("odds_american")
                                sp_b = b
                            else:
                                valid_sp = [o for o in sp_odds if -250 <= (o.get("odds_american") or 0) <= 250]
                                if valid_sp:
                                    closest = sorted(valid_sp, key=lambda o: abs((o.get("odds_american") or -110) - (-110)))[0]
                                    sp_j = closest.get("odds_american")
                                    sp_b = b

            for b in book_prio:
                if b in books and tot_j is None:
                    odds = books[b].get("odds", [])
                    tot_odds = [o for o in odds if o.get("market_type") in ("total", "total_runs", "total_points") and o.get("selection_type") == "over"]
                    if tot_odds:
                        main_tot = [o for o in tot_odds if o.get("is_main_line") and -250 <= (o.get("odds_american") or 0) <= 250]
                        if main_tot:
                            tot_j = main_tot[0].get("odds_american")
                            tot_b = b
                        else:
                            exact = [o for o in tot_odds if target_tot is not None and abs(float(o.get("line") or 0) - float(target_tot)) < 0.01 and -250 <= (o.get("odds_american") or 0) <= 250]
                            if exact:
                                tot_j = exact[0].get("odds_american")
                                tot_b = b
                            else:
                                valid_tot = [o for o in tot_odds if -250 <= (o.get("odds_american") or 0) <= 250]
                                if valid_tot:
                                    closest = sorted(valid_tot, key=lambda o: abs((o.get("odds_american") or -110) - (-110)))[0]
                                    tot_j = closest.get("odds_american")
                                    tot_b = b

            for b in book_prio:
                if b in books and ml_j is None:
                    odds = books[b].get("odds", [])
                    ml_odds = [o for o in odds if o.get("market_type") in ("moneyline", "ml") and o.get("selection_type") == "home"]
                    if ml_odds:
                        ml_j = ml_odds[0].get("odds_american")

            return (db_id, sport, away, home, sp_j, sp_b, tot_j, tot_b, ml_j, eid)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(fetch_game_closing_juice, tasks))

    update_count = 0
    for res in results:
        if not res:
            continue
        db_id, sport, away, home, sp_j, sp_b, tot_j, tot_b, ml_j, eid = res
        if sp_j is None and tot_j is None and ml_j is None:
            continue

        if not dry_run:
            cur.execute("""
                UPDATE sports.data
                SET juice_spread = COALESCE(juice_spread, %s),
                    juice_spread_dk = CASE WHEN %s = 'draftkings' THEN COALESCE(juice_spread_dk, %s) ELSE juice_spread_dk END,
                    juice_spread_mgm = CASE WHEN %s = 'betmgm' THEN COALESCE(juice_spread_mgm, %s) ELSE juice_spread_mgm END,
                    juice_total = COALESCE(juice_total, %s),
                    juice_total_dk = CASE WHEN %s = 'draftkings' THEN COALESCE(juice_total_dk, %s) ELSE juice_total_dk END,
                    juice_total_mgm = CASE WHEN %s = 'betmgm' THEN COALESCE(juice_total_mgm, %s) ELSE juice_total_mgm END,
                    juice_moneyline = COALESCE(juice_moneyline, %s),
                    sharpapi_id = COALESCE(sharpapi_id, %s),
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """, (sp_j, sp_b, sp_j, sp_b, sp_j, tot_j, tot_b, tot_j, tot_b, tot_j, ml_j, eid, db_id))
        update_count += 1
        print(f"  🏷️ [JUICE ENRICHED] #{db_id} [{sport}] {away} @ {home} | Spread: {sp_j} ({sp_b}) | Total: {tot_j} ({tot_b}) | ML: {ml_j}")

    print(f"✅ Enriched closing juice for {update_count} games.")
    return update_count


def append_live_split_to_history_cache(eid, item, book, cache_dir=DEFAULT_CACHE_DIR):
    """
    Appends the current polled /splits snapshot into cache_sharpapi/splits_history_{safe_eid}.json.gz
    so pre-game split trajectories (especially in the final 2h and 30m before kickoff) are always
    captured for velocity feature engineering.
    """
    if not eid or not book:
        return
    base_eid = re.sub(r"_b\d+$", "", str(eid))
    safe_eid = re.sub(r"[^A-Za-z0-9_\-\.]", "_", base_eid)
    cdir = Path(cache_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    cfile = cdir / f"splits_history_{safe_eid}.json.gz"

    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    ts_str = item.get("fetched_at") or item.get("ts") or now_iso
    snap = {
        "ts": ts_str,
        "book": book,
        "sportsbook": book,
        "spread": item.get("spread") or {},
        "total": item.get("total") or {},
        "moneyline": item.get("moneyline") or {},
    }

    existing = []
    if cfile.exists():
        try:
            with gzip.open(cfile, "rt", encoding="utf-8") as f:
                payload = json.load(f)
                existing = payload.get("data") or []
        except Exception:
            existing = []

    # Deduplicate by (book, minute-bucket timestamp)
    ts_bucket = str(ts_str)[:16]
    for r in existing:
        r_book = (r.get("book") or r.get("sportsbook") or "").lower()
        r_ts = str(r.get("ts") or r.get("timestamp") or "")[:16]
        if r_book == book and r_ts == ts_bucket:
            return

    existing.append(snap)
    out_payload = {
        "event_id": base_eid,
        "cached_at": now_iso,
        "record_count": len(existing),
        "data": existing,
    }
    try:
        with gzip.open(cfile, "wt", encoding="utf-8") as f:
            json.dump(out_payload, f)
    except Exception:
        pass


def update_splits_and_odds(dry_run=False, target_date=None, target_sport=None, target_book=None, include_odds=True):
    """Main execution function to fetch SharpAPI splits/odds and update PostgreSQL."""
    api_key = load_api_key()
    if not api_key:
        print("❌ Error: SHARP_API_KEY could not be loaded from environment or .env.local.")
        sys.exit(1)

    proxy_url = get_sharpapi_proxy_url()
    print(f"🔑 Authenticated with SharpAPI key. Proxy: {proxy_url or 'DIRECT (ProtonVPN CH not active yet)'}")
    splits = fetch_splits(api_key, sport=target_sport, sportsbook=target_book)
    print(f"📦 Fetched {len(splits)} betting split records from SharpAPI.")

    if not splits:
        print("No split records returned.")
        return

    # Determine unique leagues in splits to query odds & event start times
    active_leagues = list(set(item.get("league") for item in splits if item.get("league")))
    for std_lg in ("nba", "nhl", "nfl", "ncaaf", "ncaab", "mlb", "ufc"):
        if std_lg not in active_leagues and (not target_sport or std_lg == target_sport.lower()):
            active_leagues.append(std_lg)
    odds_by_event = {}
    if include_odds and active_leagues:
        print(f"📈 Fetching live & main odds with juice for leagues: {', '.join(active_leagues)}...")
        odds_by_event = fetch_odds_for_leagues(api_key, active_leagues)
        print(f"✅ Cached odds for {len(odds_by_event)} event groups.")

    events_meta = fetch_events_metadata(api_key, active_leagues, target_date=target_date)
    if events_meta:
        print(f"🗓️ Loaded start-time metadata for {len(events_meta)} event IDs.")

    conn = get_db_connection()
    cur = conn.cursor()
    translations = load_team_translations_map(cur)

    updated_counts = {"seeded_dk": 0, "draftkings": 0, "circa": 0, "betmgm": 0, "odds_juice": 0}
    matched_ids = set()
    today_str = dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    for item in splits:
        book = (item.get("sportsbook") or "").lower()
        league = (item.get("league") or "").lower()
        sport = LEAGUE_TO_SPORT.get(league, league.upper())
        raw_away = item.get("away_team") or ""
        raw_home = item.get("home_team") or ""
        eid = item.get("event_id") or ""
        if not raw_away.strip() or not raw_home.strip():
            continue
        if eid.lower().startswith("kalshi") or "_fut_" in eid.lower() or item.get("event_type") == "outright":
            continue

        # Extract date from event_id or fetched_at
        m = re.search(r"(\d{4}-\d{2}-\d{2})", eid)
        event_date = m.group(1) if m else (target_date or today_str)

        if target_date and event_date != target_date:
            continue

        # Parse split fields first so we can pass them if seeding a new DK baseline game
        spread = item.get("spread") or {}
        spread_handle_away = spread.get("handle_pct", {}).get("away") if isinstance(spread.get("handle_pct"), dict) else None
        spread_bets_away = spread.get("bets_pct", {}).get("away") if isinstance(spread.get("bets_pct"), dict) else None
        home_spread_line = spread.get("home_odds") or spread.get("home_line")

        total = item.get("total") or {}
        total_handle_over = total.get("handle_pct", {}).get("over") if isinstance(total.get("handle_pct"), dict) else None
        total_bets_over = total.get("bets_pct", {}).get("over") if isinstance(total.get("bets_pct"), dict) else None
        total_line = total.get("line")

        ml = item.get("moneyline") or {}
        ml_handle_away = ml.get("handle_pct", {}).get("away") if isinstance(ml.get("handle_pct"), dict) else None
        ml_bets_away = ml.get("bets_pct", {}).get("away") if isinstance(ml.get("bets_pct"), dict) else None
        home_ml_line = ml.get("home_odds")

        # Convert to 0-100 ints
        sp_cash = to_percentage_int(spread_handle_away)
        sp_tix = to_percentage_int(spread_bets_away)
        tot_cash = to_percentage_int(total_handle_over)
        tot_tix = to_percentage_int(total_bets_over)
        ml_cash = to_percentage_int(ml_handle_away)
        ml_tix = to_percentage_int(ml_bets_away)

        db_row = match_game_in_db(cur, sport, raw_away, raw_home, event_date, eid=eid, translations=translations)
        if not db_row:
            if book in ("draftkings", "consensus"):
                base_eid = re.sub(r"_b\d+$", "", eid)
                ev_meta = events_meta.get(eid) or events_meta.get(base_eid) or item
                db_row = seed_dk_game_from_sharpapi(
                    cur,
                    sport=sport,
                    raw_away=raw_away,
                    raw_home=raw_home,
                    event_date=event_date,
                    eid=eid,
                    ev_meta=ev_meta,
                    translations=translations,
                    sp_tix=sp_tix,
                    sp_cash=sp_cash,
                    ml_tix=ml_tix,
                    ml_cash=ml_cash,
                    tot_tix=tot_tix,
                    tot_cash=tot_cash,
                    sp_line=home_spread_line,
                    ml_line=home_ml_line,
                    tot_line=total_line,
                    dry_run=dry_run,
                )
                if db_row:
                    updated_counts["seeded_dk"] += 1
            if not db_row:
                print(f"  [MISS] [{book.upper()}] {eid} | {raw_away} @ {raw_home} on {event_date}")
                continue

        db_id, db_sport, db_date, db_away, db_home, db_dk_id = db_row
        matched_ids.add(db_id)

        # Save live snapshot to rolling history cache for velocity features
        if not dry_run and book in ("draftkings", "circa", "betmgm"):
            append_live_split_to_history_cache(eid, item, book)
        elif not dry_run and book == "consensus":
            append_live_split_to_history_cache(eid, item, "draftkings")

        from kickoff_cutoff import kicked_off_sql
        _ko_expr = kicked_off_sql(alias="sports.data")

        if book in ("draftkings", "consensus"):
            # Update DraftKings betting splits & lines for all matched games
            query = f"""
                UPDATE sports.data
                SET tickets_dk = CASE WHEN NOT {_ko_expr} OR tickets_dk IS NULL THEN COALESCE(%s, tickets_dk) ELSE tickets_dk END,
                    cash_dk = CASE WHEN NOT {_ko_expr} OR cash_dk IS NULL THEN COALESCE(%s, cash_dk) ELSE cash_dk END,
                    tickets_dk_ml = CASE WHEN NOT {_ko_expr} OR tickets_dk_ml IS NULL THEN COALESCE(%s, tickets_dk_ml) ELSE tickets_dk_ml END,
                    cash_dk_ml = CASE WHEN NOT {_ko_expr} OR cash_dk_ml IS NULL THEN COALESCE(%s, cash_dk_ml) ELSE cash_dk_ml END,
                    tickets_dk_t = CASE WHEN NOT {_ko_expr} OR tickets_dk_t IS NULL THEN COALESCE(%s, tickets_dk_t) ELSE tickets_dk_t END,
                    cash_dk_t = CASE WHEN NOT {_ko_expr} OR cash_dk_t IS NULL THEN COALESCE(%s, cash_dk_t) ELSE cash_dk_t END,
                    line_spread_dk = CASE WHEN NOT {_ko_expr} OR line_spread_dk IS NULL THEN COALESCE(%s, line_spread_dk) ELSE line_spread_dk END,
                    line_moneyline_dk = CASE WHEN NOT {_ko_expr} OR line_moneyline_dk IS NULL THEN COALESCE(%s, line_moneyline_dk) ELSE line_moneyline_dk END,
                    line_total_dk = CASE WHEN NOT {_ko_expr} OR line_total_dk IS NULL THEN COALESCE(%s, line_total_dk) ELSE line_total_dk END,
                    sharpapi_id = COALESCE(sharpapi_id, %s),
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """
            params = (
                sp_tix, sp_cash, ml_tix, ml_cash, tot_tix, tot_cash,
                home_spread_line, home_ml_line, total_line, eid, db_id
            )
            if not dry_run:
                cur.execute(query, params)
            updated_counts["draftkings"] += 1
            print(f"  [UPDATE DK] #{db_id} ({db_sport}) {db_away} @ {db_home} | Spread: {sp_tix}%/{sp_cash}% | ML: {ml_tix}%/{ml_cash}% | Total: {tot_tix}%/{tot_cash}%")

        elif book == "circa":
            # Circa splits come from VSiN browser feed unless missing; always link sharpapi_id
            query = """
                UPDATE sports.data
                SET sharpapi_id = COALESCE(sharpapi_id, %s),
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s AND (sharpapi_id IS NULL OR sharpapi_id = '');
            """
            if not dry_run:
                cur.execute(query, (eid, db_id))
            updated_counts["circa"] += 1
            print(f"  [LINK Circa] #{db_id} ({db_sport}) {db_away} @ {db_home} (sharpapi_id: {eid})")

        elif book == "betmgm":
            # Record BetMGM splits in sports.data for decision tree modeling (hidden from website UI)
            query = f"""
                UPDATE sports.data
                SET tickets_mgm = CASE WHEN NOT {_ko_expr} OR tickets_mgm IS NULL THEN COALESCE(%s, tickets_mgm) ELSE tickets_mgm END,
                    cash_mgm = CASE WHEN NOT {_ko_expr} OR cash_mgm IS NULL THEN COALESCE(%s, cash_mgm) ELSE cash_mgm END,
                    tickets_mgm_ml = CASE WHEN NOT {_ko_expr} OR tickets_mgm_ml IS NULL THEN COALESCE(%s, tickets_mgm_ml) ELSE tickets_mgm_ml END,
                    cash_mgm_ml = CASE WHEN NOT {_ko_expr} OR cash_mgm_ml IS NULL THEN COALESCE(%s, cash_mgm_ml) ELSE cash_mgm_ml END,
                    tickets_mgm_t = CASE WHEN NOT {_ko_expr} OR tickets_mgm_t IS NULL THEN COALESCE(%s, tickets_mgm_t) ELSE tickets_mgm_t END,
                    cash_mgm_t = CASE WHEN NOT {_ko_expr} OR cash_mgm_t IS NULL THEN COALESCE(%s, cash_mgm_t) ELSE cash_mgm_t END,
                    line_spread_mgm = CASE WHEN NOT {_ko_expr} OR line_spread_mgm IS NULL THEN COALESCE(%s, line_spread_mgm) ELSE line_spread_mgm END,
                    line_moneyline_mgm = CASE WHEN NOT {_ko_expr} OR line_moneyline_mgm IS NULL THEN COALESCE(%s, line_moneyline_mgm) ELSE line_moneyline_mgm END,
                    line_total_mgm = CASE WHEN NOT {_ko_expr} OR line_total_mgm IS NULL THEN COALESCE(%s, line_total_mgm) ELSE line_total_mgm END,
                    sharpapi_id = COALESCE(sharpapi_id, %s),
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """
            params = (sp_tix, sp_cash, ml_tix, ml_cash, tot_tix, tot_cash,
                      home_spread_line, home_ml_line, total_line, eid, db_id)
            if not dry_run:
                cur.execute(query, params)
            updated_counts["betmgm"] += 1
            print(f"  [UPDATE BetMGM] #{db_id} ({db_sport}) {db_away} @ {db_home} | ML: {ml_tix}% (cash: {ml_cash or '-'}) | Spread: {sp_tix}% | Total: {tot_tix}%")

        # Enrich Odds, Juice, and Live Lines for matched games
        base_eid = re.sub(r"_b\d+$", "", eid)
        event_odds = odds_by_event.get(eid) or odds_by_event.get(base_eid) or []
        if event_odds:
            live_spread = None
            live_spread_juice = None
            live_total = None
            live_total_juice = None
            live_moneyline = None
            live_book = None

            pre_spread_line_dk = None
            pre_spread_juice_dk = None
            pre_total_line_dk = None
            pre_total_juice_dk = None
            pre_ml_dk = None

            pre_spread_line_mgm = None
            pre_spread_juice_mgm = None
            pre_total_line_mgm = None
            pre_total_juice_mgm = None
            pre_ml_mgm = None

            best_spread_prio = 999
            best_spread_juice = None
            best_total_prio = 999
            best_total_juice = None
            best_ml_prio = 999
            best_ml_juice = None

            spread_markets = ("spread", "run_line", "point_spread", "puck_line")
            total_markets = ("total", "total_runs", "total_points", "total_goals", "over_under")
            ml_markets = ("moneyline", "ml")

            for o in event_odds:
                o_book = (o.get("sportsbook") or "").lower()
                o_market = (o.get("market_type") or "").lower()
                o_sel = (o.get("selection_type") or "").lower()
                o_line = o.get("line")
                o_juice = o.get("odds_american")
                is_live = bool(o.get("is_live"))
                is_main = (o.get("is_main_line") is True)
                is_reasonable_juice = (o_juice is not None and -250 <= o_juice <= 250)

                if is_live:
                    if o_market in spread_markets and o_sel == "home":
                        if is_main or (live_spread is None and is_reasonable_juice):
                            live_spread = o_line
                            live_spread_juice = o_juice
                            live_book = o_book
                    elif o_market in total_markets and o_sel == "over":
                        if is_main or (live_total is None and is_reasonable_juice):
                            live_total = o_line
                            live_total_juice = o_juice
                            if not live_book:
                                live_book = o_book
                    elif o_market in ml_markets and o_sel == "home":
                        if is_main or live_moneyline is None:
                            live_moneyline = o_juice
                            if not live_book:
                                live_book = o_book
                else:
                    if o_book == "draftkings":
                        if o_market in spread_markets and o_sel == "home":
                            if is_main:
                                pre_spread_line_dk = o_line
                                pre_spread_juice_dk = o_juice
                            elif is_reasonable_juice and (pre_spread_line_dk is None or abs(o_juice - (-110)) < abs((pre_spread_juice_dk or 9999) - (-110))):
                                pre_spread_line_dk = o_line
                                pre_spread_juice_dk = o_juice
                        elif o_market in total_markets and o_sel == "over":
                            if is_main:
                                pre_total_line_dk = o_line
                                pre_total_juice_dk = o_juice
                            elif is_reasonable_juice and (pre_total_line_dk is None or abs(o_juice - (-110)) < abs((pre_total_juice_dk or 9999) - (-110))):
                                pre_total_line_dk = o_line
                                pre_total_juice_dk = o_juice
                        elif o_market in ml_markets and o_sel == "home":
                            if pre_ml_dk is None or is_main:
                                pre_ml_dk = o_juice

                    if o_book == "betmgm":
                        if o_market in spread_markets and o_sel == "home":
                            if is_main:
                                pre_spread_line_mgm = o_line
                                pre_spread_juice_mgm = o_juice
                            elif is_reasonable_juice and (pre_spread_line_mgm is None or abs(o_juice - (-110)) < abs((pre_spread_juice_mgm or 9999) - (-110))):
                                pre_spread_line_mgm = o_line
                                pre_spread_juice_mgm = o_juice
                        elif o_market in total_markets and o_sel == "over":
                            if is_main:
                                pre_total_line_mgm = o_line
                                pre_total_juice_mgm = o_juice
                            elif is_reasonable_juice and (pre_total_line_mgm is None or abs(o_juice - (-110)) < abs((pre_total_juice_mgm or 9999) - (-110))):
                                pre_total_line_mgm = o_line
                                pre_total_juice_mgm = o_juice
                        elif o_market in ml_markets and o_sel == "home":
                            if pre_ml_mgm is None or is_main:
                                pre_ml_mgm = o_juice

                    prio = LIVE_BOOK_PRIORITY.get(o_book, 99)
                    if o_market in spread_markets and o_sel == "home" and is_reasonable_juice:
                        if prio < best_spread_prio or (is_main and best_spread_juice is None):
                            best_spread_prio = prio
                            best_spread_juice = o_juice
                    if o_market in total_markets and o_sel == "over" and is_reasonable_juice:
                        if prio < best_total_prio or (is_main and best_total_juice is None):
                            best_total_prio = prio
                            best_total_juice = o_juice
                    if o_market in ml_markets and o_sel == "home" and o_juice is not None:
                        if prio < best_ml_prio:
                            best_ml_prio = prio
                            best_ml_juice = o_juice

            odds_update_query = """
                UPDATE sports.data
                SET live_spread = COALESCE(%s, live_spread),
                    live_spread_juice = COALESCE(%s, live_spread_juice),
                    live_total = COALESCE(%s, live_total),
                    live_total_juice = COALESCE(%s, live_total_juice),
                    live_moneyline = COALESCE(%s, live_moneyline),
                    live_odds_book = COALESCE(%s, live_odds_book),
                    live_odds_updated_at = CASE WHEN %s IS NOT NULL THEN CURRENT_TIMESTAMP ELSE live_odds_updated_at END,
                    juice_spread_dk = COALESCE(%s, juice_spread_dk),
                    juice_total_dk = COALESCE(%s, juice_total_dk),
                    juice_spread_mgm = COALESCE(%s, juice_spread_mgm),
                    juice_total_mgm = COALESCE(%s, juice_total_mgm),
                    juice_moneyline_mgm = COALESCE(%s, juice_moneyline_mgm),
                    line_spread_mgm = COALESCE(%s, line_spread_mgm),
                    line_total_mgm = COALESCE(%s, line_total_mgm),
                    line_moneyline_mgm = COALESCE(%s, line_moneyline_mgm),
                    juice_spread = COALESCE(%s, %s, %s, juice_spread),
                    juice_total = COALESCE(%s, %s, %s, juice_total),
                    juice_moneyline = COALESCE(%s, %s, %s, juice_moneyline),
                    sharpapi_id = COALESCE(sharpapi_id, %s)
                WHERE id = %s;
            """
            odds_params = (
                live_spread, live_spread_juice, live_total, live_total_juice, live_moneyline, live_book,
                live_spread or live_moneyline,
                pre_spread_juice_dk, pre_total_juice_dk,
                pre_spread_juice_mgm, pre_total_juice_mgm, pre_ml_mgm,
                pre_spread_line_mgm, pre_total_line_mgm, pre_ml_mgm,
                pre_spread_juice_dk, pre_spread_juice_mgm, best_spread_juice,
                pre_total_juice_dk, pre_total_juice_mgm, best_total_juice,
                pre_ml_dk, pre_ml_mgm, best_ml_juice,
                eid,
                db_id
            )
            if not dry_run:
                cur.execute(odds_update_query, odds_params)
            updated_counts["odds_juice"] += 1
            if live_spread is not None or live_moneyline is not None:
                print(f"    ⚡ [LIVE ODDS] #{db_id} {live_book}: Spread {live_spread} ({live_spread_juice}), ML {live_moneyline}, Total {live_total} ({live_total_juice})")
            elif pre_spread_juice_dk is not None or pre_spread_juice_mgm is not None:
                bk_name = "DraftKings" if pre_spread_juice_dk is not None else "BetMGM"
                sp_j = pre_spread_juice_dk if pre_spread_juice_dk is not None else pre_spread_juice_mgm
                tot_j = pre_total_juice_dk if pre_total_juice_dk is not None else pre_total_juice_mgm
                print(f"    🏷️ [JUICE] #{db_id} {bk_name}: Spread juice ({sp_j}), Total juice ({tot_j})")

    # Also seed any upcoming DraftKings events from /odds that did not appear in /splits yet
    for base_eid, o_list in odds_by_event.items():
        if not o_list or "_b" in str(base_eid):
            continue
        dk_odds = [o for o in o_list if (o.get("sportsbook") or "").lower() == "draftkings" and not o.get("is_live")]
        if not dk_odds:
            continue
        sample = dk_odds[0]
        raw_away = (sample.get("away_team") or "").strip()
        raw_home = (sample.get("home_team") or "").strip()
        if not raw_away or not raw_home:
            continue
        lg = (sample.get("league") or "").lower()
        sport = LEAGUE_TO_SPORT.get(lg, (sample.get("sport") or lg).upper())
        m = re.search(r"(\d{4}-\d{2}-\d{2})", base_eid)
        ev_date = m.group(1) if m else (target_date or today_str)
        if target_date and ev_date != target_date:
            continue
        existing_row = match_game_in_db(cur, sport, raw_away, raw_home, ev_date, eid=base_eid, translations=translations)
        if existing_row:
            continue
        sp_line_dk, tot_line_dk, ml_line_dk = None, None, None
        for o in dk_odds:
            mkt = (o.get("market_type") or "").lower()
            sel = (o.get("selection_type") or "").lower()
            if mkt in SPREAD_MARKETS and sel == "home" and (o.get("is_main_line") or sp_line_dk is None):
                sp_line_dk = o.get("line")
            elif mkt in TOTAL_MARKETS and sel == "over" and (o.get("is_main_line") or tot_line_dk is None):
                tot_line_dk = o.get("line")
            elif mkt in ML_MARKETS and sel == "home" and (o.get("is_main_line") or ml_line_dk is None):
                ml_line_dk = o.get("odds_american")
        ev_meta = events_meta.get(base_eid) or sample
        seeded = seed_dk_game_from_sharpapi(
            cur,
            sport=sport,
            raw_away=raw_away,
            raw_home=raw_home,
            event_date=ev_date,
            eid=base_eid,
            ev_meta=ev_meta,
            translations=translations,
            sp_line=sp_line_dk,
            ml_line=ml_line_dk,
            tot_line=tot_line_dk,
            dry_run=dry_run,
        )
        if seeded:
            updated_counts["seeded_dk"] += 1
            matched_ids.add(seeded[0])

    live_in_play_count = 0
    closing_juice_count = 0
    if include_odds:
        live_in_play_count = enrich_live_in_play_odds(cur, api_key, target_date=target_date, dry_run=dry_run)
        closing_juice_count = enrich_closing_odds_and_juice(cur, api_key, target_date=target_date, dry_run=dry_run)

    cur.close()
    conn.close()

    # Refresh split histories & compute velocity features (velocity_sp_gap_30m, velocity_sp_gap_2h, accel_sp_gap)
    # for games approaching kickoff (within 3 hours of game time)
    if not dry_run:
        try:
            from sync_splits_lake_and_features import sync_games_to_lake_and_features
            print("\n🌊 [Near-Kickoff Split History & Velocity Sync] Refreshing split histories & velocity features...")
            sync_games_to_lake_and_features(
                target_date=target_date,
                lookback_days=2,
                sport_filter=target_sport,
                near_kickoff_only=True,
            )
        except Exception as vel_err:
            print(f"⚠️ Warning syncing near-kickoff split histories & velocity features: {vel_err}")

    print("\n" + "=" * 55)
    print("SharpAPI Betting Splits & Odds Ingestion Summary:")
    print(f"  • DraftKings games seeded: {updated_counts['seeded_dk']}")
    print(f"  • DraftKings updates     : {updated_counts['draftkings']}")
    print(f"  • Circa updates          : {updated_counts['circa']}")
    print(f"  • BetMGM updates         : {updated_counts['betmgm']}")
    print(f"  • Pre-game juice updates : {updated_counts['odds_juice']}")
    print(f"  • Live in-play updates   : {live_in_play_count}")
    print(f"  • Closing juice updates  : {closing_juice_count}")
    print(f"  • Unique games enriched  : {len(matched_ids) + live_in_play_count + closing_juice_count}")
    print("=" * 55)


def main():
    parser = argparse.ArgumentParser(description="Update DraftKings, Circa, BetMGM splits & odds via SharpAPI")
    parser.add_argument("--date", type=str, default=None, help="Target game date (YYYY-MM-DD), default: today")
    parser.add_argument("--sport", type=str, default=None, help="Filter by sport (baseball, football, basketball, etc.)")
    parser.add_argument("--sportsbook", type=str, default=None, help="Filter by sportsbook (draftkings, circa, betmgm)")
    parser.add_argument("--no-odds", action="store_true", help="Skip fetching live/pre-match odds and juice")
    parser.add_argument("--dry-run", action="store_true", help="Preview matches without database writes")

    args = parser.parse_args()
    update_splits_and_odds(
        dry_run=args.dry_run,
        target_date=args.date,
        target_sport=args.sport,
        target_book=args.sportsbook,
        include_odds=not args.no_odds
    )


if __name__ == "__main__":
    main()
