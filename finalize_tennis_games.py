#!/usr/bin/env python3
"""
Finalize unfinalized tennis matches in PostgreSQL sports.data.
Fetches official match outcomes, game totals, set scores, and updates dates for rescheduled matches.

Includes rate-limiting with randomized jitter and exponential backoff to avoid SofaScore bans/rate-limits.
"""

import argparse
import datetime
import glob
import gzip
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2
from curl_cffi import requests as cffi_requests
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_DIR))
sys.path.insert(0, str(REPO_DIR / "django"))

from update_game_start_times import (
    DB_DSN,
    load_team_translations,
    clean_team_name,
    teams_match_sofascore,
)

load_dotenv()


def clean_words(s):
    if not s:
        return set()
    s = re.sub(r'[^a-zA-Z\s]', '', str(s).lower())
    return set(s.split())


def index_pikkit_tennis_events(splits_dir="pikkit_splits"):
    pk_events = {}
    pattern = os.path.join(splits_dir, "pikkit_events_*.json.gz")
    files = sorted(glob.glob(pattern))

    for f in files:
        try:
            with gzip.open(f, "rt") as fp:
                data = json.load(fp)
                items = data if isinstance(data, list) else data.get("events", [])
                for item in items:
                    v = item.get("value", {})
                    pid = v.get("_id")
                    if not pid:
                        continue
                    ctx = v.get("event_context", {})
                    h_ctx = ctx.get("home", {})
                    a_ctx = ctx.get("away", {})
                    h_scoring = h_ctx.get("scoring")
                    a_scoring = a_ctx.get("scoring")
                    status = (v.get("status") or "").lower()

                    if h_scoring and a_scoring and isinstance(h_scoring, list) and isinstance(a_scoring, list):
                        h_games = sum(int(x) for x in h_scoring if isinstance(x, (int, float)))
                        a_games = sum(int(x) for x in a_scoring if isinstance(x, (int, float)))
                        h_sets = h_ctx.get("score")
                        a_sets = a_ctx.get("score")
                        is_final = status in ("closed", "finished", "final", "completed")
                        pk_events[pid] = {
                            "home_games": float(h_games),
                            "away_games": float(a_games),
                            "home_sets": float(h_sets) if h_sets is not None else None,
                            "away_sets": float(a_sets) if a_sets is not None else None,
                            "is_final": is_final,
                        }
        except Exception:
            pass
    return pk_events


def get_sofascore_session():
    session = cffi_requests.Session(impersonate="chrome124")
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.sofascore.com/",
    }
    session.headers.update(headers)
    session.challenge_blocked = False
    return session


def safe_delay(base_delay=1.5):
    """Adds a base delay plus randomized jitter to mimic human traffic and prevent rate-limiting."""
    jitter = random.uniform(0.4, 1.1)
    time.sleep(base_delay + jitter)


