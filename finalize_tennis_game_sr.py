#!/usr/bin/env python3
"""
finalize_tennis_game_sr.py

Finalizes unfinalized tennis matches in PostgreSQL sports.data using Sportradar Tennis API.
Fetches official match outcomes, game totals, set scores, tiebreak data, and start time updates.

Capabilities:
1. Pikkit Cache Priority: Checks cached Pikkit splits first for zero-network finalization.
2. Sportradar Tennis v3 Integration:
   - Queries /schedules/{date}/summaries.json for historical & current daily schedules.
   - Queries /schedules/live/summaries.json for active in-progress matches.
3. Player & Match Matching:
   - Matches Sportradar competitors against sports.data home_team and away_team.
   - Handles name variations ('Dimitrov, Grigor', 'Griekspoor T.', 'Cretu, Cezar (2001)').
   - Detects match orientation (direct vs reverse home/away).
4. Grading & Score Assignment:
   - Sets home_score & away_score to total games won.
   - Sets home_reg_score & away_reg_score to sets won.
   - Sets cover_ml = 1 (home win) or -1 (away win).
   - Sets is_final = TRUE, status = 'STATUS_FINAL', start_time_confirmed = TRUE, sr_id.
   - Calls PostgreSQL grade_sports_data_game(id) to grade spreads, totals, and moneylines.
5. Polite Caching & Rate Limiting:
   - Caches daily JSON summaries to todays_splits/sr_tennis_{date}.json.
"""

import argparse
import datetime as dt
import glob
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
sys.path.insert(0, str(REPO_DIR))
sys.path.insert(0, str(REPO_DIR / "django"))

from update_game_start_times import (
    DB_DSN,
    load_team_translations,
    clean_team_name,
    teams_match_sofascore,
)

load_dotenv(REPO_DIR / ".env")

DEFAULT_SR_KEY = os.environ.get("SPORTRADAR_API_KEY", "AMTh0SlyFBhhmYqjBZF5sJckf7SAcFSLoR1lMrDj")
SPORTRADAR_BASE_URL = "https://api.sportradar.com/tennis/trial/v3/en"


def strip_accents(text: str) -> str:
    if not text:
        return ""
    return "".join(
        c for c in unicodedata.normalize("NFD", str(text))
        if unicodedata.category(c) != "Mn"
    )


def normalize_competitor_name(name: str) -> set[str]:
    """Extracts significant tokens from competitor names."""
    if not name:
        return set()
    s = strip_accents(str(name).lower())
    s = re.sub(r"\(\d+\)", "", s)  # remove birth years like (2001)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    tokens = {t for t in s.split() if len(t) > 1 and t not in ("men", "women", "singles", "doubles", "atp", "wta", "itf", "utr")}
    return tokens


def clean_words(s: str) -> set[str]:
    if not s:
        return set()
    s = re.sub(r'[^a-zA-Z\s]', '', str(s).lower())
    return set(s.split())


def index_pikkit_tennis_events(splits_dir="pikkit_splits") -> dict:
    """Indexes cached Pikkit tennis events for instant local match grading."""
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


def make_sr_request(url: str, api_key: str, delay: float = 1.0) -> dict | None:
    """Executes a GET request to Sportradar API with rate limit backoff and error handling."""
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
            print(f"   ⏳ Sportradar 429 Rate Limit: sleeping 3s and retrying...", file=sys.stderr)
            time.sleep(3.0)
            return make_sr_request(url, api_key, delay=1.0)
        else:
            print(f"   ⚠️ Sportradar HTTP {e.code} Error: {url}", file=sys.stderr)
        return None
    except Exception as e:
        print(f"   ⚠️ Network Error: {url} -> {e}", file=sys.stderr)
        return None


def fetch_daily_schedule_summaries(target_date: str, api_key: str, delay: float = 1.0, max_cache_age_seconds: int = 1800) -> list[dict]:
    """Fetches and caches daily schedule summaries for target date (YYYY-MM-DD)."""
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
                        return summaries
            except Exception:
                pass

    url = f"{SPORTRADAR_BASE_URL}/schedules/{target_date}/summaries.json"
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
    """Fetches real-time active tennis match summaries."""
    url = f"{SPORTRADAR_BASE_URL}/schedules/live/summaries.json"
    data = make_sr_request(url, api_key, delay=delay)
    if not data:
        return []
    return data.get("summaries", [])


