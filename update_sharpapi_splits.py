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
import argparse
import datetime as dt
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
import requests
import psycopg2
from dotenv import dotenv_values

API_BASE_URL = "https://api.sharpapi.io/api/v1"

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
    "nhl": "NHL",
    "cfl": "CFL",
    "kbo": "KBO",
    "npb": "NPB",
    "atp": "TEN",
    "wta": "TEN",
    "davis_cup": "TEN",
    "itf": "TEN"
}

SUPPORTED_LIVE_LEAGUES = {
    "mlb", "ncaaf", "cfb", "nfl", "wnba", "nba", "nhl", "cfl",
    "atp", "wta", "davis_cup", "itf"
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


def match_game_in_db(cur, sport, away_team, home_team, event_date, eid=None):
    """
    Find corresponding sports.data record matching sport, teams, and date.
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
    else:
        m_away = clean_team_name(away_team)
        m_home = clean_team_name(home_team)

    away_last = m_away.split()[-1] if " " in m_away else m_away
    home_last = m_home.split()[-1] if " " in m_home else m_home

    query = """
        SELECT id, sport, date::date, away_team, home_team, dk_id
        FROM sports.data
        WHERE (date::date = %s::date OR %s IS NULL)
          AND (UPPER(sport) = UPPER(%s) OR LEFT(UPPER(sport), 3) = LEFT(UPPER(%s), 3))
          AND (
            (away_team = %s AND home_team = %s)
            OR (away_team ILIKE %s AND home_team ILIKE %s)
            OR (away_team ILIKE %s AND home_team ILIKE %s)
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
        m_away, m_home,
        m_away, m_home,
        event_date
    ))
    return cur.fetchone()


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

        resp = requests.get(f"{API_BASE_URL}/splits", headers=headers, params=params, timeout=15)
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
            resp = requests.get(f"{API_BASE_URL}/odds", headers=headers, params=params, timeout=15)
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

    print(f"\n⚡ [Live In-Play Odds Pass] Scanning active games for {effective_date}...")
    sports_to_poll = ["baseball", "football", "basketball", "tennis", "hockey"]
    active_games_by_db_id = {}

    for sp in sports_to_poll:
        try:
            url = f"{API_BASE_URL}/gamestate/{sp}"
            r = requests.get(url, headers=headers, timeout=10)
            if r.status_code != 200:
                continue
            data = r.json().get("data", {}).get(sp, {})
            for eid, gstate in data.items():
                league = (gstate.get("league") or "").lower()
                if league not in SUPPORTED_LIVE_LEAGUES:
                    continue
                is_live = bool(gstate.get("is_live"))
                g_status = (gstate.get("status") or "").lower()
                if not is_live and g_status not in ("inprogress", "halftime", "break"):
                    continue

                sport = LEAGUE_TO_SPORT.get(league, league.upper())
                raw_away = gstate.get("away_team") or ""
                raw_home = gstate.get("home_team") or ""

                db_row = match_game_in_db(cur, sport, raw_away, raw_home, effective_date, eid=eid)
                if db_row:
                    db_id = db_row[0]
                    if db_id not in active_games_by_db_id:
                        active_games_by_db_id[db_id] = {
                            "db_id": db_id,
                            "sport": db_row[1],
                            "date": db_row[2],
                            "away": db_row[3],
                            "home": db_row[4],
                            "eid": eid,
                        }
        except Exception as e:
            print(f"⚠️ Error querying gamestate for {sp}: {e}")

    if not active_games_by_db_id:
        print("  No active in-play games found in gamestate matching today's board.")
        return 0

    print(f"  Found {len(active_games_by_db_id)} active games on today's board. Fetching live lines...")

    def fetch_event_live_odds(info):
        eid = info["eid"]
        try:
            r = requests.get(f"{API_BASE_URL}/odds?event_id={eid}&market=main", headers=headers, timeout=10)
            if r.status_code != 200:
                return None
            items = r.json().get("data") or []
        except Exception:
            return None

        spread_c = [o for o in items if o.get("is_live") and o.get("market_type") in SPREAD_MARKETS and o.get("selection_type") == "home"]
        total_c = [o for o in items if o.get("is_live") and o.get("market_type") in TOTAL_MARKETS and o.get("selection_type") == "over"]
        ml_c = [o for o in items if o.get("is_live") and o.get("market_type") in ML_MARKETS and o.get("selection_type") == "home"]

        sp_line, sp_juice, sp_book = get_best_market_line(spread_c)
        tot_line, tot_juice, tot_book = get_best_market_line(total_c)
        ml_line, ml_juice, ml_book = get_best_market_line(ml_c)
        chosen_book = sp_book or tot_book or ml_book

        return {
            "db_id": info["db_id"],
            "sport": info["sport"],
            "away": info["away"],
            "home": info["home"],
            "eid": info.get("eid"),
            "book": chosen_book,
            "live_spread": sp_line,
            "live_spread_juice": sp_juice,
            "live_total": tot_line,
            "live_total_juice": tot_juice,
            "live_moneyline": ml_juice,
        }

    with ThreadPoolExecutor(max_workers=6) as pool:
        odds_results = list(pool.map(fetch_event_live_odds, list(active_games_by_db_id.values())))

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
            r = requests.get(f"{API_BASE_URL}/gamestate/{sp}", headers=headers, timeout=10)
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

    target_leagues = ["mlb", "ncaaf", "nfl", "wnba", "nhl", "ufc", "cbb"]
    for lg in target_leagues:
        offset = 0
        while True:
            params = {"date": effective_date, "league": lg, "limit": 100, "offset": offset}
            try:
                r = requests.get(f"{API_BASE_URL}/events", headers=headers, params=params, timeout=12)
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
            r = requests.get(f"{API_BASE_URL}/odds/closing?event_id={eid}", headers=headers, timeout=10)
            if r.status_code != 200:
                return None
            books = r.json().get("data", {}).get("books", {})
            sp_j, tot_j, ml_j, sp_b, tot_b = None, None, None, None, None

            for b in book_prio:
                if b in books and sp_j is None:
                    odds = books[b].get("odds", [])
                    sp_odds = [o for o in odds if o.get("market_type") in ("spread", "run_line", "point_spread") and o.get("selection_type") == "home"]
                    if sp_odds:
                        exact = [o for o in sp_odds if target_sp is not None and abs(float(o.get("line") or 0) - float(target_sp)) < 0.01]
                        if exact:
                            sp_j = exact[0].get("odds_american")
                            sp_b = b
                        else:
                            closest = sorted(sp_odds, key=lambda o: abs(abs(float(o.get("line") or 1.5)) - 1.5))[0]
                            sp_j = closest.get("odds_american")
                            sp_b = b

            for b in book_prio:
                if b in books and tot_j is None:
                    odds = books[b].get("odds", [])
                    tot_odds = [o for o in odds if o.get("market_type") in ("total", "total_runs", "total_points") and o.get("selection_type") == "over"]
                    if tot_odds:
                        exact = [o for o in tot_odds if target_tot is not None and abs(float(o.get("line") or 0) - float(target_tot)) < 0.01]
                        if exact:
                            tot_j = exact[0].get("odds_american")
                            tot_b = b
                        else:
                            reasonable = [o for o in tot_odds if 5 <= float(o.get("line") or 0) <= 14]
                            if reasonable:
                                closest = sorted(reasonable, key=lambda o: abs(float(o.get("odds_american") or -110) - (-110)))[0]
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


