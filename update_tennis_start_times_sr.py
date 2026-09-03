#!/usr/bin/env python3
from __future__ import annotations
"""
update_tennis_start_times_sr.py

Fetches official tennis match start times and confirmation status from Sportradar Tennis v3 API
and updates sports.data (matching by date and competitor names).

Features:
1. Daily schedule bulk queries via /schedules/{date}/summaries.json (fast, bulk retrieval).
2. Competition / Season event extraction via /competitions.json and /seasons/{id}/summaries.json.
3. Single event timeline lookup via /sport_events/{id}/timeline.json.
4. Tracks `start_time_confirmed` (boolean) and `sr_id` (Sportradar event ID) in sports.data.
5. Prioritizes or refreshes unconfirmed start times on subsequent runs.
"""

import argparse
import datetime as dt
import gzip
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent
DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"
DEFAULT_SR_KEY = "AMTh0SlyFBhhmYqjBZF5sJckf7SAcFSLoR1lMrDj"
SPORTRADAR_BASE_URL = "https://api.sportradar.com/tennis/trial/v3/en"


def get_db_connection():
    load_dotenv(REPO_DIR / ".env")
    dsn = os.environ.get("DATABASE_URL") or DB_DSN
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    return conn


def ensure_db_schema(cur):
    """Ensures sr_id and start_time_confirmed columns exist in sports.data."""
    cur.execute("ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS sr_id text;")
    cur.execute("ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS start_time_confirmed boolean DEFAULT false;")


def strip_accents(text: str) -> str:
    if not text:
        return ""
    return "".join(
        c for c in unicodedata.normalize("NFD", str(text))
        if unicodedata.category(c) != "Mn"
    )


def normalize_competitor_name(name: str) -> set[str]:
    """
    Extracts significant clean tokens from player names.
    Handles 'Dimitrov, Grigor', 'Cretu, Cezar (2001)', 'Moutet C.', etc.
    """
    if not name:
        return set()
    s = strip_accents(str(name).lower())
    s = re.sub(r"\(\d+\)", "", s)  # remove birth years like (2001)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    tokens = {t for t in s.split() if len(t) > 1 and t not in ("men", "women", "singles", "doubles", "atp", "wta", "utr")}
    return tokens


def make_sr_request(url: str, api_key: str, delay: float = 1.0) -> dict | None:
    """Executes a GET request to Sportradar API with rate limit delay and error handling."""
    req = urllib.request.Request(
        url,
        headers={
            "x-api-key": api_key,
            "accept": "application/json",
            "User-Agent": "BetsySportradar/1.0",
        },
    )
    if delay > 0:
        time.sleep(delay)

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print(f"   ⚠️ Sportradar 404 Not Found: {url}", file=sys.stderr)
        elif e.code == 403:
            print(f"   ⛔ Sportradar 403 Forbidden (Check API key): {url}", file=sys.stderr)
        elif e.code == 429:
            print(f"   ⏳ Sportradar 429 Rate Limit Exceeded: sleeping 3s and retrying...", file=sys.stderr)
            time.sleep(3.0)
            return make_sr_request(url, api_key, delay=1.0)
        else:
            print(f"   ⚠️ Sportradar HTTP {e.code} Error: {url}", file=sys.stderr)
        return None
    except Exception as e:
        print(f"   ⚠️ Network Error: {url} -> {e}", file=sys.stderr)
        return None


