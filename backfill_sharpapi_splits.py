#!/usr/bin/env python3
"""
backfill_sharpapi_splits.py

Backfills missing betting splits (DraftKings and Circa) in sports.data using SharpAPI.
Data Flow & Strategy:
1. Queries candidate games from PostgreSQL sports.data that have missing DraftKings or Circa split data.
2. Checks /api/v1/splits first for current or recent reported records.
3. If not found or missing requested books, queries the Splits History API:
   /api/v1/splits/history?event_id={eid}
   Takes the LAST REPORTED RECORD (latest snapshot) for each sportsbook (draftkings, circa).
4. Compares with what is currently stored in sports.data:
   - In --dry-run mode:
     - If DB is NULL: reports what would be enriched.
     - If DB is not NULL and values differ: reports [DISCREPANCY] DB vs SharpAPI without DB writes.
   - In live mode (without --dry-run):
     - If DB is NULL: enriches the DB with the SharpAPI values.
     - If DB is not NULL and values differ: reports [DISCREPANCY UPDATED] and updates the DB with SharpAPI values.
5. Captures reported lines, odds, and volume data.
6. Archives all raw JSON responses as .gz files in ~/tmp/ and appends them to ~/tmp/responses/sharpapi_responses.tar.gz.
"""

import argparse
import datetime as dt
import gzip
import json
import os
import re
import sys
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo
import requests
import psycopg2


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
    "mlb": "MLB", "ncaaf": "CFB", "cfb": "CFB", "nfl": "NFL", "wnba": "WNBA",
    "nba": "NBA", "nhl": "NHL", "cfl": "CFL", "kbo": "KBO", "npb": "NPB",
    "atp": "TEN", "wta": "TEN", "davis_cup": "TEN", "itf": "TEN", "tennis": "TEN",
    "ufc": "UFC", "mma": "UFC", "bellator": "UFC", "pfl": "UFC",
    "soccer": "SOC", "mls": "SOC", "epl": "SOC"
}

SPORT_TO_LEAGUE = {
    "MLB": "mlb", "CFB": "ncaaf", "NFL": "nfl", "WNBA": "wnba",
    "NBA": "nba", "NHL": "nhl", "CFL": "cfl", "UFC": "ufc", "TEN": "atp"
}


def load_api_key():
    """Load SHARP_API_KEY from environment or .env.local without exposing it."""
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
    """Connect to PostgreSQL sports database."""
    dsn = os.environ.get("SPORTS_DB_DSN")
    if dsn:
        return psycopg2.connect(dsn)
    try:
        return psycopg2.connect(dbname="sports", user="postgres", host="localhost", port="5432")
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


def archive_response(endpoint_type, identifier, raw_bytes):
    """
    Saves raw response to ~/tmp/{endpoint_type}_{identifier}.json.gz
    and appends to ~/tmp/responses/sharpapi_responses.tar.gz.
    """
    try:
        tmp_dir = os.path.expanduser("~/tmp")
        os.makedirs(tmp_dir, exist_ok=True)
        safe_id = re.sub(r"[^A-Za-z0-9_\-\.]", "_", str(identifier))
        gz_filename = f"sharpapi_{endpoint_type}_{safe_id}.json.gz"
        gz_path = os.path.join(tmp_dir, gz_filename)

        with gzip.open(gz_path, "wb") as f:
            f.write(raw_bytes)

        responses_dir = os.path.join(tmp_dir, "responses")
        os.makedirs(responses_dir, exist_ok=True)
        tar_path = os.path.join(responses_dir, "sharpapi_responses.tar.gz")

        with tarfile.open(tar_path, "a") as tar:
            tarinfo = tarfile.TarInfo(name=gz_filename)
            tarinfo.size = os.path.getsize(gz_path)
            tarinfo.mtime = time.time()
            with open(gz_path, "rb") as f:
                tar.addfile(tarinfo, f)
    except Exception as e:
        print(f"⚠️ Warning: Archiving failed for {identifier}: {e}")


def fetch_live_splits_pool(api_key):
    """Fetch current splits from /api/v1/splits to inspect recent/live reported records."""
    headers = {"X-API-Key": api_key}
    all_splits = []
    offset = 0
    while True:
        params = {"limit": 100, "offset": offset}
        try:
            resp = requests.get(f"{API_BASE_URL}/splits", headers=headers, params=params, timeout=15)
            if resp.status_code != 200:
                break
            archive_response("splits_pool", f"offset_{offset}", resp.content)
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
    return all_splits


def fetch_splits_history_for_eid(api_key, eid):
    """
    Query /api/v1/splits/history?event_id={eid}.
    Archives response and returns latest snapshot per sportsbook.
    """
    headers = {"X-API-Key": api_key}
    try:
        resp = requests.get(f"{API_BASE_URL}/splits/history?event_id={eid}", headers=headers, timeout=12)
        archive_response("history", eid, resp.content)
        if resp.status_code != 200:
            return None
        data = resp.json().get("data") or []
        if not data:
            return None

        # Group snapshots by book
        by_book = {}
        for item in data:
            book = (item.get("book") or "").lower()
            if book:
                by_book.setdefault(book, []).append(item)

        # Pick the latest reported snapshot for each book
        latest_by_book = {}
        for book, snapshots in by_book.items():
            latest_by_book[book] = snapshots[-1]

        return latest_by_book
    except Exception:
        return None