def update_splits_and_odds(dry_run=False, target_date=None, target_sport=None, target_book=None, include_odds=True):
    """Main execution function to fetch SharpAPI splits/odds and update PostgreSQL."""
    api_key = load_api_key()
    if not api_key:
        print("❌ Error: SHARP_API_KEY could not be loaded from environment or .env.local.")
        sys.exit(1)

    print("🔑 Authenticated with SharpAPI key.")
    splits = fetch_splits(api_key, sport=target_sport, sportsbook=target_book)
    print(f"📦 Fetched {len(splits)} betting split records from SharpAPI.")

    if not splits:
        print("No split records returned.")
        return

    # Determine unique leagues in splits to query odds
    active_leagues = list(set(item.get("league") for item in splits if item.get("league")))
    odds_by_event = {}
    if include_odds and active_leagues:
        print(f"📈 Fetching live & main odds with juice for leagues: {', '.join(active_leagues)}...")
        odds_by_event = fetch_odds_for_leagues(api_key, active_leagues)
        print(f"✅ Cached odds for {len(odds_by_event)} event groups.")

    conn = get_db_connection()
    cur = conn.cursor()

    updated_counts = {"draftkings": 0, "circa": 0, "betmgm": 0, "odds_juice": 0}
    matched_ids = set()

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
        event_date = m.group(1) if m else (target_date or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d"))

        if target_date and event_date != target_date:
            continue

        db_row = match_game_in_db(cur, sport, raw_away, raw_home, event_date, eid=eid)
        if not db_row:
            print(f"  [MISS] [{book.upper()}] {eid} | {raw_away} @ {raw_home} on {event_date}")
            continue

        db_id, db_sport, db_date, db_away, db_home, db_dk_id = db_row
        matched_ids.add(db_id)

        # Parse split fields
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

        if book == "draftkings":
            query = """
                UPDATE sports.data
                SET tickets_dk = COALESCE(%s, tickets_dk),
                    cash_dk = COALESCE(%s, cash_dk),
                    tickets_dk_ml = COALESCE(%s, tickets_dk_ml),
                    cash_dk_ml = COALESCE(%s, cash_dk_ml),
                    tickets_dk_t = COALESCE(%s, tickets_dk_t),
                    cash_dk_t = COALESCE(%s, cash_dk_t),
                    line_spread_dk = COALESCE(%s, line_spread_dk),
                    line_moneyline_dk = COALESCE(%s, line_moneyline_dk),
                    line_total_dk = COALESCE(%s, line_total_dk),
                    sharpapi_id = COALESCE(sharpapi_id, %s),
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """
            params = (sp_tix, sp_cash, ml_tix, ml_cash, tot_tix, tot_cash,
                      home_spread_line, home_ml_line, total_line, eid, db_id)
            if not dry_run:
                cur.execute(query, params)
            updated_counts["draftkings"] += 1
            print(f"  [UPDATE DK] #{db_id} ({db_sport}) {db_away} @ {db_home} | ML: {ml_tix}%/{ml_cash}% | Spread: {sp_tix}%/{sp_cash}% | Total: {tot_tix}%/{tot_cash}%")

        elif book == "circa":
            query = """
                UPDATE sports.data
                SET tickets_circa = COALESCE(%s, tickets_circa),
                    cash_circa = COALESCE(%s, cash_circa),
                    tickets_circa_ml = COALESCE(%s, tickets_circa_ml),
                    cash_circa_ml = COALESCE(%s, cash_circa_ml),
                    tickets_circa_t = COALESCE(%s, tickets_circa_t),
                    cash_circa_t = COALESCE(%s, cash_circa_t),
                    sharpapi_id = COALESCE(sharpapi_id, %s),
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s;
            """
            params = (sp_tix, sp_cash, ml_tix, ml_cash, tot_tix, tot_cash, eid, db_id)
            if not dry_run:
                cur.execute(query, params)
            updated_counts["circa"] += 1
            print(f"  [UPDATE Circa] #{db_id} ({db_sport}) {db_away} @ {db_home} | ML: {ml_tix}%/{ml_cash}% | Spread: {sp_tix}%/{sp_cash}% | Total: {tot_tix}%/{tot_cash}%")

        elif book == "betmgm":
            query = """
                UPDATE sports.data
                SET tickets_mgm = COALESCE(%s, tickets_mgm),
                    cash_mgm = COALESCE(%s, cash_mgm),
                    tickets_mgm_ml = COALESCE(%s, tickets_mgm_ml),
                    cash_mgm_ml = COALESCE(%s, cash_mgm_ml),
                    tickets_mgm_t = COALESCE(%s, tickets_mgm_t),
                    cash_mgm_t = COALESCE(%s, cash_mgm_t),
                    line_spread_mgm = COALESCE(%s, line_spread_mgm),
                    line_moneyline_mgm = COALESCE(%s, line_moneyline_mgm),
                    line_total_mgm = COALESCE(%s, line_total_mgm),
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

            pre_spread_juice_mgm = None
            pre_total_juice_mgm = None
            pre_spread_line_mgm = None
            pre_total_line_mgm = None
            pre_ml_mgm = None

            spread_markets = ("spread", "run_line", "point_spread", "puck_line")
            total_markets = ("total", "total_runs", "total_points", "total_goals", "over_under")
            ml_markets = ("moneyline", "ml")

            for o in event_odds:
                o_book = o.get("sportsbook")
                o_market = o.get("market_type")
                o_sel = o.get("selection_type")
                o_line = o.get("line")
                o_juice = o.get("odds_american")
                is_live = bool(o.get("is_live"))
                is_main = bool(o.get("is_main_line", True))

                if is_live:
                    if o_market in spread_markets and o_sel == "home":
                        if live_spread is None or is_main:
                            live_spread = o_line
                            live_spread_juice = o_juice
                            live_book = o_book
                    elif o_market in total_markets and o_sel == "over":
                        if live_total is None or is_main:
                            live_total = o_line
                            live_total_juice = o_juice
                            if not live_book:
                                live_book = o_book
                    elif o_market in ml_markets and o_sel == "home":
                        if live_moneyline is None or is_main:
                            live_moneyline = o_juice
                            if not live_book:
                                live_book = o_book
                else:
                    if o_book == "betmgm":
                        if o_market in spread_markets and o_sel == "home":
                            if pre_spread_line_mgm is None or is_main:
                                pre_spread_line_mgm = o_line
                                pre_spread_juice_mgm = o_juice
                        elif o_market in total_markets and o_sel == "over":
                            if pre_total_line_mgm is None or is_main:
                                pre_total_line_mgm = o_line
                                pre_total_juice_mgm = o_juice
                        elif o_market in ml_markets and o_sel == "home":
                            if pre_ml_mgm is None or is_main:
                                pre_ml_mgm = o_juice

            odds_update_query = """
                UPDATE sports.data
                SET live_spread = COALESCE(%s, live_spread),
                    live_spread_juice = COALESCE(%s, live_spread_juice),
                    live_total = COALESCE(%s, live_total),
                    live_total_juice = COALESCE(%s, live_total_juice),
                    live_moneyline = COALESCE(%s, live_moneyline),
                    live_odds_book = COALESCE(%s, live_odds_book),
                    live_odds_updated_at = CASE WHEN %s IS NOT NULL THEN CURRENT_TIMESTAMP ELSE live_odds_updated_at END,
                    juice_spread_mgm = COALESCE(%s, juice_spread_mgm),
                    juice_total_mgm = COALESCE(%s, juice_total_mgm),
                    juice_moneyline_mgm = COALESCE(%s, juice_moneyline_mgm),
                    line_spread_mgm = COALESCE(%s, line_spread_mgm),
                    line_total_mgm = COALESCE(%s, line_total_mgm),
                    line_moneyline_mgm = COALESCE(%s, line_moneyline_mgm),
                    juice_spread = COALESCE(%s, juice_spread),
                    juice_total = COALESCE(%s, juice_total),
                    juice_moneyline = COALESCE(%s, juice_moneyline),
                    sharpapi_id = COALESCE(sharpapi_id, %s)
                WHERE id = %s;
            """
            odds_params = (
                live_spread, live_spread_juice, live_total, live_total_juice, live_moneyline, live_book,
                live_spread or live_moneyline,
                pre_spread_juice_mgm, pre_total_juice_mgm, pre_ml_mgm,
                pre_spread_line_mgm, pre_total_line_mgm, pre_ml_mgm,
                pre_spread_juice_mgm,
                pre_total_juice_mgm,
                pre_ml_mgm,
                eid,
                db_id
            )
            if not dry_run:
                cur.execute(odds_update_query, odds_params)
            updated_counts["odds_juice"] += 1
            if live_spread is not None or live_moneyline is not None:
                print(f"    ⚡ [LIVE ODDS] #{db_id} {live_book}: Spread {live_spread} ({live_spread_juice}), ML {live_moneyline}, Total {live_total} ({live_total_juice})")
            elif pre_spread_juice_mgm is not None:
                print(f"    🏷️ [JUICE] #{db_id} BetMGM: Spread {pre_spread_line_mgm} ({pre_spread_juice_mgm}), Total {pre_total_line_mgm} ({pre_total_juice_mgm})")

    live_in_play_count = 0
    closing_juice_count = 0
    if include_odds:
        live_in_play_count = enrich_live_in_play_odds(cur, api_key, target_date=target_date, dry_run=dry_run)
        closing_juice_count = enrich_closing_odds_and_juice(cur, api_key, target_date=target_date, dry_run=dry_run)

    cur.close()
    conn.close()

    print("\n" + "=" * 55)
    print("SharpAPI Betting Splits & Odds Ingestion Summary:")
    print(f"  • DraftKings updates    : {updated_counts['draftkings']}")
    print(f"  • Circa updates         : {updated_counts['circa']}")
    print(f"  • BetMGM updates        : {updated_counts['betmgm']}")
    print(f"  • Pre-game juice updates: {updated_counts['odds_juice']}")
    print(f"  • Live in-play updates  : {live_in_play_count}")
    print(f"  • Closing juice updates : {closing_juice_count}")
    print(f"  • Unique games enriched : {len(matched_ids) + live_in_play_count + closing_juice_count}")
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