def fetch_daily_schedule_summaries(target_date: str, api_key: str, delay: float = 1.0, max_cache_age_seconds: int = 10800) -> list[dict]:
    """
    Fetches all sport event summaries for a specific date (YYYY-MM-DD).
    Caches JSON results to disk in todays_splits/sr_tennis_{target_date}.json.gz to preserve free quota.
    """
    cache_dir = REPO_DIR / "todays_splits"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_gz = cache_dir / f"sr_tennis_{target_date}.json.gz"
    cache_json = cache_dir / f"sr_tennis_{target_date}.json"

    for cpath in (cache_gz, cache_json):
        if cpath.is_file():
            try:
                mtime = cpath.stat().st_mtime
                if (time.time() - mtime) < max_cache_age_seconds:
                    if str(cpath).endswith(".gz"):
                        with gzip.open(cpath, "rt", encoding="utf-8") as f:
                            data = json.load(f)
                    else:
                        with open(cpath, "r", encoding="utf-8") as f:
                            data = json.load(f)
                    summaries = data.get("summaries", [])
                    if summaries:
                        print(f"📦 Loaded {len(summaries)} Sportradar summaries from disk cache for {target_date}...")
                        return summaries
            except Exception:
                pass

    url = f"{SPORTRADAR_BASE_URL}/schedules/{target_date}/summaries.json"
    print(f"📡 Fetching Sportradar daily summaries for {target_date}...")
    data = make_sr_request(url, api_key, delay=delay)
    if not data:
        return []
    summaries = data.get("summaries", [])
    try:
        with gzip.open(cache_gz, "wt", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception:
        pass
    return summaries


def fetch_event_timeline(event_id: str, api_key: str, delay: float = 1.0) -> dict | None:
    """Fetches event timeline for a specific sport event ID (e.g. sr:sport_event:61449581)."""
    clean_id = event_id if event_id.startswith("sr:sport_event:") else f"sr:sport_event:{event_id}"
    url = f"{SPORTRADAR_BASE_URL}/sport_events/{clean_id}/timeline.json"
    data = make_sr_request(url, api_key, delay=delay)
    return data


def match_and_update_tennis_games(
    cur,
    events: list[dict],
    dry_run: bool = False,
    update_only_unconfirmed: bool = False
) -> tuple[int, int, int]:
    """
    Matches Sportradar events to sports.data tennis games and updates start times.
    Returns (total_sr_events, total_matched, total_updated).
    """
    total_sr = len(events)
    matched_count = 0
    updated_count = 0

    # Cache target date range for DB lookup
    dates_to_query = set()
    parsed_events = []

    for ev in events:
        se = ev.get("sport_event") if "sport_event" in ev else ev
        if not se:
            continue
        sr_id = se.get("id")
        raw_start_time = se.get("start_time")
        confirmed = bool(se.get("start_time_confirmed"))
        competitors = se.get("competitors", [])

        if not sr_id or not raw_start_time or len(competitors) < 2:
            continue

        try:
            dt_utc = dt.datetime.fromisoformat(raw_start_time.replace("Z", "+00:00"))
            dt_est = dt_utc.astimezone(ZoneInfo("America/New_York")).replace(tzinfo=None)
        except Exception:
            continue

        game_date = dt_est.date()
        dates_to_query.add(game_date)
        dates_to_query.add(game_date - dt.timedelta(days=1))
        dates_to_query.add(game_date + dt.timedelta(days=1))

        comp1_name = competitors[0].get("name", "")
        comp2_name = competitors[1].get("name", "")

        status_obj = ev.get("sport_event_status", {}) if "sport_event_status" in ev else {}
        match_status = status_obj.get("match_status")
        st_status = status_obj.get("status")
        periods = status_obj.get("period_scores", [])
        winner_id = status_obj.get("winner_id")
        c1_id = competitors[0].get("id")
        c2_id = competitors[1].get("id")
        c1_sets = status_obj.get("home_score")
        c2_sets = status_obj.get("away_score")

        parsed_events.append({
            "sr_id": sr_id,
            "start_time_utc": raw_start_time,
            "start_time_est": dt_est,
            "confirmed": confirmed,
            "comp1_name": comp1_name,
            "comp2_name": comp2_name,
            "comp1_tokens": normalize_competitor_name(comp1_name),
            "comp2_tokens": normalize_competitor_name(comp2_name),
            "game_date": game_date,
            "status": st_status,
            "match_status": match_status,
            "periods": periods,
            "winner_id": winner_id,
            "c1_id": c1_id,
            "c2_id": c2_id,
            "c1_sets": c1_sets,
            "c2_sets": c2_sets,
        })

    if not parsed_events:
        return 0, 0, 0

    min_date = min(dates_to_query)
    max_date = max(dates_to_query)

    # Fetch DB tennis records in the date window plus unconfirmed open games
    cur.execute("""
        SELECT id, away_team, home_team, date, start_time_confirmed, sr_id, dk_id, is_final, home_score, away_score
        FROM sports.data
        WHERE UPPER(sport) IN ('TEN', 'TENNIS', 'ATP', 'WTA')
          AND (
              date::date BETWEEN %s AND %s
              OR (start_time_confirmed IS NOT TRUE AND is_final IS NOT TRUE AND date::date BETWEEN %s AND %s)
          );
    """, (min_date, max_date, min_date - dt.timedelta(days=4), max_date + dt.timedelta(days=4)))
    db_rows = cur.fetchall()

    # Index DB games
    db_games = []
    for r in db_rows:
        gid, away, home, gdate, db_conf, db_sr_id, dkid, is_fin, h_sc, a_sc = r
        db_games.append({
            "id": gid,
            "away_team": away,
            "home_team": home,
            "date": gdate,
            "confirmed": bool(db_conf),
            "sr_id": db_sr_id,
            "dk_id": dkid,
            "is_final": bool(is_fin),
            "home_score": h_sc,
            "away_score": a_sc,
            "away_tokens": normalize_competitor_name(away),
            "home_tokens": normalize_competitor_name(home),
        })

    for pev in parsed_events:
        c1 = pev["comp1_tokens"]
        c2 = pev["comp2_tokens"]
        sr_start = pev["start_time_est"]
        sr_conf = pev["confirmed"]
        sr_id = pev["sr_id"]
        st_status = pev["status"]
        m_status = pev["match_status"]
        periods = pev["periods"]
        winner_id = pev["winner_id"]
        c1_id = pev["c1_id"]
        c1_sets = pev["c1_sets"]
        c2_sets = pev["c2_sets"]

        for g in db_games:
            # Check date proximity: allow up to 4 days for unconfirmed/zero-time games
            is_unconf_zero = (not g["confirmed"]) or (g["date"].time() == dt.time(0, 0))
            max_days = 4 if is_unconf_zero else 1
            if abs((g["date"].date() - pev["game_date"]).days) > max_days:
                continue

            a_toks = g["away_tokens"]
            h_toks = g["home_tokens"]

            # Check competitor token overlap
            match_direct = (bool(c1.intersection(a_toks)) and bool(c2.intersection(h_toks)))
            match_reverse = (bool(c1.intersection(h_toks)) and bool(c2.intersection(a_toks)))

            if match_direct or match_reverse:
                matched_count += 1
                curr_db_date = g["date"]
                curr_conf = g["confirmed"]

                time_changed = (curr_db_date != sr_start)
                status_changed = (curr_conf != sr_conf)

                action_tag = "UPDATE"
                if not time_changed and not status_changed and g["sr_id"] == sr_id:
                    action_tag = "UNCHANGED"

                conf_icon = "✅ [CONFIRMED]" if sr_conf else "⏳ [UNCONFIRMED]"
                print(f"  {conf_icon:<18} DB ID {g['id']}: {g['away_team']} vs {g['home_team']}")
                print(f"                     DB Time: {curr_db_date} -> SR Time: {sr_start} ({sr_id}) [{action_tag}]")

                # Check if match is finished and ready to finalize
                is_match_ended = st_status in ("closed", "ended") or m_status == "ended"
                if is_match_ended and periods:
                    # Calculate games and sets
                    c1_games = sum(p.get("home_score", 0) for p in periods)
                    c2_games = sum(p.get("away_score", 0) for p in periods)
                    
                    a_games = c1_games if match_direct else c2_games
                    h_games = c2_games if match_direct else c1_games
                    a_sets = c1_sets if match_direct else c2_sets
                    h_sets = c2_sets if match_direct else c1_sets
                    
                    is_away_win = (winner_id == c1_id) if (winner_id and match_direct) else ((winner_id != c1_id) if winner_id else None)
                    cover_ml = 1 if is_away_win else (-1 if is_away_win is False else None)

                    print(f"  🏆 [FINALIZED]     Scores: Home {h_games}g ({h_sets}s) - Away {a_games}g ({a_sets}s) | ML Cover: {cover_ml}")

                    if not dry_run and not g["is_final"]:
                        cur.execute("""
                            UPDATE sports.data
                            SET date = %s,
                                start_time_confirmed = %s,
                                sr_id = %s,
                                home_score = %s,
                                away_score = %s,
                                home_reg_score = %s,
                                away_reg_score = %s,
                                is_final = TRUE,
                                status = 'STATUS_FINAL',
                                cover_ml = %s,
                                modified_at = NOW()
                            WHERE id = %s;
                        """, (sr_start, sr_conf, sr_id, h_games, a_games, h_sets, a_sets, cover_ml, g["id"]))
                        try:
                            cur.execute("SELECT grade_sports_data_game(%s);", (g["id"],))
                        except Exception:
                            pass
                        updated_count += 1
                        g["is_final"] = True
                        g["date"] = sr_start
                        g["confirmed"] = sr_conf
                        g["sr_id"] = sr_id
                        break

                if action_tag != "UNCHANGED" and not dry_run:
                    cur.execute("""
                        UPDATE sports.data
                        SET date = %s,
                            start_time_confirmed = %s,
                            sr_id = %s,
                            modified_at = NOW()
                        WHERE id = %s;
                    """, (sr_start, sr_conf, sr_id, g["id"]))
                    updated_count += 1
                    g["date"] = sr_start
                    g["confirmed"] = sr_conf
                    g["sr_id"] = sr_id
                break

    return total_sr, matched_count, updated_count


def refresh_unconfirmed_from_db(cur, api_key: str, delay: float = 1.0, dry_run: bool = False) -> int:
    """
    Queries sports.data for unconfirmed games with an sr_id and checks their timeline for confirmation.
    """
    cur.execute("""
        SELECT id, away_team, home_team, date, sr_id
        FROM sports.data
        WHERE UPPER(sport) IN ('TEN', 'TENNIS', 'ATP', 'WTA')
          AND sr_id IS NOT NULL
          AND start_time_confirmed = FALSE
          AND date >= NOW() - INTERVAL '1 day'
          AND date <= NOW() + INTERVAL '5 days'
        ORDER BY date ASC;
    """)
    rows = cur.fetchall()
    print(f"🔍 Found {len(rows)} pending unconfirmed tennis games with sr_id in sports.data.")
    if not rows:
        return 0

    updated = 0
    for gid, away, home, gdate, sr_id in rows:
        print(f"Probing timeline for {away} vs {home} ({sr_id})...")
        t_data = fetch_event_timeline(sr_id, api_key, delay=delay)
        if not t_data:
            continue
        se = t_data.get("sport_event", {})
        raw_start = se.get("start_time")
        confirmed = bool(se.get("start_time_confirmed"))
        if raw_start:
            dt_utc = dt.datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
            dt_est = dt_utc.astimezone(ZoneInfo("America/New_York")).replace(tzinfo=None)
            if confirmed:
                print(f"   🎉 Start time confirmed! Updating DB ID {gid}: {gdate} -> {dt_est}")
                if not dry_run:
                    cur.execute("""
                        UPDATE sports.data
                        SET date = %s,
                            start_time_confirmed = TRUE,
                            modified_at = NOW()
                        WHERE id = %s;
                    """, (dt_est, gid))
                    updated += 1
            else:
                print(f"   ⏳ Still unconfirmed (SR Time: {dt_est})")

    return updated


def main():
    load_dotenv(REPO_DIR / ".env")
    today_str = dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    parser = argparse.ArgumentParser(description="Fetch and update official Tennis start times from Sportradar v3 API.")
    parser.add_argument("--api-key", default=os.environ.get("SPORTRADAR_API_KEY", DEFAULT_SR_KEY), help="Sportradar API Key")
    parser.add_argument("--date", default=today_str, help=f"Target date YYYY-MM-DD (default: today {today_str})")
    parser.add_argument("--days-ahead", type=int, default=1, help="Number of upcoming days to include in schedule check (default: 1)")
    parser.add_argument("--days-back", type=int, default=1, help="Number of past days to include in lookback (default: 1)")
    parser.add_argument("--comp-id", help="Optional specific Sportradar competition ID (e.g. 2555 or sr:competition:2555)")
    parser.add_argument("--event-id", help="Optional specific Sportradar sport_event ID (e.g. 61449581 or sr:sport_event:61449581)")
    parser.add_argument("--competitions-file", default="competitions.json", help="Path to competitions.json file")
    parser.add_argument("--refresh-unconfirmed", action="store_true", help="Refresh only previously unconfirmed matches tracked in DB")
    parser.add_argument("--delay", type=float, default=1.0, help="Delay in seconds between API calls to respect rate limits (default: 1.0)")
    parser.add_argument("--dry-run", action="store_true", help="Preview matches without writing to database")
    args = parser.parse_args()

    conn = get_db_connection()
    cur = conn.cursor()
    ensure_db_schema(cur)

    print("=" * 70)
    print("🎾 Sportradar Tennis Start Time & Confirmation Monitor")
    print(f"Target Date:  {args.date} (Lookback: {args.days_back}d, Lookahead: {args.days_ahead}d)")
    print(f"Dry Run:      {args.dry_run}")
    print(f"Delay:        {args.delay:.1f}s")
    print("=" * 70 + "\n")

    # 1. Single Event Mode
    if args.event_id:
        print(f"🔍 Fetching single event timeline for: {args.event_id}...")
        t_data = fetch_event_timeline(args.event_id, args.api_key, delay=10.0)
        if t_data and "sport_event" in t_data:
            tot, matched, upd = match_and_update_tennis_games(cur, [t_data], dry_run=args.dry_run)
            print(f"\nSummary: Matched {matched}/1, Updated: {upd}")
        cur.close()
        conn.close()
        return

    # 2. Refresh Unconfirmed Mode
    if args.refresh_unconfirmed:
        upd = refresh_unconfirmed_from_db(cur, args.api_key, delay=args.delay, dry_run=args.dry_run)
        print(f"\nSummary: Confirmed & Updated {upd} pending matches.")
        cur.close()
        conn.close()
        return

    # 3. Schedule Date Range Mode (Standard Production Pipeline)
    base_dt = dt.datetime.strptime(args.date, "%Y-%m-%d").date()
    target_dates = []
    for d in range(-args.days_back, args.days_ahead + 1):
        target_dates.append((base_dt + dt.timedelta(days=d)).strftime("%Y-%m-%d"))

    total_events_scanned = 0
    total_matched_all = 0
    total_updated_all = 0

    for d_str in target_dates:
        summaries = fetch_daily_schedule_summaries(d_str, args.api_key, delay=args.delay)
        if summaries:
            tot, matched, upd = match_and_update_tennis_games(cur, summaries, dry_run=args.dry_run)
            total_events_scanned += tot
            total_matched_all += matched
            total_updated_all += upd

    print("\n" + "=" * 50)
    print("🏁 Sportradar Tennis Update Summary:")
    print(f"  Dates Scanned:          {', '.join(target_dates)}")
    print(f"  Sport Events Scanned:   {total_events_scanned}")
    print(f"  Matches Linked:         {total_matched_all}")
    print(f"  DB Records Updated:     {total_updated_all}")
    print("=" * 50)

def run_tennis_sportradar_sync(target_date=None, days_ahead=2, days_back=1, conn=None, dry_run=False, api_key=None):
    """
    Programmatic entrypoint to sync tennis start times from Sportradar.
    """
    if target_date is None:
        target_date = dt.datetime.now(ZoneInfo("America/New_York")).date()
    elif isinstance(target_date, str):
        target_date = dt.datetime.strptime(target_date, "%Y-%m-%d").date()

    if api_key is None:
        load_dotenv(REPO_DIR / ".env")
        api_key = os.environ.get("SPORTRADAR_API_KEY", DEFAULT_SR_KEY)

    close_conn = False
    if conn is None:
        conn = get_db_connection()
        close_conn = True

    try:
        cur = conn.cursor()
        ensure_db_schema(cur)

        target_dates = []
        for d in range(-days_back, days_ahead + 1):
            target_dates.append((target_date + dt.timedelta(days=d)).strftime("%Y-%m-%d"))

        total_events_scanned = 0
        total_matched = 0
        total_updated = 0

        for d_str in target_dates:
            summaries = fetch_daily_schedule_summaries(d_str, api_key, delay=1.0)
            if summaries:
                tot, matched, upd = match_and_update_tennis_games(cur, summaries, dry_run=dry_run)
                total_events_scanned += tot
                total_matched += matched
                total_updated += upd

        return {
            "dates": target_dates,
            "scanned": total_events_scanned,
            "matched": total_matched,
            "updated": total_updated,
        }
    finally:
        if close_conn:
            conn.close()


if __name__ == "__main__":
    main()

