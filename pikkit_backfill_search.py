#!/usr/bin/env python3
"""
pikkit_backfill_search.py

Discovers and backfills missing Pikkit event associations (pk_id) and betting splits
for games in sports.data that lack a pk_id for a given date (defaults to today).

Workflow:
1. Queries sports.data for unassociated games (pk_id IS NULL OR pk_id = '').
2. For each game, attempts search queries against https://prod-website.pikkit.app/search?q={query}.
   Strategy:
     a. Tries road/away team first (cleaned name, stripped base school, translations/aliases).
     b. If road queries fail or don't match, tries home team queries.
     c. If all queries fail, logs and moves to the next game.
3. When an event is returned, passes the event ID to refresh_single_row()
   (which calls fetch_event_foryou, caches response, validates matchup, and updates sports.data).
4. Enforces a 10-second delay between queries and respects the pikkit_lock file.
5. Intended to run once each morning in run_all.py after pikkit_get_today.py.
"""

import argparse
from datetime import datetime, timezone
import json
import os
import re
import sys
import time
import urllib.parse
from zoneinfo import ZoneInfo

import psycopg2
import requests
from thefuzz import fuzz

from pikkit_get_league import get_pikkit_headers, decrypt_pikkit_payload, load_dotenv
from pikkit_lock import pikkit_lock, PikkitLockBusy, PikkitLockTimeout, enforce_pikkit_rate_limit
from pikkit_refresh_event import refresh_single_row, get_translations, DB_DSN
from pikkit_splits.import_to_pgsql import match_team

try:
    from cfb_team_map import CFB_CUSTOM_MAP
except ImportError:
    CFB_CUSTOM_MAP = {}

MARKER_FILE_DEFAULT = "/tmp/betsy_pikkit_backfill_last_date.txt"
ATTEMPTS_FILE = "/tmp/betsy_pikkit_search_attempts.json"
EASTERN_TZ = ZoneInfo("America/New_York")


