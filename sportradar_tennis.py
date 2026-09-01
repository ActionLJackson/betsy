#!/usr/bin/env python3
from __future__ import annotations
"""
sportradar_tennis.py

Sportradar-specific Tennis Start Time, Live Scoring & Match Finalization Pipeline.

Capabilities:
1. Accurate Start Times & Confirmation Tracking:
   - Queries Sportradar Tennis v3 /schedules/{date}/summaries.json
   - Tracks official start time (UTC -> EST) and `start_time_confirmed` boolean flag.
2. Fast Match Finalization & Grading:
   - For all closed/ended matches, parses period_scores (games per set, tiebreaks)
   - Computes total games won (home_score, away_score), sets won (home_reg_score, away_reg_score)
   - Determines winner and assigns cover_ml
   - Marks is_final = TRUE, status = 'STATUS_FINAL', and triggers grade_sports_data_game(id).
3. Live In-Progress Score Updates:
   - Supports --live mode querying /schedules/live/summaries.json for active in-game scores.
4. Single Event Timeline Lookup:
   - Supports --event-id <sr_id> to inspect point-by-point / game-by-game timelines.

Usage:
  python sportradar_tennis.py                        # Sync today, yesterday, and upcoming days
  python sportradar_tennis.py --live                 # Fetch real-time live match scores
  python sportradar_tennis.py --date 2026-08-31      # Target specific date
  python sportradar_tennis.py --days-back 2          # Scan past 2 days to finalize older matches
  python sportradar_tennis.py --dry-run              # Preview matching and scores without DB write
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


def fetch_daily_schedule_summaries(target_date: str, api_key: str, delay: float = 1.0, max_cache_age_seconds: int = 1800) -> list[dict]:
    """
    Fetches all sport event summaries for a specific date (YYYY-MM-DD).
    Caches JSON results to disk in todays_splits/sr_tennis_{target_date}.json.gz.
    """
    cache_dir = REPO_DIR / "todays_splits"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_gz = cache_dir / f"sr_tennis_{target_date}.json.gz"
    cache_json = cache_dir / f"sr_tennis_{target_date}.json"

    # Check .json.gz first, then fallback to .json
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


def fetch_live_summaries(api_key: str, delay: float = 0.5) -> list[dict]:
    """Fetches real-time live tennis summaries from /schedules/live/summaries.json."""
    url = f"{SPORTRADAR_BASE_URL}/schedules/live/summaries.json"
    print(f"🔴 Fetching Sportradar live tennis summaries...")
    data = make_sr_request(url, api_key, delay=delay)
    if not data:
        return []
    return data.get("summaries", [])


def fetch_event_timeline(event_id: str, api_key: str, delay: float = 1.0) -> dict | None:
    """Fetches event timeline for a specific sport event ID (e.g. sr:sport_event:61449581)."""
    clean_id = event_id if event_id.startswith("sr:sport_event:") else f"sr:sport_event:{event_id}"
    url = f"{SPORTRADAR_BASE_URL}/sport_events/{clean_id}/timeline.json"
    return make_sr_request(url, api_key, delay=delay)


def match_and_sync_tennis_games(
    cur,
    events: list[dict],
    dry_run: bool = False,
    update_scores: bool = True,
) -> tuple[int, int, int, int]:
    """
    Matches Sportradar events to sports.data tennis games.
    Updates start times, confirmation status, and final scores.
    Returns (total_sr, matched, updated_times, finalized_scores).
    """
    total_sr = len(events)
    matched_count = 0
    updated_times = 0
    finalized_scores = 0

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
        return 0, 0, 0, 0

    min_date = min(dates_to_query)
    max_date = max(dates_to_query)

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
            is_unconf_zero = (not g["confirmed"]) or (g["date"].time() == dt.time(0, 0))
            max_days = 4 if is_unconf_zero else 1
            if abs((g["date"].date() - pev["game_date"]).days) > max_days:
                continue

            a_toks = g["away_tokens"]
            h_toks = g["home_tokens"]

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

                is_match_ended = st_status in ("closed", "ended") or m_status == "ended"

                if update_scores and is_match_ended and periods:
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
                        finalized_scores += 1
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
                    updated_times += 1
                    g["date"] = sr_start
                    g["confirmed"] = sr_conf
                    g["sr_id"] = sr_id
                break

    return total_sr, matched_count, updated_times, finalized_scores


def main():
    parser = argparse.ArgumentParser(description="Sportradar Tennis Start Time, Live Scoring & Match Finalization Pipeline.")
    parser.add_argument("--api-key", default=os.environ.get("SPORTRADAR_API_KEY", DEFAULT_SR_KEY), help="Sportradar API Key")
    parser.add_argument("--date", help="Specific target date in YYYY-MM-DD format (defaults to today)")
    parser.add_argument("--days-ahead", type=int, default=2, help="Number of upcoming days to scan (default: 2)")
    parser.add_argument("--days-back", type=int, default=1, help="Number of past days to scan (default: 1)")
    parser.add_argument("--live", action="store_true", help="Fetch real-time in-progress live summaries")
    parser.add_argument("--event-id", help="Inspect single Sportradar sport_event ID (e.g. sr:sport_event:74149554)")
    parser.add_argument("--no-scores", action="store_true", help="Only update start times, skip score finalization")
    parser.add_argument("--dry-run", action="store_true", help="Preview matches and scores without database write")
    args = parser.parse_args()

    print("🎾 Sportradar Tennis Start Time & Match Scoring Pipeline")
    print(f"   API Base: {SPORTRADAR_BASE_URL}")

    conn = get_db_connection()
    cur = conn.cursor()
    ensure_db_schema(cur)

    # 1. Single Event Timeline Lookup
    if args.event_id:
        print(f"\n🔍 Probing Single Sport Event: {args.event_id}...")
        t_data = fetch_event_timeline(args.event_id, args.api_key)
        if t_data:
            ev = t_data.get("sport_event", {})
            st = t_data.get("sport_event_status", {})
            print(f"Event: {ev.get('id')} | Start: {ev.get('start_time')} (Confirmed: {ev.get('start_time_confirmed')})")
            print(f"Status: {st.get('status')} ({st.get('match_status')}) | Sets: {st.get('home_score')}-{st.get('away_score')}")
            print(f"Period Scores: {st.get('period_scores')}")
        return

    # 2. Live Summaries
    if args.live:
        print("\n🔴 Fetching Live In-Progress Tennis Matches...")
        live_events = fetch_live_summaries(args.api_key)
        print(f"Found {len(live_events)} active matches globally.")
        total_sr, matched, upd_times, fin_scores = match_and_sync_tennis_games(
            cur, live_events, dry_run=args.dry_run, update_scores=(not args.no_scores)
        )
        print(f"\nLive Match Sync: {matched} linked to DB.")
        return

    # 3. Daily Schedule Scanning
    base_date = dt.date.fromisoformat(args.date) if args.date else dt.date.today()
    dates = []
    for i in range(-args.days_back, args.days_ahead + 1):
        dates.append(base_date + dt.timedelta(days=i))

    all_events = []
    for d in dates:
        d_str = d.isoformat()
        summaries = fetch_daily_schedule_summaries(d_str, args.api_key)
        all_events.extend(summaries)

    total_sr, matched, upd_times, fin_scores = match_and_sync_tennis_games(
        cur, all_events, dry_run=args.dry_run, update_scores=(not args.no_scores)
    )

    print("\n" + "=" * 50)
    print("🏁 Sportradar Tennis Sync Summary:")
    print(f"  Dates Scanned:          {', '.join(d.isoformat() for d in dates)}")
    print(f"  Sport Events Scanned:   {total_sr}")
    print(f"  Matches Linked in DB:   {matched}")
    print(f"  Start Times Updated:    {upd_times}")
    print(f"  Matches Finalized:      {fin_scores}")
    print("=" * 50)


if __name__ == "__main__":
    main()