def construct_possible_eids(sport, away_team, home_team, date_str):
    """Generate canonical SharpAPI event ID strings across common variants."""
    clean_a = re.sub(r"[^a-z0-9]", "", clean_team_name(away_team).lower())
    clean_h = re.sub(r"[^a-z0-9]", "", clean_team_name(home_team).lower())
    lg = SPORT_TO_LEAGUE.get(sport.upper(), sport.lower())

    variants = ["b3", "b2", "b1", "b0"]
    eids = []
    # 1. Standard league_away_home_date_bN
    for b in variants:
        eids.append(f"{lg}_{clean_a}_{clean_h}_{date_str}_{b}")
    # 2. Standard league_home_away_date_bN (in case home is first)
    for b in variants:
        eids.append(f"{lg}_{clean_h}_{clean_a}_{date_str}_{b}")
    return eids


def resolve_sharp_splits_for_game(api_key, sport, away_team, home_team, game_date, splits_pool):
    """
    Find splits from live splits pool or query Splits History API.
    Returns: dict with 'draftkings' and 'circa' latest split data if found.
    """
    date_str = game_date.strftime("%Y-%m-%d")
    norm_sport = sport.upper()
    resolved_books = {}

    # 1. Check live splits pool first
    for s in splits_pool:
        s_eid = s.get("event_id") or ""
        s_book = (s.get("sportsbook") or "").lower()
        if date_str in s_eid and s_book in ("draftkings", "circa"):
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

    # If both DraftKings and Circa already resolved, return early
    if "draftkings" in resolved_books and "circa" in resolved_books:
        return resolved_books

    # 2. Query Splits History API for missing books
    possible_eids = construct_possible_eids(sport, away_team, home_team, date_str)
    for eid in possible_eids:
        hist_data = fetch_splits_history_for_eid(api_key, eid)
        if hist_data:
            for book, snap in hist_data.items():
                if book not in resolved_books:
                    resolved_books[book] = snap
            if "draftkings" in resolved_books and "circa" in resolved_books:
                break

    return resolved_books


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


def compare_and_backfill_game(cur, game_row, splits_data, dry_run=False):
    """
    Compares database row against SharpAPI splits data:
    - If DB field was NULL: enriches it.
    - If DB field had discrepancy: reports discrepancy and updates it in live mode.
    Returns: (was_enriched, had_discrepancy, discrepancies_list)
    """
    (
        db_id, sport, game_date, away_team, home_team,
        db_tix_dk, db_cash_dk, db_tix_dk_t, db_cash_dk_t, db_tix_dk_ml, db_cash_dk_ml,
        db_sp_dk, db_tot_dk, db_ml_dk,
        db_tix_circa, db_cash_circa, db_tix_circa_t, db_cash_circa_t, db_tix_circa_ml, db_cash_circa_ml
    ) = game_row

    dk_split = parse_split_item(splits_data.get("draftkings"))
    circa_split = parse_split_item(splits_data.get("circa"))

    if not dk_split and not circa_split:
        return False, False, []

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
        elif str(db_val) != str(sharp_val):
            discrepancies.append(f"{col}: DB={db_val} vs SharpAPI={sharp_val}")
            fields_to_update[col] = sharp_val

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
        elif str(db_val) != str(sharp_val):
            discrepancies.append(f"{col}: DB={db_val} vs SharpAPI={sharp_val}")
            fields_to_update[col] = sharp_val

    was_enriched = len(enriched_fields) > 0
    had_discrepancy = len(discrepancies) > 0

    if not fields_to_update:
        return False, False, []

    if not dry_run:
        set_clauses = [f"{col} = %s" for col in fields_to_update.keys()]
        set_clauses.append("modified_at = CURRENT_TIMESTAMP")
        sql = f"UPDATE sports.data SET {', '.join(set_clauses)} WHERE id = %s;"
        params = list(fields_to_update.values()) + [db_id]
        cur.execute(sql, params)

    return was_enriched, had_discrepancy, discrepancies + enriched_fields