def finalize_tennis_games(days=7, base_delay=1.5, dry_run=False):
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    translations = load_team_translations(conn, "TEN")

    cur.execute("""
        SELECT id, home_team, away_team, date, is_final, status, home_score, away_score, pk_id
        FROM sports.data
        WHERE UPPER(sport) IN ('TEN', 'TENNIS')
          AND date >= NOW() - INTERVAL '%s days'
          AND (is_final IS NOT TRUE OR cover_ml IS NULL OR home_score IS NULL)
        ORDER BY date ASC, id ASC;
    """, (days,))
    games = cur.fetchall()

    print(f"🎾 Found {len(games)} unfinalized/pending tennis games in the last {days} days.", flush=True)
    print(f"⏱️ Rate limiting enabled: ~{base_delay:.1f}s base delay + randomized jitter per request.", flush=True)

    pk_events = index_pikkit_tennis_events(os.path.join(REPO_DIR, "pikkit_splits"))
    print(f"📦 Loaded {len(pk_events)} Pikkit cached events.", flush=True)

    session = get_sofascore_session()

    counts = {"finalized_pikkit": 0, "finalized_sofa": 0, "rescheduled": 0, "live": 0, "pending": 0}

    for idx, (gid, home, away, gdate, cur_final, cur_status, cur_h, cur_a, pk_id) in enumerate(games, 1):
        target_d = gdate.date() if isinstance(gdate, datetime.datetime) else gdate
        print(f"\n[{idx}/{len(games)}] ID {gid} | {gdate} | {away} @ {home}", flush=True)

        # 1. Try Pikkit cache first if pk_id is linked (0 API calls needed)
        if pk_id and pk_id in pk_events and pk_events[pk_id].get("is_final"):
            ev = pk_events[pk_id]
            h_games = ev["home_games"]
            a_games = ev["away_games"]
            h_sets = ev.get("home_sets")
            a_sets = ev.get("away_sets")

            cover_ml = 1 if (h_sets is not None and a_sets is not None and h_sets > a_sets) else (-1 if (h_sets is not None and a_sets is not None and a_sets > h_sets) else None)
            if cover_ml is None and h_games is not None and a_games is not None:
                cover_ml = 1 if h_games > a_games else (-1 if a_games > h_games else None)

            print(f"   🎯 [Pikkit Cache] Final Score: Games={a_games}-{h_games}, Sets={a_sets}-{h_sets}, Cover_ML={cover_ml}", flush=True)
            if not dry_run:
                cur.execute("""
                    UPDATE sports.data
                    SET home_score = %s,
                        away_score = %s,
                        home_reg_score = %s,
                        away_reg_score = %s,
                        is_final = TRUE,
                        status = 'STATUS_FINAL',
                        cover_ml = %s,
                        modified_at = NOW()
                    WHERE id = %s;
                """, (h_games, a_games, h_sets, a_sets, cover_ml, gid))
                try:
                    cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                except Exception:
                    pass
            counts["finalized_pikkit"] += 1
            continue

        if session.challenge_blocked:
            print("   ⚠️ SofaScore rate-limit/challenge active. Skipping remaining SofaScore calls for this run.", flush=True)
            counts["pending"] += 1
            continue

        # 2. Try SofaScore with polite rate-limiting
        clean_h = clean_team_name(home, "TEN", translations)
        clean_a = clean_team_name(away, "TEN", translations)
        h_words = clean_h.split()
        a_words = clean_a.split()

        queries = []
        if h_words and a_words:
            queries.append(f"{h_words[-1]} {a_words[-1]}")
            queries.append(f"{clean_h} {clean_a}")
            if len(h_words) >= 2 or len(a_words) >= 2:
                queries.append(f"{h_words[0]} {a_words[0]}")

        match_found = None
        for q in queries:
            safe_delay(base_delay)
            url = f"https://api.sofascore.com/api/v1/search/all?q={cffi_requests.utils.quote(q)}"
            try:
                r = session.get(url, timeout=7)
                if r.status_code in (403, 429):
                    print(f"   ⚠️ SofaScore responded with {r.status_code}. Backing off for 12 seconds...", flush=True)
                    time.sleep(12)
                    r = session.get(url, timeout=7)
                    if r.status_code in (403, 429):
                        print(f"   🛑 Persistent {r.status_code}. Stopping further requests.", flush=True)
                        session.challenge_blocked = True
                        break

                if r.status_code == 200:
                    data = r.json()
                    for item in data.get("results", []):
                        if item.get("type") == "event":
                            ent = item.get("entity", {})
                            ev_h = ent.get("homeTeam", {}).get("name", "")
                            ev_a = ent.get("awayTeam", {}).get("name", "")
                            sp_slug = (ent.get("tournament", {}).get("category", {}).get("sport", {}).get("slug") or ent.get("homeTeam", {}).get("sport", {}).get("slug") or "")
                            if sp_slug and sp_slug != "tennis":
                                continue
                            if teams_match_sofascore(clean_h, clean_a, ev_h, ev_a):
                                match_found = {
                                    "event_id": ent.get("id"),
                                    "ts": ent.get("startTimestamp"),
                                    "status_type": (ent.get("status", {}).get("type") or "").lower(),
                                    "ev_h": ev_h,
                                    "ev_a": ev_a,
                                }
                                break
                if match_found:
                    break
            except Exception as exc:
                print(f"   ⚠️ Search error on {q}: {exc}", flush=True)

        if not match_found:
            print(f"   ❌ [SofaScore] Match not found.", flush=True)
            counts["pending"] += 1
            continue

        event_id = match_found["event_id"]
        st_type = match_found["status_type"]
        ts = match_found["ts"]
        dt_est = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).astimezone(ZoneInfo("America/New_York")) if ts else None

        if st_type in ("finished", "closed"):
            try:
                safe_delay(base_delay)
                det_resp = session.get(f"https://api.sofascore.com/api/v1/event/{event_id}", timeout=7)
                if det_resp.status_code == 200:
                    det = det_resp.json().get("event", {})
                    h_score_obj = det.get("homeScore", {})
                    a_score_obj = det.get("awayScore", {})

                    # Check orientation
                    sofa_h = det.get("homeTeam", {}).get("name", "")
                    sofa_a = det.get("awayTeam", {}).get("name", "")
                    if clean_words(clean_h) & clean_words(sofa_a) and clean_words(clean_a) & clean_words(sofa_h):
                        h_score_obj, a_score_obj = a_score_obj, h_score_obj

                    h_sets = h_score_obj.get("current")
                    a_sets = a_score_obj.get("current")

                    h_periods = [h_score_obj.get(f"period{p}") for p in range(1, 6) if h_score_obj.get(f"period{p}") is not None]
                    a_periods = [a_score_obj.get(f"period{p}") for p in range(1, 6) if a_score_obj.get(f"period{p}") is not None]

                    h_games = sum(h_periods) if h_periods else None
                    a_games = sum(a_periods) if a_periods else None

                    cover_ml = 1 if (h_sets is not None and a_sets is not None and h_sets > a_sets) else (-1 if (h_sets is not None and a_sets is not None and a_sets > h_sets) else None)
                    if cover_ml is None and h_games is not None and a_games is not None:
                        cover_ml = 1 if h_games > a_games else (-1 if a_games > h_games else None)

                    print(f"   🎯 [SofaScore] Final Score: Games={a_games}-{h_games}, Sets={a_sets}-{h_sets}, Winner={'Home' if cover_ml==1 else 'Away'}", flush=True)

                    if not dry_run:
                        cur.execute("""
                            UPDATE sports.data
                            SET home_score = %s,
                                away_score = %s,
                                home_reg_score = %s,
                                away_reg_score = %s,
                                is_final = TRUE,
                                status = 'STATUS_FINAL',
                                cover_ml = %s,
                                date = COALESCE(%s, date),
                                modified_at = NOW()
                            WHERE id = %s;
                        """, (h_games, a_games, h_sets, a_sets, cover_ml, dt_est, gid))
                        try:
                            cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                        except Exception:
                            pass
                    counts["finalized_sofa"] += 1
                else:
                    print(f"   ❌ Event detail returned {det_resp.status_code}", flush=True)
                    counts["pending"] += 1
            except Exception as e:
                print(f"   ❌ Error fetching details for {event_id}: {e}", flush=True)
                counts["pending"] += 1

        elif st_type in ("notstarted",):
            print(f"   📅 [Upcoming Match]: Official start time is {dt_est.strftime('%Y-%m-%d %H:%M %Z') if dt_est else 'N/A'}", flush=True)
            if not dry_run and dt_est:
                cur.execute("""
                    UPDATE sports.data
                    SET date = %s,
                        status = 'STATUS_SCHEDULED',
                        start_time_confirmed = TRUE,
                        modified_at = NOW()
                    WHERE id = %s;
                """, (dt_est, gid))
            counts["rescheduled"] += 1

        elif st_type in ("inprogress",):
            print(f"   ⚡ [Live In-Progress]", flush=True)
            if not dry_run:
                cur.execute("""
                    UPDATE sports.data
                    SET status = 'STATUS_IN_PROGRESS',
                        date = COALESCE(%s, date),
                        modified_at = NOW()
                    WHERE id = %s;
                """, (dt_est, gid))
            counts["live"] += 1

    cur.close()
    conn.close()

    print("\n" + "=" * 60, flush=True)
    print(f"🎾 Finalize Tennis Complete:")
    print(f"   Finalized via Pikkit Cache: {counts['finalized_pikkit']}")
    print(f"   Finalized via SofaScore:    {counts['finalized_sofa']}")
    print(f"   Updated Dates (Future):     {counts['rescheduled']}")
    print(f"   Live In-Progress:           {counts['live']}")
    print(f"   Still Pending/Not Found:    {counts['pending']}")
    print("=" * 60, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Finalize tennis games with safe SofaScore rate limits.")
    parser.add_argument("--days", type=int, default=5, help="Number of past days to check (default: 5)")
    parser.add_argument("--delay", type=float, default=1.6, help="Base delay in seconds between SofaScore requests (default: 1.6)")
    parser.add_argument("--dry-run", action="store_true", help="Preview mode without DB updates")
    args = parser.parse_args()

    finalize_tennis_games(days=args.days, base_delay=args.delay, dry_run=args.dry_run)
