#!/usr/bin/env python3
"""
backfill_cbb_pikkit.py

Polite, resumable, lock-friendly historical Pikkit backfill for CBB (or other sports).

Key design guarantees:
  1. STRICTLY UPDATE-ONLY on `sports.data` (never inserts new games; obeys Golden Ingestion Rule).
  2. Never starves live cron jobs: acquires `pikkit_lock` ONLY per individual HTTP request
     (event list fetch or single event detail fetch) and releases immediately afterward.
  3. Zero wasted API calls:
       - Uses cached daily event lists (`pikkit_splits/pikkit_events_<league>_<date>.json.gz`).
       - Uses cached event payloads (`pikkit_splits/` & `pikkit_db/clean/`) with 0 network calls.
       - Pre-matches each event from the daily list against `sports.data` rows that are STILL
         missing `pk_id`, `tickets_pk`, or `total_wagered_pk` before ever calling `/event/foryou/`.
  4. Processes dates NEWEST-FIRST by default so the current season (e.g. Nov 2026 blackout dates
     like Nov 3, 4, 6, 7, 8, 9) finishes in ~30-45 minutes before walking backward through
     last season (2025-26).
  5. Safe to stop and re-run at any time; caches every fetched JSON response.

Usage:
  python3 backfill_cbb_pikkit.py --start-date 2025-11-01 --end-date 2026-11-21
  python3 backfill_cbb_pikkit.py --start-date 2026-11-01 --end-date 2026-11-20
  python3 backfill_cbb_pikkit.py --dates 2026-11-03 2026-11-07
  python3 backfill_cbb_pikkit.py --dry-run --dates 2026-11-03
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import gzip
import json
import os
from pathlib import Path
import sys
import time
from zoneinfo import ZoneInfo

import psycopg2

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from importers.import_pikkit_raw_json import DB_DSN, parse_single_pikkit_dict
from pikkit_cache import find_cached_response, save_cached_response
from pikkit_get_league import fetch_event_foryou, fetch_event_list, load_dotenv
from pikkit_lock import PikkitLockBusy, PikkitLockTimeout, pikkit_lock
from pikkit_probe_event_range import (
    UPDATE_TARGET_GAME_SQL,
    find_matching_dk_game,
    load_team_translations_map,
)

EASTERN_TZ = ZoneInfo("America/New_York")

SPORT_TO_PIKKIT_LEAGUE = {
    "CBB": "ncaam",
    "NCAAM": "ncaam",
    "NCAAB": "ncaam",
    "NBA": "nba",
    "NHL": "nhl",
    "MLB": "mlb",
    "WNBA": "wnba",
    "CFB": "ncaafb",
    "NFL": "nfl",
}


def read_fresh_session_id(fallback: str = "") -> str:
    """Reads the latest PIKKIT_SESSION_ID from .env.local/.env (in case session rotated overnight)."""
    for filename in (".env.local", ".env"):
        path = REPO_DIR / filename
        if not path.is_file():
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    if key.strip() == "PIKKIT_SESSION_ID":
                        cleaned = val.strip().strip('"').strip("'")
                        if cleaned:
                            os.environ["PIKKIT_SESSION_ID"] = cleaned
                            return cleaned
        except Exception:
            pass
    return os.environ.get("PIKKIT_SESSION_ID", fallback).strip()


def parse_event_list_start_et(raw_start_time: str | None, fallback_date_str: str) -> datetime:
    if raw_start_time:
        try:
            dt_utc = datetime.fromisoformat(str(raw_start_time).replace("Z", "+00:00"))
            return dt_utc.astimezone(EASTERN_TZ).replace(tzinfo=None)
        except Exception:
            pass
    return datetime.strptime(fallback_date_str, "%Y-%m-%d")


def load_missing_dates(cur, sport: str, start_date: str, end_date: str) -> list[tuple[str, int]]:
    cur.execute(
        """
        SELECT date::date AS dt, COUNT(*) AS missing_cnt
        FROM sports.data
        WHERE UPPER(TRIM(sport)) = UPPER(%s)
          AND date::date BETWEEN %s::date AND %s::date
          AND (is_final IS TRUE OR (home_score IS NOT NULL AND away_score IS NOT NULL) OR date < NOW() - INTERVAL '3 hours')
          AND (pk_id IS NULL OR tickets_pk IS NULL OR total_wagered_pk IS NULL)
        GROUP BY 1
        ORDER BY 1 DESC;
        """,
        (sport, start_date, end_date),
    )
    return [(str(r[0]), int(r[1])) for r in cur.fetchall()]


def load_enriched_pk_ids(cur, sport: str, date_str: str) -> set[str]:
    """Return pk_ids already fully populated in sports.data around `date_str` (+/- 1 day)."""
    cur.execute(
        """
        SELECT pk_id
        FROM sports.data
        WHERE UPPER(TRIM(sport)) = UPPER(%s)
          AND date::date BETWEEN %s::date - 1 AND %s::date + 1
          AND pk_id IS NOT NULL
          AND tickets_pk IS NOT NULL
          AND total_wagered_pk IS NOT NULL;
        """,
        (sport, date_str, date_str),
    )
    return {r[0] for r in cur.fetchall() if r[0]}


def load_missing_row_ids(cur, sport: str, date_str: str) -> set[int]:
    """Return sports.data row IDs around `date_str` (+/- 1 day) that still need Pikkit data."""
    cur.execute(
        """
        SELECT id
        FROM sports.data
        WHERE UPPER(TRIM(sport)) = UPPER(%s)
          AND date::date BETWEEN %s::date - 1 AND %s::date + 1
          AND (pk_id IS NULL OR tickets_pk IS NULL OR total_wagered_pk IS NULL);
        """,
        (sport, date_str, date_str),
    )
    return {int(r[0]) for r in cur.fetchall()}


def get_or_fetch_event_list(
    session_id: str,
    date_str: str,
    league: str,
    refresh_events: bool = False,
    lock_timeout: float = 180.0,
) -> list | None:
    events_file = REPO_DIR / "pikkit_splits" / f"pikkit_events_{league}_{date_str}.json.gz"
    if events_file.exists() and not refresh_events:
        try:
            with gzip.open(events_file, "rt", encoding="utf-8") as fh:
                cached = json.load(fh)
            if isinstance(cached, list) and len(cached) > 0:
                return cached
        except Exception as exc:
            print(f"   [Cache Warning] Could not read {events_file.name}: {exc}", flush=True)

    # Acquire lock ONLY for fetching this date's event list, then immediately release
    try:
        with pikkit_lock(blocking=True, timeout=lock_timeout, caller="backfill_cbb_pikkit"):
            events = fetch_event_list(session_id, date_str, league)
    except (PikkitLockBusy, PikkitLockTimeout) as exc:
        print(f"   [Lock] Timed out waiting for Pikkit lock on {date_str}: {exc}", flush=True)
        return []

    if events is None:
        # HTTP 403 or hard auth failure
        return None

    try:
        events_file.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(events_file, "wt", encoding="utf-8") as fh:
            json.dump(events, fh)
    except Exception as exc:
        print(f"   [Cache Warning] Could not save {events_file.name}: {exc}", flush=True)

    return events


def apply_event_to_db(
    cur,
    event_id: str,
    event_data: dict,
    translations: dict,
    dry_run: bool = False,
) -> tuple[bool, int | None, str]:
    parsed = parse_single_pikkit_dict(event_data)
    if not parsed:
        return False, None, "unparseable payload"

    matched_id, m_away, m_home = find_matching_dk_game(cur, parsed, translations=translations)
    if not matched_id:
        return False, None, f"no sports.data match ({parsed.get('away_team')} @ {parsed.get('home_team')})"

    parsed["target_id"] = matched_id
    vol = parsed.get("total_wagered_pk")
    vol_s = f"${vol:,.0f}" if isinstance(vol, (int, float)) else "—"
    sp_t = parsed.get("tickets_pk")
    sp_c = parsed.get("cash_pk")
    ml_t = parsed.get("tickets_pk_ml")
    ml_c = parsed.get("cash_pk_ml")
    lm_s = parsed.get("lm_spread_change_pk")
    lm_m = parsed.get("lm_ml_change_pk")

    summary = (
        f"ID {matched_id}: {m_away} @ {m_home} (pk_id={event_id}) "
        f"| Sp {sp_t}/{sp_c} ML {ml_t}/{ml_c} | Vol {vol_s} | LM sp={lm_s} ml={lm_m}"
    )
    if dry_run:
        return True, matched_id, f"[DRY RUN] Would update {summary}"

    cur.execute(UPDATE_TARGET_GAME_SQL, parsed)
    return True, matched_id, f"Updated {summary}"


def main() -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="Polite, resumable historical Pikkit backfill for CBB.")
    parser.add_argument("--sport", default="CBB", help="Canonical sports.data sport code (default: CBB)")
    parser.add_argument("--start-date", default="2025-11-01", help="Earliest date YYYY-MM-DD (default: 2025-11-01)")
    parser.add_argument(
        "--end-date",
        default=(datetime.now(EASTERN_TZ) - timedelta(days=1)).strftime("%Y-%m-%d"),
        help="Latest date YYYY-MM-DD (default: yesterday ET)",
    )
    parser.add_argument("--dates", nargs="*", help="Explicit list of YYYY-MM-DD dates to backfill (newest-first)")
    parser.add_argument("--limit-dates", type=int, default=0, help="Optional cap on number of dates to process")
    parser.add_argument("--max-fetches", type=int, default=0, help="Optional cap on network /event/foryou/ calls")
    parser.add_argument("--refresh-events", action="store_true", help="Force re-fetch of daily event lists")
    parser.add_argument("--delay", type=float, default=0.5, help="Small extra pause after releasing lock (global >=10s still enforced)")
    parser.add_argument("--dry-run", action="store_true", help="Do not write DB updates (still lists/pre-matches)")
    parser.add_argument("--no-network", action="store_true", help="Only import already-cached event files")
    args = parser.parse_args()

    load_dotenv()
    session_id = os.environ.get("PIKKIT_SESSION_ID", "").strip()
    if not session_id and not args.no_network:
        print("ERROR: PIKKIT_SESSION_ID not found in environment/.env", file=sys.stderr)
        return 1

    sport = args.sport.strip().upper()
    league = SPORT_TO_PIKKIT_LEAGUE.get(sport, sport.lower())

    conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
    conn.autocommit = True
    cur = conn.cursor()
    translations = load_team_translations_map(cur)

    if args.dates:
        date_plan = [(d.strip(), -1) for d in args.dates]
    else:
        date_plan = load_missing_dates(cur, sport, args.start_date, args.end_date)

    if args.limit_dates and args.limit_dates > 0:
        date_plan = date_plan[: args.limit_dates]

    print(
        f"=== Pikkit Historical Backfill ({sport} -> league={league}) | "
        f"{len(date_plan)} date(s) queued | dry_run={args.dry_run} ===",
        flush=True,
    )

    total_enriched = 0
    total_cache_hits = 0
    total_network_fetches = 0
    total_skipped_already_done = 0
    total_skipped_no_db_need = 0
    consecutive_failures = 0

    for idx, (date_str, est_missing) in enumerate(date_plan, 1):
        missing_row_ids = load_missing_row_ids(cur, sport, date_str)
        if not missing_row_ids:
            print(f"[{idx}/{len(date_plan)}] {date_str}: 0 missing rows remaining, skipping.", flush=True)
            continue

        enriched_pk_ids = load_enriched_pk_ids(cur, sport, date_str)
        print(
            f"\n[{idx}/{len(date_plan)}] === {date_str} (est_missing={est_missing}, window_missing_rows={len(missing_row_ids)}) ===",
            flush=True,
        )

        if args.no_network:
            ev_file = REPO_DIR / "pikkit_splits" / f"pikkit_events_{league}_{date_str}.json.gz"
            if not ev_file.exists():
                print(f"   [No-Network] No cached event list {ev_file.name}, skipping.", flush=True)
                continue
            with gzip.open(ev_file, "rt", encoding="utf-8") as fh:
                events = json.load(fh)
        else:
            session_id = read_fresh_session_id(session_id)
            events = get_or_fetch_event_list(
                session_id,
                date_str,
                league,
                refresh_events=args.refresh_events,
            )
            if events is None:
                print("ERROR: Pikkit returned HTTP 403 on event list fetch. Stopping cleanly.", file=sys.stderr, flush=True)
                break

        if not events:
            print(f"   No Pikkit events returned for {date_str}.", flush=True)
            continue

        day_enriched = 0
        day_fetched = 0
        day_cached = 0

        for item in events:
            if not isinstance(item, dict) or item.get("type") != "event":
                continue
            val = item.get("value") or {}
            event_id = val.get("_id")
            if not event_id:
                continue

            if event_id in enriched_pk_ids:
                total_skipped_already_done += 1
                continue

            # Pre-match against missing sports.data rows before spending a network call
            ev_info = val.get("event_info") or {}
            away_full = (ev_info.get("away") or {}).get("full") or ""
            home_full = (ev_info.get("home") or {}).get("full") or ""
            start_et = parse_event_list_start_et(val.get("start_time"), date_str)

            probe_parsed = {
                "pk_id": event_id,
                "sport": sport,
                "game_date": start_et,
                "away_team": away_full,
                "home_team": home_full,
            }
            pre_id, _, _ = find_matching_dk_game(cur, probe_parsed, translations=translations)
            if not pre_id or pre_id not in missing_row_ids:
                total_skipped_no_db_need += 1
                continue

            cached_data, cached_path = find_cached_response(event_id)
            if cached_data:
                event_data = cached_data
                day_cached += 1
                total_cache_hits += 1
            elif args.no_network:
                continue
            else:
                if args.max_fetches and total_network_fetches >= args.max_fetches:
                    print(f"Reached --max-fetches={args.max_fetches}. Stopping cleanly.", flush=True)
                    conn.close()
                    return 0

                # Acquire lock ONLY around this single event fetch, then release immediately
                event_data = None
                try:
                    with pikkit_lock(blocking=True, timeout=180.0, caller="backfill_cbb_pikkit"):
                        session_id = read_fresh_session_id(session_id)
                        event_data = fetch_event_foryou(event_id, session_id, delay=0.0)
                except (PikkitLockBusy, PikkitLockTimeout) as exc:
                    print(f"   [Lock] Timed out waiting for lock on {event_id}: {exc}", flush=True)
                    continue

                total_network_fetches += 1
                day_fetched += 1

                if not event_data:
                    consecutive_failures += 1
                    print(f"   [Warn] Empty/failed fetch for {event_id} ({away_full} @ {home_full}) [consec={consecutive_failures}]", flush=True)
                    if consecutive_failures >= 5:
                        print("ERROR: 5 consecutive Pikkit fetch failures (possible 403/rate limit). Stopping cleanly.", file=sys.stderr, flush=True)
                        conn.close()
                        return 2
                    continue

                consecutive_failures = 0
                try:
                    save_cached_response(event_id, event_data, target_dir="pikkit_splits", mirror_clean=True)
                except Exception as exc:
                    print(f"   [Cache Warning] Failed saving {event_id}: {exc}", flush=True)

            ok, matched_id, msg = apply_event_to_db(cur, event_id, event_data, translations, dry_run=args.dry_run)
            if ok:
                day_enriched += 1
                total_enriched += 1
                if matched_id:
                    missing_row_ids.discard(matched_id)
                enriched_pk_ids.add(event_id)
                print(f"   ✅ {msg}", flush=True)
            else:
                print(f"   ⚠️  Skipped {event_id}: {msg}", flush=True)

            if args.delay > 0 and not cached_data:
                time.sleep(args.delay)

        print(
            f"   -> {date_str} summary: enriched={day_enriched} (fetched={day_fetched}, cached={day_cached}) | "
            f"running totals: enriched={total_enriched}, fetched={total_network_fetches}, cached={total_cache_hits}",
            flush=True,
        )

    conn.close()
    print(
        f"\n=== Backfill Complete: enriched={total_enriched}, network_fetches={total_network_fetches}, "
        f"cache_hits={total_cache_hits}, skipped_done={total_skipped_already_done}, skipped_unneeded={total_skipped_no_db_need} ===",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
