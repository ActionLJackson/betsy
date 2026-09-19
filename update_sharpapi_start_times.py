#!/usr/bin/env python3
"""
update_sharpapi_start_times.py

Fast, official start times & status synchronizer powered by SharpAPI (/api/v1/events).
Fetches accurate kickoff, first-pitch, and match start times across all sports 
(MLB, WNBA, CFB, NFL, Tennis, Soccer, etc.) and updates sports.data timestamps.

Usage:
    python update_sharpapi_start_times.py [--today] [--date YYYY-MM-DD] [--sport SPORT] [--force] [--dry-run]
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
    "ufc": "UFC",
    "mma": "UFC",
    "boxing": "BOX",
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
    """Normalize names: remove seeds/rankings, weight classes, trailing tags, and extra spaces."""
    if not name:
        return ""
    name = re.sub(r"^\(\d+\)\s*", "", name)
    name = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s*\(W\)$", "", name, flags=re.IGNORECASE)
    # Remove weight classes and card tags, e.g. (Lightweight, Main Card), (Bantamweight, Prelims)
    name = re.sub(r"\s*\([^)]*(?:weight|card|prelim|bout|round)[^)]*\)", "", name, flags=re.IGNORECASE)
    # Handle "Last, First" format
    if "," in name:
        parts = [p.strip() for p in name.split(",", 1)]
        if len(parts) == 2 and parts[0] and parts[1]:
            name = f"{parts[1]} {parts[0]}"
    # Remove dots and hyphens
    name = name.replace(".", "").replace("-", " ")
    return " ".join(name.split()).strip()


def parse_tennis_name(name):
    """Return set of normalized name variants for tennis player matching."""
    cleaned = clean_team_name(name)
    parts = cleaned.split()
    if not parts:
        return set()
    variants = {cleaned.lower()}
    
    # Handle "Last, First" format
    if "," in name:
        p = [x.strip() for x in name.split(",", 1)]
        variants.add(f"{p[1]} {p[0]}".lower())
        variants.add(f"{p[0]} {p[1]}".lower())
        variants.add(p[0].lower())
    
    # Last name only
    variants.add(parts[-1].lower())
    # First initial + Last name
    if len(parts) >= 2:
        variants.add(f"{parts[0][0]} {parts[-1]}".lower())
        variants.add(f"{parts[0]} {parts[-1]}".lower())
    return variants


def fetch_events_for_date(api_key, target_date, sport=None):
    """Fetch events from SharpAPI /api/v1/events for target_date."""
    headers = {"X-API-Key": api_key}
    all_events = []
    limit = 100
    offset = 0

    params = {"date": target_date, "limit": limit}
    if sport:
        s_lower = sport.lower()
        if s_lower in ("ufc", "mma"):
            params["league"] = "ufc"
        else:
            params["sport"] = s_lower

    while True:
        params["offset"] = offset
        try:
            r = requests.get(f"{API_BASE_URL}/events", headers=headers, params=params, timeout=15)
            if r.status_code != 200:
                print(f"Warning: /api/v1/events returned {r.status_code}: {r.text[:200]}")
                break
            res = r.json()
            items = res.get("data") or []
            if not items:
                break
            all_events.extend(items)
            
            pagination = res.get("pagination", {})
            if not pagination.get("has_more"):
                break
            next_offset = pagination.get("next_offset")
            if next_offset is None or next_offset <= offset:
                break
            offset = next_offset
        except Exception as e:
            print(f"Error querying /api/v1/events: {e}")
            break

    return all_events


def convert_utc_to_ny(utc_str):
    """Parse UTC ISO-8601 string and convert to NY local naive datetime."""
    if not utc_str:
        return None
    try:
        # Handle formats like 2026-09-18T23:35:00Z or +00:00
        utc_str = utc_str.replace("Z", "+00:00")
        dt_utc = dt.datetime.fromisoformat(utc_str)
        dt_ny = dt_utc.astimezone(NY_TZ)
        return dt_ny.replace(tzinfo=None)
    except Exception:
        return None


def match_event_to_db(db_games, event):
    """Match a SharpAPI event against the list of games from sports.data."""
    if event.get("event_type") == "outright":
        return None

    eid = (event.get("id") or "").lower()
    if eid.startswith("kalshi") or "_fut_" in eid or "future" in eid:
        return None

    # 1. Match by DraftKings ID if present on both sides
    ev_dk = str(event.get("external_ids", {}).get("draftkings") or "").strip()
    if ev_dk:
        for g in db_games:
            if g.get("matched"):
                continue
            g_dk = str(g.get("dk_id") or "").strip()
            g_dk_clean = re.sub(r"^[A-Za-z]+", "", g_dk)
            if g_dk and (g_dk == ev_dk or g_dk_clean == ev_dk):
                return g

    raw_away = event.get("away_team") or ""
    raw_home = event.get("home_team") or ""
    if not raw_away.strip() or not raw_home.strip():
        return None

    e_away = clean_team_name(raw_away)
    e_home = clean_team_name(raw_home)
    if len(e_away) < 2 or len(e_home) < 2:
        return None

    e_sport = (event.get("sport") or "").lower()
    e_league = (event.get("league") or "").lower()
    norm_sport = LEAGUE_TO_SPORT.get(e_league, LEAGUE_TO_SPORT.get(e_sport, e_sport.upper()))

    for g in db_games:
        if g.get("matched"):
            continue
        g_sport = (g["sport"] or "").upper()
        if g_sport != norm_sport and not (g_sport == "TEN" and e_sport == "tennis") and not (g_sport in ("UFC", "MMA") and norm_sport in ("UFC", "MMA")):
            continue

        db_away = clean_team_name(g["away_team"])
        db_home = clean_team_name(g["home_team"])
        if len(db_away) < 2 or len(db_home) < 2:
            continue

        if norm_sport == "MLB":
            e_away_code = MLB_TEAMS.get(event.get("away_team"), e_away)
            e_home_code = MLB_TEAMS.get(event.get("home_team"), e_home)
            if (db_away == e_away_code or db_away in e_away) and (db_home == e_home_code or db_home in e_home):
                return g

        elif norm_sport == "TEN":
            away_vars = parse_tennis_name(event.get("away_team"))
            home_vars = parse_tennis_name(event.get("home_team"))
            db_away_vars = parse_tennis_name(g["away_team"])
            db_home_vars = parse_tennis_name(g["home_team"])

            away_match = bool(away_vars.intersection(db_away_vars))
            home_match = bool(home_vars.intersection(db_home_vars))
            if away_match and home_match:
                return g
            # Also check reverse in case home/away was swapped
            if bool(away_vars.intersection(db_home_vars)) and bool(home_vars.intersection(db_away_vars)):
                return g

        elif norm_sport in ("UFC", "MMA", "BOX"):
            # Individual combat sports: check both standard and swapped fighter positions
            if ((db_away.lower() in e_away.lower() or e_away.lower() in db_away.lower()) and
                (db_home.lower() in e_home.lower() or e_home.lower() in db_home.lower())):
                return g
            if ((db_away.lower() in e_home.lower() or e_home.lower() in db_away.lower()) and
                (db_home.lower() in e_away.lower() or e_away.lower() in db_home.lower())):
                return g

        else:
            # Generic team name matching
            if (db_away.lower() in e_away.lower() or e_away.lower() in db_away.lower()) and \
               (db_home.lower() in e_home.lower() or e_home.lower() in db_home.lower()):
                return g

    return None


def run_start_times_update(target_date=None, sport_filter=None, force=False, dry_run=False):
    api_key = load_api_key()
    if not api_key:
        print("ERROR: SHARP_API_KEY could not be found.")
        sys.exit(1)

    if not target_date:
        target_date = dt.datetime.now(NY_TZ).strftime("%Y-%m-%d")

    target_dt = dt.datetime.strptime(target_date, "%Y-%m-%d").date()
    next_day_str = (target_dt + dt.timedelta(days=1)).strftime("%Y-%m-%d")

    print(f"⏱️ Fetching SharpAPI events for start times (Dates: {target_date} & {next_day_str} UTC, Sport: {sport_filter or 'ALL'})...")
    events = fetch_events_for_date(api_key, target_date, sport=sport_filter)

    # Also fetch next UTC day for evening events that roll over in UTC (e.g. UFC, West Coast CFB/MLB)
    next_events = fetch_events_for_date(api_key, next_day_str, sport=sport_filter)
    seen_ids = {e.get("id") for e in events if e.get("id")}
    for ne in next_events:
        nid = ne.get("id")
        if nid and nid not in seen_ids:
            st = ne.get("start_time")
            ny_st = convert_utc_to_ny(st)
            if ny_st and ny_st.strftime("%Y-%m-%d") == target_date:
                events.append(ne)
                seen_ids.add(nid)

    print(f"✅ Retrieved {len(events)} relevant events from SharpAPI.")

    conn = get_db_connection()
    cur = conn.cursor()

    query = """
        SELECT id, sport, date, away_team, home_team, status, is_final, sharpapi_id, dk_id
        FROM sports.data
        WHERE date::date = %s
    """
    params = [target_date]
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
            "sharpapi_id": r[7],
            "dk_id": r[8],
            "matched": False
        })

    print(f"📊 Found {len(db_games)} games in sports.data for {target_date}.")

    matched_count = 0
    updated_times = 0
    updated_statuses = 0

    update_query = """
        UPDATE sports.data
        SET date = CASE WHEN %s THEN %s ELSE date END,
            start_time_confirmed = CASE WHEN %s THEN TRUE ELSE start_time_confirmed END,
            status = CASE WHEN %s IS NOT NULL AND %s <> '' THEN %s ELSE status END,
            status_updated_at = CASE 
                WHEN %s IS NOT NULL AND %s <> '' AND (status IS DISTINCT FROM %s OR status_updated_at IS NULL)
                THEN CURRENT_TIMESTAMP ELSE status_updated_at END,
            sharpapi_id = COALESCE(sharpapi_id, %s),
            modified_at = CURRENT_TIMESTAMP
        WHERE id = %s;
    """

    matched_events = []

    # Pass 1: Match by exact DraftKings ID
    for g in db_games:
        raw_dk = str(g.get("dk_id") or "").strip()
        clean_dk = re.sub(r"^[A-Za-z]+", "", raw_dk)
        if not clean_dk:
            continue
        for ev in events:
            if ev.get("_matched"):
                continue
            ev_dk = str(ev.get("external_ids", {}).get("draftkings") or "").strip()
            if ev_dk and (ev_dk == clean_dk or ev_dk == raw_dk):
                ev["_matched"] = True
                g["matched"] = True
                matched_events.append((g, ev))
                break

    # Pass 2: Match remaining games by team / player names
    for ev in events:
        if ev.get("_matched"):
            continue
        matched = match_event_to_db(db_games, ev)
        if matched:
            matched["matched"] = True
            ev["_matched"] = True
            matched_events.append((matched, ev))

    for matched, ev in matched_events:
        matched_count += 1

        raw_start = ev.get("start_time")
        ny_start = convert_utc_to_ny(raw_start)
        ev_status = ev.get("status")
        ev_id = ev.get("id")

        # Normalize status to Betsy DB conventions: 'notstarted', 'inprogress', 'finished'
        norm_status = None
        if ev_status == "live":
            norm_status = "inprogress"
        elif ev_status == "final":
            norm_status = "finished"
        elif ev_status == "upcoming":
            norm_status = "notstarted"

        # Determine if date needs update:
        curr_dt = matched["date"]
        needs_time_update = False
        if ny_start:
            if force:
                needs_time_update = True
            elif curr_dt is None:
                needs_time_update = True
            elif curr_dt.strftime("%H:%M:%S") == "00:00:00" and ny_start.strftime("%H:%M:%S") != "00:00:00":
                needs_time_update = True
            elif abs((curr_dt - ny_start).total_seconds()) > 300:
                # Difference greater than 5 minutes
                needs_time_update = True

        needs_status_update = bool(norm_status and norm_status != matched["status"])
        needs_sharp_id_update = bool(ev_id and not matched.get("sharpapi_id"))

        if needs_time_update or needs_status_update or needs_sharp_id_update:
            if not dry_run:
                cur.execute(update_query, (
                    needs_time_update, ny_start,
                    needs_time_update,
                    norm_status, norm_status, norm_status,
                    norm_status, norm_status, norm_status,
                    ev_id,
                    matched["id"]
                ))
            if needs_time_update:
                updated_times += 1
            if needs_status_update:
                updated_statuses += 1

            time_str = ny_start.strftime('%Y-%m-%d %H:%M:%S EDT') if ny_start else 'Unchanged'
            print(f"  [START TIME] #{matched['id']} [{matched['sport']}] {matched['away_team']} @ {matched['home_team']} -> {time_str} | Status: {norm_status or matched['status']} | SharpID: {ev_id}")

    conn.close()
    print(f"\n🎉 Completed SharpAPI Start Times Update:")
    print(f"   • Matched Games: {matched_count}/{len(db_games)}")
    print(f"   • Start Times Updated: {updated_times}")
    print(f"   • Statuses Updated: {updated_statuses}")


def main():
    parser = argparse.ArgumentParser(description="Update game start times and status from SharpAPI.")
    parser.add_argument("--today", action="store_true", help="Update start times for today.")
    parser.add_argument("--date", type=str, default=None, help="Specific date YYYY-MM-DD.")
    parser.add_argument("--sport", type=str, default=None, help="Filter by sport (e.g. MLB, CFB, TEN).")
    parser.add_argument("--force", action="store_true", help="Force update times even if already non-zero.")
    parser.add_argument("--dry-run", action="store_true", help="Dry run without writing to DB.")
    args = parser.parse_args()

    run_start_times_update(
        target_date=args.date,
        sport_filter=args.sport,
        force=args.force,
        dry_run=args.dry_run
    )


if __name__ == "__main__":
    main()