def load_search_attempts() -> dict:
    if os.path.isfile(ATTEMPTS_FILE):
        try:
            with open(ATTEMPTS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_search_attempts(attempts: dict):
    # Prune attempts older than 24 hours to keep file clean
    cutoff = time.time() - 86400
    cleaned = {k: v for k, v in attempts.items() if isinstance(v, (int, float)) and v >= cutoff}
    try:
        with open(ATTEMPTS_FILE, "w", encoding="utf-8") as f:
            json.dump(cleaned, f)
    except Exception:
        pass


def clean_team_name(name: str) -> str:
    """Strips rankings like (#15) or #15 and trailing whitespace."""
    if not name:
        return ""
    # Remove (#15), (15), #15
    cleaned = re.sub(r"\s*\(\s*#?\d+\s*\)", "", name)
    cleaned = re.sub(r"\s+#\d+\b", "", cleaned)
    # Normalize multiple whitespace
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def expand_common_abbreviations(name: str) -> list[str]:
    """Generates variant strings for common directional/state abbreviations."""
    variants = []
    cleaned = clean_team_name(name)
    if not cleaned:
        return variants

    variants.append(cleaned)

    # Saint schools (e.g. "ST Marys", "St. Thomas", "St. Cloud State")
    saint_expanded = re.sub(
        r"\b(?:ST|St\.?)\s+(Marys?|Johns?|Josephs?|Peters?|Thomas|Bonaventure|Francis|Louis|Cloud|Leo)\b",
        r"Saint \1",
        cleaned,
    )
    if saint_expanded != cleaned and saint_expanded not in variants:
        variants.append(saint_expanded)

    # State expansions / removals
    # e.g. "Youngstown ST" -> "Youngstown State", "Youngstown"
    # e.g. "S Dakota ST" -> "South Dakota State", "South Dakota"
    patterns = [
        (r"\bST\b(?!\s+(?:Mary|John|Joseph|Peter|Thomas|Bonaventure|Francis|Louis|Cloud|Leo))", "State"),
        (r"\bSt\.?\b(?!\s+(?:Mary|John|Joseph|Peter|Thomas|Bonaventure|Francis|Louis|Cloud|Leo))", "State"),
        (r"\bUniv\b", "University"),
        (r"\bE\b", "Eastern"),
        (r"\bW\b", "Western"),
        (r"\bC\b", "Central"),
        (r"\bN\b", "North"),
        (r"\bS\b", "South"),
    ]

    expanded = cleaned
    for pattern, repl in patterns:
        expanded = re.sub(pattern, repl, expanded)
    if expanded != cleaned:
        variants.append(expanded)

    # Base entity without "State" or "ST" or "University"
    # (Pikkit search often performs best on the root city/school name, e.g. "youngstown")
    base_name = re.sub(r"\b(ST|St|State|University|Univ|College)\b", "", cleaned, flags=re.IGNORECASE)
    base_name = re.sub(r"\s+", " ", base_name).strip()
    if base_name and len(base_name) > 3 and base_name not in variants:
        variants.append(base_name)

    # First word if strong (e.g. "Youngstown", "Northwestern", "Fresno", "Montana")
    words = cleaned.split()
    if words and len(words[0]) > 4 and words[0] not in variants:
        if words[0].lower() not in ("north", "south", "eastern", "western", "central", "state", "saint"):
            variants.append(words[0])

    return variants


def generate_search_queries(away_team: str, home_team: str, sport: str = "", translations: dict = None) -> list[str]:
    """
    Generates an ordered list of search candidate queries:
    1. Road team base, variants, and translations.
    2. Home team base, variants, and translations.
    """
    from pikkit_probe_event_range import normalize_pikkit_sport, resolve_team_alias
    queries = []
    seen = set()
    sport_norm = normalize_pikkit_sport(sport)

    def add_query(q: str):
        if not q:
            return
        q_norm = q.strip()
        q_key = q_norm.lower()
        if len(q_norm) >= 3 and q_key not in seen:
            seen.add(q_key)
            queries.append(q_norm)

    # --- 1. Road Team Candidates ---
    for var in expand_common_abbreviations(away_team):
        add_query(var)
    add_query(resolve_team_alias(away_team, sport_norm, translations))

    # Translations for road team
    if translations:
        sport_key = sport_norm[:3].upper()
        away_clean = clean_team_name(away_team).lower()
        for key in ((sport_norm, away_clean), (sport_key, away_clean), ("CBB", away_clean), ("CFB", away_clean), ("", away_clean)):
            if key in translations:
                add_query(translations[key])

    if sport_norm in ("CFB", "CBB") and CFB_CUSTOM_MAP:
        clean_away = clean_team_name(away_team).upper()
        for code, aliases in CFB_CUSTOM_MAP.items():
            if clean_away == code or clean_away in aliases:
                for a in aliases[:2]:
                    add_query(a)

    # --- 2. Home Team Candidates ---
    for var in expand_common_abbreviations(home_team):
        add_query(var)
    add_query(resolve_team_alias(home_team, sport_norm, translations))

    # Translations for home team
    if translations:
        sport_key = sport_norm[:3].upper()
        home_clean = clean_team_name(home_team).lower()
        for key in ((sport_norm, home_clean), (sport_key, home_clean), ("CBB", home_clean), ("CFB", home_clean), ("", home_clean)):
            if key in translations:
                add_query(translations[key])

    if sport_norm in ("CFB", "CBB") and CFB_CUSTOM_MAP:
        clean_home = clean_team_name(home_team).upper()
        for code, aliases in CFB_CUSTOM_MAP.items():
            if clean_home == code or clean_home in aliases:
                for a in aliases[:2]:
                    add_query(a)

    return queries


def search_pikkit(query: str, session_id: str, timeout: int = 15, retries: int = 3, delay: float = 10.0) -> list[dict]:
    """
    Executes GET https://prod-website.pikkit.app/search?q={query}.
    Enforces inter-query rate limiting (minimum 10.0s) and returns decrypted items list.
    """
    delay = max(10.0, float(delay))
    url = f"https://prod-website.pikkit.app/search?q={urllib.parse.quote(query)}"
    headers = get_pikkit_headers(session_id)

    for attempt in range(retries):
        try:
            enforce_pikkit_rate_limit(min_interval=delay)
            res = requests.get(url, headers=headers, timeout=timeout)
            if res.status_code == 200:
                data = decrypt_pikkit_payload(res.text)
                time.sleep(delay)
                if isinstance(data, dict):
                    return data.get("items", [])
                elif isinstance(data, list):
                    return data
                return []
            elif res.status_code == 429:
                wait_time = delay * (2 ** (attempt + 1))
                print(f"[pikkit_backfill_search] HTTP 429 Rate limited on search '{query}'. Sleeping {wait_time:.1f}s...", file=sys.stderr)
                time.sleep(wait_time)
            elif res.status_code == 403:
                print(f"[pikkit_backfill_search] HTTP 403 Forbidden on search '{query}'. Check PIKKIT_SESSION_ID.", file=sys.stderr)
                time.sleep(delay)
                return []
            else:
                print(f"[pikkit_backfill_search] HTTP {res.status_code} for search '{query}'.", file=sys.stderr)
                time.sleep(delay)
                return []
        except requests.RequestException as exc:
            print(f"[pikkit_backfill_search] Network error for query '{query}': {exc}", file=sys.stderr)
            time.sleep(delay)

    return []


def is_candidate_event_match(ev: dict, row: dict, translations: dict = None) -> bool:
    """Fast preliminary check to see if an event object from search results matches our game."""
    if not isinstance(ev, dict) or not ev.get("_id"):
        return False

    einfo = ev.get("event_info") or {}
    home_obj = einfo.get("home") or {}
    away_obj = einfo.get("away") or {}

    ev_home = (home_obj.get("full") or home_obj.get("location") or home_obj.get("short") or "").strip()
    ev_away = (away_obj.get("full") or away_obj.get("location") or away_obj.get("short") or "").strip()

    if not ev_home or not ev_away:
        return False

    from pikkit_probe_event_range import normalize_pikkit_sport, team_match_score, resolve_team_alias
    db_away = clean_team_name(row["away_team"]).lower()
    db_home = clean_team_name(row["home_team"]).lower()
    sport = normalize_pikkit_sport(row.get("sport") or "")[:3].upper()

    # Exact or translated match
    away_score = fuzz.token_set_ratio(ev_away.lower(), db_away)
    home_score = fuzz.token_set_ratio(ev_home.lower(), db_home)

    if away_score >= 60 and home_score >= 60:
        return True

    # Reversed matchup
    away_score_inv = fuzz.token_set_ratio(ev_away.lower(), db_home)
    home_score_inv = fuzz.token_set_ratio(ev_home.lower(), db_away)
    if away_score_inv >= 60 and home_score_inv >= 60:
        return True

    # Token-level school/team matcher
    db_a_res = resolve_team_alias(row["away_team"], sport, translations)
    db_h_res = resolve_team_alias(row["home_team"], sport, translations)
    ev_a_res = resolve_team_alias(ev_away, sport, translations)
    ev_h_res = resolve_team_alias(ev_home, sport, translations)
    if team_match_score(db_a_res, ev_a_res) > 0 and team_match_score(db_h_res, ev_h_res) > 0:
        return True
    if team_match_score(db_a_res, ev_h_res) > 0 and team_match_score(db_h_res, ev_a_res) > 0:
        return True

    # Candidate matching via match_team
    candidates = [row["away_team"], row["home_team"]]
    matched_away = match_team(ev_away, candidates, sport, translations=translations)
    matched_home = match_team(ev_home, candidates, sport, translations=translations)
    if (matched_away == row["away_team"] and matched_home == row["home_team"]) or (
        matched_away == row["home_team"] and matched_home == row["away_team"]
    ):
        return True

    return False


def ensure_misses_table(cursor):
    """Ensures sports.pikkit_search_misses exists and purges entries older than 24 hours."""
    try:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sports.pikkit_search_misses (
                game_id INTEGER PRIMARY KEY,
                sport VARCHAR(32),
                away_team VARCHAR(128),
                home_team VARCHAR(128),
                attempted_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            );
            DELETE FROM sports.pikkit_search_misses WHERE attempted_at < CURRENT_TIMESTAMP - INTERVAL '24 hours';
        """)
    except Exception as exc:
        print(f"Warning: Failed to ensure pikkit_search_misses table: {exc}", file=sys.stderr)


def mark_game_searched_miss(cursor, row):
    """Marks a game in sports.pikkit_search_misses so it is not searched over and over in the 2-4h window."""
    try:
        cursor.execute("""
            INSERT INTO sports.pikkit_search_misses (game_id, sport, away_team, home_team, attempted_at)
            VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (game_id) DO UPDATE SET attempted_at = CURRENT_TIMESTAMP
        """, (row["id"], row.get("sport"), row.get("away_team"), row.get("home_team")))
    except Exception as exc:
        print(f"Warning: Failed to mark game {row['id']} as searched miss: {exc}", file=sys.stderr)


def unmark_game_searched_miss(cursor, game_id):
    """Removes a game from sports.pikkit_search_misses when successfully associated."""
    try:
        cursor.execute("DELETE FROM sports.pikkit_search_misses WHERE game_id = %s", (game_id,))
    except Exception:
        pass


def backfill_missing_games(
    target_date: str = None,
    sport: str = "ALL",
    delay: float = 10.0,
    dry_run: bool = False,
    include_final: bool = False,
    limit: int = None,
    verbose: bool = False,
    upcoming_hours: float = None,
    force: bool = False,
):
    delay = max(10.0, float(delay))
    load_dotenv()
    session_id = os.environ.get("PIKKIT_SESSION_ID")
    if not session_id:
        print("[pikkit_backfill_search] Error: PIKKIT_SESSION_ID environment variable is not set.", file=sys.stderr)
        return 1

    if not target_date:
        target_date = datetime.now(EASTERN_TZ).strftime("%Y-%m-%d")

    try:
        conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
        conn.autocommit = True
    except Exception as exc:
        print(f"[pikkit_backfill_search] Database connection failed: {exc}", file=sys.stderr)
        return 1

    params = {}
    with conn.cursor() as cursor:
        ensure_misses_table(cursor)
        translations = get_translations(cursor)

        final_cond = "" if include_final else "AND (is_final IS NOT TRUE)"
        miss_cond = "" if force else "AND NOT EXISTS (SELECT 1 FROM sports.pikkit_search_misses m WHERE m.game_id = sports.data.id)"

        if sport and sport.upper() != "ALL":
            from pikkit_probe_event_range import normalize_pikkit_sport
            sport_set = set()
            for s in sport.split(","):
                s_clean = s.strip().upper()
                if s_clean:
                    sport_set.add(s_clean)
                    norm_s = normalize_pikkit_sport(s_clean)
                    if norm_s:
                        sport_set.add(norm_s.upper())
            sport_list = sorted(sport_set)
            if len(sport_list) == 1:
                sport_cond = "AND UPPER(sport) = %(sport)s"
                params["sport"] = sport_list[0]
            else:
                sport_cond = "AND UPPER(sport) = ANY(%(sports)s)"
                params["sports"] = sport_list
        else:
            sport_cond = ""

        if upcoming_hours is not None:
            date_cond = "AND date >= (NOW() - INTERVAL '15 minutes') AND date <= (NOW() + (%(upcoming_hours)s || ' hours')::interval)"
            params["upcoming_hours"] = float(upcoming_hours)
            desc_scope = f"starting in next {upcoming_hours}h"
        else:
            date_cond = "AND date::date = %(target_date)s"
            params["target_date"] = target_date
            desc_scope = f"on {target_date}"

        limit_clause = f"LIMIT {int(limit)}" if limit else ""

        sql = f"""
            SELECT id, pk_id, sport, away_team, home_team, date, is_final, status
            FROM sports.data
            WHERE (pk_id IS NULL OR pk_id = '')
              {date_cond}
              {final_cond}
              {sport_cond}
              {miss_cond}
            ORDER BY date ASC, id ASC
            {limit_clause}
        """

        cursor.execute(sql, params)
        rows = [dict(zip(("id", "pk_id", "sport", "away_team", "home_team", "date", "is_final", "status"), r)) for r in cursor.fetchall()]

    print(f"\n[pikkit_backfill_search] Found {len(rows)} games lacking pk_id ({desc_scope}, sport={sport}). Delay: {delay:.1f}s.")
    if not rows:
        print("[pikkit_backfill_search] No missing games to backfill.")
        return 0

    attempts = load_search_attempts()
    now_ts = time.time()
    now_dt = datetime.now(EASTERN_TZ)

    success_count = 0
    fail_count = 0

    for idx, row in enumerate(rows, 1):
        game_desc = f"{row['away_team']} @ {row['home_team']} ({row['sport']}, id: {row['id']})"

        # Check attempt cooldown if this is an upcoming search and not forced
        if upcoming_hours is not None and not force:
            last_attempt = attempts.get(str(row["id"]))
            if last_attempt:
                elapsed_min = (now_ts - last_attempt) / 60.0
                game_dt = row.get("date")
                if isinstance(game_dt, datetime):
                    game_dt_cmp = game_dt if game_dt.tzinfo else game_dt.replace(tzinfo=EASTERN_TZ)
                    min_to_start = (game_dt_cmp - now_dt).total_seconds() / 60.0
                else:
                    min_to_start = 999.0

                cooldown_min = 14.0 if min_to_start <= 60.0 else 40.0
                if elapsed_min < cooldown_min:
                    if verbose:
                        print(f"[{idx}/{len(rows)}] Skipping {game_desc}: searched {elapsed_min:.1f}m ago (cooldown {cooldown_min:.0f}m, start in {min_to_start:.1f}m).")
                    continue

        print(f"\n[{idx}/{len(rows)}] Searching Pikkit for: {game_desc}...")
        attempts[str(row["id"])] = time.time()

        queries = generate_search_queries(row["away_team"], row["home_team"], sport=row["sport"], translations=translations)
        if verbose:
            print(f"  Candidate queries: {queries}")

        matched = False
        with conn.cursor() as cursor:
            for q_idx, q in enumerate(queries, 1):
                print(f"  -> Attempt {q_idx}/{len(queries)}: search?q={q}...")
                items = search_pikkit(q, session_id, delay=delay)
                if not items:
                    continue

                # Scan items for candidate events
                candidate_events = []
                for it in items:
                    if isinstance(it, dict) and "event" in it:
                        ev = it["event"]
                        if ev and ev.get("_id"):
                            candidate_events.append(ev)

                if not candidate_events:
                    if verbose:
                        print(f"     No event objects found in search items for '{q}'.")
                    continue

                for ev in candidate_events:
                    eid = ev.get("_id")
                    if is_candidate_event_match(ev, row, translations=translations):
                        print(f"  🎯 Candidate match found! Event ID: {eid}. Fetching full event & updating...")
                        refreshed = refresh_single_row(
                            cursor,
                            row,
                            session_id,
                            event_id_override=eid,
                            timeout=30,
                            dry_run=dry_run,
                            delay=delay,
                            set_time=True,
                        )
                        if refreshed:
                            print(f"  ✅ SUCCESS: Associated {game_desc} -> pk_id={eid}")
                            unmark_game_searched_miss(cursor, row["id"])
                            matched = True
                            success_count += 1
                            break
                        else:
                            print(f"  ⚠️ refresh_single_row failed or did not validate for event {eid}.")

                if matched:
                    break

            if not matched:
                print(f"  ❌ No Pikkit event found for {game_desc} after {len(queries)} queries. Marking as missed to prevent repeated searches in 2-4h window.")
                mark_game_searched_miss(cursor, row)
                fail_count += 1

    save_search_attempts(attempts)
    print(f"\n[pikkit_backfill_search] Completed backfill ({desc_scope}): {success_count} linked, {fail_count} unlinked.")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Backfill missing Pikkit game associations using Pikkit search.")
    parser.add_argument("--date", type=str, default=None, help="Target date YYYY-MM-DD (defaults to today in Eastern time).")
    parser.add_argument("--sport", type=str, default="ALL", help="Sport filter or comma-separated list (e.g. CFB, MLB, CFB,NFL,MLB). Default: ALL.")
    parser.add_argument("--upcoming-hours", type=float, default=None, help="Filter for unlinked games starting within the next N hours (e.g. 4.0). Bypasses daily marker.")
    parser.add_argument("--delay", type=float, default=10.0, help="Inter-query sleep delay in seconds (default: 10.0s).")
    parser.add_argument("--limit", type=int, default=None, help="Maximum number of games to attempt.")
    parser.add_argument("--include-final", action="store_true", help="Include final/completed games in search.")
    parser.add_argument("--dry-run", action="store_true", help="Perform searches and validation without modifying database.")
    parser.add_argument("--force", action="store_true", help="Force run even if already completed for today or within cooldown.")
    parser.add_argument("--check-marker", action="store_true", help="Check daily marker file and skip if already run today.")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable verbose logging.")

    args = parser.parse_args()

    today_str = datetime.now(EASTERN_TZ).strftime("%Y-%m-%d")
    target_date = args.date or today_str
    is_upcoming = args.upcoming_hours is not None

    if args.check_marker and not args.force and not is_upcoming and target_date == today_str:
        if os.path.isfile(MARKER_FILE_DEFAULT):
            try:
                with open(MARKER_FILE_DEFAULT, "r", encoding="utf-8") as f:
                    last_run = f.read().strip()
                if last_run == today_str:
                    print(f"[pikkit_backfill_search] Already completed morning backfill for {today_str}. Skipping.")
                    return 0
            except Exception:
                pass

    try:
        with pikkit_lock(blocking=False, caller="pikkit_backfill_search"):
            res = backfill_missing_games(
                target_date=target_date,
                sport=args.sport,
                delay=args.delay,
                dry_run=args.dry_run,
                include_final=args.include_final,
                limit=args.limit,
                verbose=args.verbose,
                upcoming_hours=args.upcoming_hours,
                force=args.force,
            )
            if res == 0 and not args.dry_run and not is_upcoming and target_date == today_str:
                try:
                    with open(MARKER_FILE_DEFAULT, "w", encoding="utf-8") as f:
                        f.write(f"{today_str}\n")
                except Exception:
                    pass
            return res
    except PikkitLockBusy:
        print("[pikkit_backfill_search] Another Pikkit job is currently running. Skipping pass to prevent 429/403.")
        return 0
    except PikkitLockTimeout:
        print("[pikkit_backfill_search] Timed out waiting for Pikkit lock.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