def finalize_tennis_games_sr(days: int = 5, delay: float = 1.0, live: bool = True, dry_run: bool = False, api_key: str = DEFAULT_SR_KEY):
    """
    Main finalization runner using Sportradar Tennis API.
    Replaces SofaScore with Sportradar for accurate start times, scores, and match grading.
    """
    dsn = os.environ.get("DATABASE_URL") or DB_DSN
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    cur = conn.cursor()

    # Ensure schema columns exist
    cur.execute("ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS sr_id text;")
    cur.execute("ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS start_time_confirmed boolean DEFAULT false;")

    translations = load_team_translations(conn, "TEN")

    cur.execute("""
        SELECT id, home_team, away_team, date, is_final, status, home_score, away_score, pk_id, sr_id
        FROM sports.data
        WHERE UPPER(sport) IN ('TEN', 'TENNIS', 'ATP', 'WTA')
          AND date >= NOW() - INTERVAL '%s days'
          AND (is_final IS NOT TRUE OR cover_ml IS NULL OR home_score IS NULL)
        ORDER BY date ASC, id ASC;
    """, (days,))
    games = cur.fetchall()

    print(f"🎾 Found {len(games)} unfinalized/pending tennis games in the last {days} days.", flush=True)
    print(f"📡 Using Sportradar Tennis API (v3) for real-time start times and match finalization.", flush=True)

    pk_events = index_pikkit_tennis_events(os.path.join(REPO_DIR, "pikkit_splits"))
    print(f"📦 Loaded {len(pk_events)} Pikkit cached events.", flush=True)

    # 1. Preload Sportradar daily summaries across date range
    today = dt.date.today()
    dates_to_fetch = [today - dt.timedelta(days=i) for i in range(days + 1)]
    dates_to_fetch.extend([today + dt.timedelta(days=i) for i in range(1, 3)])

    sr_events = []
    seen_sr_ids = set()

    for d in sorted(set(dates_to_fetch)):
        d_str = d.strftime("%Y-%m-%d")
        daily = fetch_daily_schedule_summaries(d_str, api_key=api_key, delay=delay)
        for ev in daily:
            sid = ev.get("sport_event", {}).get("id")
            if sid and sid not in seen_sr_ids:
                seen_sr_ids.add(sid)
                sr_events.append(ev)

    if live:
        live_events = fetch_live_summaries(api_key=api_key, delay=0.5)
        for ev in live_events:
            sid = ev.get("sport_event", {}).get("id")
            if sid and sid not in seen_sr_ids:
                seen_sr_ids.add(sid)
                sr_events.append(ev)

    print(f"📊 Preloaded {len(sr_events)} Sportradar match summaries across {len(dates_to_fetch)} dates.", flush=True)

    # Index parsed Sportradar events
    parsed_sr = []
    for ev in sr_events:
        se = ev.get("sport_event", {})
        st = ev.get("sport_event_status", {})
        sid = se.get("id")
        raw_start = se.get("start_time")
        confirmed = bool(se.get("start_time_confirmed"))
        comps = se.get("competitors", [])

        if not sid or not raw_start or len(comps) < 2:
            continue

        try:
            dt_utc = dt.datetime.fromisoformat(raw_start.replace("Z", "+00:00"))
            dt_est = dt_utc.astimezone(ZoneInfo("America/New_York")).replace(tzinfo=None)
        except Exception:
            continue

        c1_name = comps[0].get("name", "")
        c2_name = comps[1].get("name", "")
        c1_id = comps[0].get("id")
        c2_id = comps[1].get("id")

        parsed_sr.append({
            "sr_id": sid,
            "start_time_est": dt_est,
            "game_date": dt_est.date(),
            "confirmed": confirmed,
            "c1_name": c1_name,
            "c2_name": c2_name,
            "c1_id": c1_id,
            "c2_id": c2_id,
            "c1_tokens": normalize_competitor_name(c1_name),
            "c2_tokens": normalize_competitor_name(c2_name),
            "status": (st.get("status") or "").lower(),
            "match_status": (st.get("match_status") or "").lower(),
            "winner_id": st.get("winner_id"),
            "c1_sets": st.get("home_score"),
            "c2_sets": st.get("away_score"),
            "periods": st.get("period_scores", []),
        })

    counts = {"finalized_pikkit": 0, "finalized_sr": 0, "rescheduled": 0, "live": 0, "pending": 0}

    for idx, (gid, home, away, gdate, cur_final, cur_status, cur_h, cur_a, pk_id, cur_sr_id) in enumerate(games, 1):
        gdate_val = gdate.replace(tzinfo=None) if isinstance(gdate, dt.datetime) and gdate.tzinfo else gdate
        g_date_only = gdate_val.date() if isinstance(gdate_val, dt.datetime) else gdate_val
        print(f"\n[{idx}/{len(games)}] ID {gid} | {gdate_val} | {away} @ {home}", flush=True)

        # 1. Check Pikkit cache first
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

        # 2. Match against Sportradar events
        clean_h = clean_team_name(home, "TEN", translations)
        clean_a = clean_team_name(away, "TEN", translations)
        h_tokens = normalize_competitor_name(clean_h)
        a_tokens = normalize_competitor_name(clean_a)

        matched_sr = None
        is_direct = True

        # Try direct sr_id match if available
        if cur_sr_id:
            for srev in parsed_sr:
                if srev["sr_id"] == cur_sr_id:
                    matched_sr = srev
                    c1_toks = srev["c1_tokens"]
                    is_direct = bool(c1_toks.intersection(a_tokens)) or not bool(c1_toks.intersection(h_tokens))
                    break

        # If not matched by sr_id, match by competitor tokens within reasonable date window (+/- 3 days)
        if not matched_sr:
            for srev in parsed_sr:
                day_diff = abs((srev["game_date"] - g_date_only).days)
                if day_diff > 3:
                    continue

                c1_toks = srev["c1_tokens"]
                c2_toks = srev["c2_tokens"]

                match_dir = bool(c1_toks.intersection(a_tokens)) and bool(c2_toks.intersection(h_tokens))
                match_rev = bool(c1_toks.intersection(h_tokens)) and bool(c2_toks.intersection(a_tokens))

                if not (match_dir or match_rev):
                    # Fuzzy match fallback using teams_match_sofascore logic
                    c1_n = srev["c1_name"]
                    c2_n = srev["c2_name"]
                    if teams_match_sofascore(clean_h, clean_a, c2_n, c1_n):
                        match_dir = True
                    elif teams_match_sofascore(clean_h, clean_a, c1_n, c2_n):
                        match_rev = True

                if match_dir:
                    matched_sr = srev
                    is_direct = True
                    break
                elif match_rev:
                    matched_sr = srev
                    is_direct = False
                    break

        if not matched_sr:
            print(f"   ❌ [Sportradar] Match not found in schedule summaries.", flush=True)
            counts["pending"] += 1
            continue

        sr_id = matched_sr["sr_id"]
        sr_start = matched_sr["start_time_est"]
        sr_conf = matched_sr["confirmed"]
        st_status = matched_sr["status"]
        m_status = matched_sr["match_status"]
        winner_id = matched_sr["winner_id"]
        periods = matched_sr["periods"]
        c1_id = matched_sr["c1_id"]
        c1_sets = matched_sr["c1_sets"]
        c2_sets = matched_sr["c2_sets"]

        is_ended = st_status in ("closed", "ended") or m_status == "ended"

        if is_ended and periods:
            c1_games = sum(p.get("home_score", 0) for p in periods if isinstance(p.get("home_score"), (int, float)))
            c2_games = sum(p.get("away_score", 0) for p in periods if isinstance(p.get("away_score"), (int, float)))

            a_games = c1_games if is_direct else c2_games
            h_games = c2_games if is_direct else c1_games
            a_sets = c1_sets if is_direct else c2_sets
            h_sets = c2_sets if is_direct else c1_sets

            # Determine winner
            if winner_id:
                winner_is_c1 = (winner_id == c1_id)
                winner_is_home = (not winner_is_c1) if is_direct else winner_is_c1
                cover_ml = 1 if winner_is_home else -1
            else:
                if h_sets is not None and a_sets is not None and h_sets != a_sets:
                    cover_ml = 1 if h_sets > a_sets else -1
                elif h_games is not None and a_games is not None and h_games != a_games:
                    cover_ml = 1 if h_games > a_games else -1
                else:
                    cover_ml = None

            winner_name = home if cover_ml == 1 else (away if cover_ml == -1 else "Tie/Push")
            print(f"   🏆 [Sportradar Final] Games: {away} {a_games} - {home} {h_games} | Sets: {a_sets}-{h_sets} | Winner: {winner_name} (ML: {cover_ml})", flush=True)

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
                        start_time_confirmed = TRUE,
                        sr_id = %s,
                        modified_at = NOW()
                    WHERE id = %s;
                """, (h_games, a_games, h_sets, a_sets, cover_ml, sr_start, sr_id, gid))
                try:
                    cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                except Exception:
                    pass
            counts["finalized_sr"] += 1

        elif st_status in ("notstarted", "not_started"):
            conf_str = "CONFIRMED" if sr_conf else "ESTIMATED"
            print(f"   📅 [Upcoming Match]: Start time is {sr_start.strftime('%Y-%m-%d %H:%M')} [{conf_str}] (SR: {sr_id})", flush=True)
            if not dry_run and sr_start:
                cur.execute("""
                    UPDATE sports.data
                    SET date = %s,
                        status = 'STATUS_SCHEDULED',
                        start_time_confirmed = %s,
                        sr_id = %s,
                        modified_at = NOW()
                    WHERE id = %s;
                """, (sr_start, sr_conf, sr_id, gid))
            counts["rescheduled"] += 1

        elif st_status in ("live", "inprogress", "in_progress", "interrupted"):
            print(f"   ⚡ [Live In-Progress] (SR: {sr_id})", flush=True)
            if not dry_run:
                cur.execute("""
                    UPDATE sports.data
                    SET status = 'STATUS_IN_PROGRESS',
                        date = COALESCE(%s, date),
                        sr_id = %s,
                        modified_at = NOW()
                    WHERE id = %s;
                """, (sr_start, sr_id, gid))
            counts["live"] += 1
        else:
            print(f"   ⏳ [Status: {st_status}] Pending match completion.", flush=True)
            counts["pending"] += 1

    cur.close()
    conn.close()

    print("\n" + "=" * 60, flush=True)
    print(f"🎾 Sportradar Tennis Finalization Summary:")
    print(f"   Finalized via Pikkit Cache:     {counts['finalized_pikkit']}")
    print(f"   Finalized via Sportradar API:   {counts['finalized_sr']}")
    print(f"   Rescheduled Start Times:        {counts['rescheduled']}")
    print(f"   Live In-Progress:               {counts['live']}")
    print(f"   Still Pending/Unresolved:       {counts['pending']}")
    print("=" * 60, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Finalize tennis games with Sportradar Tennis API.")
    parser.add_argument("--days", type=int, default=5, help="Number of past days to check (default: 5)")
    parser.add_argument("--delay", type=float, default=0.5, help="Delay in seconds between API requests (default: 0.5)")
    parser.add_argument("--no-live", dest="live", action="store_false", help="Skip fetching live summaries")
    parser.add_argument("--api-key", default=DEFAULT_SR_KEY, help="Sportradar API key override")
    parser.add_argument("--dry-run", action="store_true", help="Preview mode without DB updates")
    args = parser.parse_args()

    finalize_tennis_games_sr(
        days=args.days,
        delay=args.delay,
        live=args.live,
        dry_run=args.dry_run,
        api_key=args.api_key,
    )