def backfill_splits(target_date=None, start_date=None, end_date=None, target_sport=None, all_missing=False, dry_run=True, limit=None):
    """
    Main backfill orchestration function.
    Finds games needing splits backfill, compares with SharpAPI, and reports/updates.
    """
    api_key = load_api_key()
    if not api_key:
        print("❌ Error: SHARP_API_KEY could not be loaded from environment or .env.local.")
        sys.exit(1)

    print("=" * 65)
    print("SharpAPI Betting Splits Backfill & Reconciliation")
    print(f"  Mode: {'🔍 DRY-RUN (Preview Only)' if dry_run else '🚀 LIVE (Database Updates Enabled)'}")
    if target_date:
        print(f"  Target Date: {target_date}")
    elif start_date and end_date:
        print(f"  Date Range : {start_date} to {end_date}")
    elif all_missing:
        print("  Scope      : All missing games in sports.data")
    if target_sport:
        print(f"  Sport      : {target_sport.upper()}")
    print("=" * 65)

    # 1. Fetch current live splits pool
    print("\n📦 Fetching current splits pool from SharpAPI...")
    splits_pool = fetch_live_splits_pool(api_key)
    print(f"✅ Loaded {len(splits_pool)} live split records into memory.")

    # 2. Query target games from PostgreSQL
    conn = get_db_connection()
    conn.autocommit = False
    cur = conn.cursor()

    where_clauses = ["1=1"]
    params = []

    if target_date:
        where_clauses.append("date::date = %s::date")
        params.append(target_date)
    elif start_date and end_date:
        where_clauses.append("date::date >= %s::date AND date::date <= %s::date")
        params.extend([start_date, end_date])
    elif all_missing:
        where_clauses.append("(tickets_dk IS NULL OR cash_dk IS NULL OR tickets_circa IS NULL OR cash_circa IS NULL)")

    if target_sport:
        where_clauses.append("(UPPER(sport) = %s OR LEFT(UPPER(sport), 3) = LEFT(%s, 3))")
        params.extend([target_sport.upper(), target_sport.upper()])

    limit_sql = f"LIMIT {int(limit)}" if limit else ""

    query = f"""
        SELECT
            id, sport, date, away_team, home_team,
            tickets_dk, cash_dk, tickets_dk_t, cash_dk_t, tickets_dk_ml, cash_dk_ml,
            line_spread_dk, line_total_dk, line_moneyline_dk,
            tickets_circa, cash_circa, tickets_circa_t, cash_circa_t, tickets_circa_ml, cash_circa_ml
        FROM sports.data
        WHERE {' AND '.join(where_clauses)}
        ORDER BY date ASC, id ASC
        {limit_sql};
    """

    cur.execute(query, params)
    games = cur.fetchall()
    print(f"\n🔍 Found {len(games)} target games in PostgreSQL sports.data to evaluate.")

    if not games:
        print("No games match the specified criteria.")
        cur.close()
        conn.close()
        return

    total_scanned = 0
    total_enriched = 0
    total_discrepancies = 0
    games_updated = 0

    print("\nStarting evaluation against SharpAPI Splits & History...")

    try:
        for g in games:
            db_id, sport, game_date, away_team, home_team = g[0], g[1], g[2], g[3], g[4]
            total_scanned += 1

            splits_data = resolve_sharp_splits_for_game(api_key, sport, away_team, home_team, game_date, splits_pool)
            if not splits_data:
                continue

            was_enriched, had_discrepancy, changes = compare_and_backfill_game(cur, g, splits_data, dry_run=dry_run)

            if was_enriched or had_discrepancy:
                date_str = game_date.strftime("%Y-%m-%d %I:%M %p")
                books_found = ", ".join(splits_data.keys()).upper()
                status_prefix = "🔍 [DRY-RUN]" if dry_run else "💾 [APPLIED]"
                print(f"\n{status_prefix} Game #{db_id} [{sport}] {away_team} @ {home_team} ({date_str}) [Books: {books_found}]:")
                for c in changes:
                    print(f"    • {c}")

                if was_enriched:
                    total_enriched += 1
                if had_discrepancy:
                    total_discrepancies += 1
                games_updated += 1

        if not dry_run:
            conn.commit()
            print("\n💾 All backfill changes committed successfully to PostgreSQL.")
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

    print("\n" + "=" * 65)
    print("SharpAPI Splits Backfill Summary:")
    print(f"  • Total games scanned     : {total_scanned}")
    print(f"  • Games enriched (was NULL): {total_enriched}")
    print(f"  • Games with discrepancies: {total_discrepancies}")
    print(f"  • Games updated in DB     : {0 if dry_run else games_updated}")
    print(f"  • Raw responses archived  : ~/tmp/*.json.gz & ~/tmp/responses/sharpapi_responses.tar.gz")
    print("=" * 65)


def main():
    parser = argparse.ArgumentParser(description="Backfill missing betting splits (DK & Circa) from SharpAPI")
    parser.add_argument("--date", type=str, default=None, help="Target specific date (YYYY-MM-DD), default: today")
    parser.add_argument("--start-date", type=str, default=None, help="Start date (YYYY-MM-DD)")
    parser.add_argument("--end-date", type=str, default=None, help="End date (YYYY-MM-DD)")
    parser.add_argument("--sport", type=str, default=None, help="Filter by sport (MLB, CFB, NFL, etc.)")
    parser.add_argument("--all-missing", action="store_true", help="Scan all games missing DK or Circa splits")
    parser.add_argument("--dry-run", action="store_true", help="Preview discrepancies and updates without writing to DB")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of games to evaluate")

    args = parser.parse_args()

    target_date = args.date
    if not target_date and not args.start_date and not args.all_missing:
        # Default to today's date if no date arguments passed
        target_date = dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    backfill_splits(
        target_date=target_date,
        start_date=args.start_date,
        end_date=args.end_date,
        target_sport=args.sport,
        all_missing=args.all_missing,
        dry_run=args.dry_run,
        limit=args.limit
    )


if __name__ == "__main__":
    main()
