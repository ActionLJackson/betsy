#!/usr/bin/env python3
"""Import SportsBettingDime betting splits into sports.data across all supported sports."""

import argparse
import gzip
import json
import os
import sys
import urllib.request
from collections import Counter
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg2

from dk_splits_db import ensure_sbd_split_columns


DEFAULT_SPORTS = ["mlb", "nfl", "nhl"]
DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"
EASTERN = ZoneInfo("America/New_York")
TEAM_CODE_MAPPING = {
    "ATH": "OAK",
    "AZ": "ARI",
    "CUB": "CHC",
    "KC": "KAN",
    "SD": "SDG",
    "SF": "SFO",
    "TB": "TAM",
    "WSH": "WAS",
}

UPDATE_GAME_SQL = """
WITH candidate AS (
    SELECT id
    FROM sports.data
    WHERE (
            (%(sbd_id)s IS NOT NULL AND sbd_id = %(sbd_id)s)
         OR (
              (sbd_id IS NULL OR sbd_id = '')
          AND date::date = %(game_date)s::date
          AND away_team = %(away_team)s
          AND home_team = %(home_team)s
          AND NOT (id = ANY(%(excluded_ids)s::int[]))
         )
    )
    AND (is_final IS NOT TRUE)
    AND date >= CURRENT_TIMESTAMP - INTERVAL '1 day'
    AND date <= CURRENT_TIMESTAMP + COALESCE(NULLIF(%(within_minutes)s, -1), 1440) * INTERVAL '1 minute'
    ORDER BY
        CASE WHEN sbd_id = %(sbd_id)s THEN 0 ELSE 1 END,
        abs(extract(epoch FROM (date - %(game_time)s::timestamp))),
        id
    LIMIT 1
)
UPDATE sports.data AS target
SET tickets_sbd = %(tickets_spread)s,
    cash_sbd = %(cash_spread)s,
    tickets_sbd_t = %(tickets_total)s,
    cash_sbd_t = %(cash_total)s,
    tickets_sbd_ml = %(tickets_moneyline)s,
    cash_sbd_ml = %(cash_moneyline)s,
    sbd_id = COALESCE(target.sbd_id, %(sbd_id)s),
    modified_at = CURRENT_TIMESTAMP
FROM candidate
WHERE target.id = candidate.id
RETURNING target.id
"""


def clean_team_code(code):
    normalized = str(code or "").upper().strip()
    return TEAM_CODE_MAPPING.get(normalized, normalized)


def parse_percentage(value):
    if value in (None, ""):
        return None
    try:
        percentage = float(value)
    except (TypeError, ValueError):
        return None
    if 0 < abs(percentage) <= 1:
        percentage *= 100
    return percentage


def event_values(match, within_minutes=300):
    sbd_id = match.get("id")
    competitors = match.get("competitors") or {}
    home = competitors.get("home") or {}
    away = competitors.get("away") or {}
    home_code = clean_team_code(home.get("abbreviation") or home.get("abbr"))
    away_code = clean_team_code(away.get("abbreviation") or away.get("abbr"))

    scheduled = match.get("scheduled")
    if not home_code or not away_code or not scheduled:
        return None

    scheduled_eastern = datetime.fromisoformat(scheduled.replace("Z", "+00:00")).astimezone(EASTERN)
    game_date = scheduled_eastern.date()
    game_time = scheduled_eastern.replace(tzinfo=None)

    # Filter out games that start more than 1 day in the future (or outside within_minutes window)
    now_eastern = datetime.now(EASTERN).replace(tzinfo=None)
    min_time = now_eastern - timedelta(days=1)

    if within_minutes >= 0:
        max_time = now_eastern + timedelta(minutes=within_minutes)
    else:
        max_time = now_eastern + timedelta(days=1)

    if not (min_time <= game_time <= max_time):
        return None

    splits = match.get("bettingSplits") or {}
    if not splits:
        return None

    away_spread = (splits.get("spread") or {}).get("away") or {}
    over_total = (splits.get("total") or {}).get("over") or {}
    away_moneyline = (splits.get("moneyline") or {}).get("away") or {}
    return {
        "sbd_id": str(sbd_id) if sbd_id else None,
        "away_team": away_code,
        "home_team": home_code,
        "game_date": game_date,
        "game_time": game_time,
        "tickets_spread": parse_percentage(away_spread.get("betsPercentage")),
        "cash_spread": parse_percentage(away_spread.get("stakePercentage")),
        "tickets_total": parse_percentage(over_total.get("betsPercentage")),
        "cash_total": parse_percentage(over_total.get("stakePercentage")),
        "tickets_moneyline": parse_percentage(away_moneyline.get("betsPercentage")),
        "cash_moneyline": parse_percentage(away_moneyline.get("stakePercentage")),
        "raw_match": match,
    }


def fetch_matches(url, timeout):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Betsy betting-splits monitor)"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return payload.get("data") or []


def save_response_gz(values):
    raw_match = values.get("raw_match")
    if not raw_match:
        return
    sbd_id = values.get("sbd_id") or ""
    clean_id = sbd_id.replace("sr:match:", "").replace(":", "_")
    date_str = values["game_date"].strftime("%Y-%m-%d")

    filename = f"sbd-{date_str}-{clean_id}.json.gz" if clean_id else f"sbd-{date_str}.json.gz"
    output_dir = os.path.join("selenium")
    os.makedirs(output_dir, exist_ok=True)
    output_path = os.path.join(output_dir, filename)

    try:
        with gzip.open(output_path, "wt", encoding="utf-8") as f:
            json.dump(raw_match, f, indent=2)
    except Exception as exc:
        print(f"Warning: Could not save SBD response to {output_path}: {exc}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description="Import SportsBettingDime splits across sports.")
    parser.add_argument("--dry-run", action="store_true", help="fetch and parse without updating PostgreSQL")
    parser.add_argument(
        "--within-minutes",
        type=int,
        default=300,
        help="Only update games starting within N minutes (default: 300). Use -1 for games starting within 1 day.",
    )
    parser.add_argument(
        "--sports",
        type=str,
        default=",".join(DEFAULT_SPORTS),
        help="Comma-separated list of SBD sports (default: mlb,nfl,nhl)",
    )
    parser.add_argument("--timeout", type=int, default=30, help="HTTP timeout in seconds")
    args = parser.parse_args()

    sports_list = [s.strip().lower() for s in args.sports.split(",") if s.strip()]
    parsed_games = []

    for sport in sports_list:
        url = f"https://www.sportsbettingdime.com/wp-json/adpt/v1/{sport}-odds?format=us"
        try:
            matches = fetch_matches(url, args.timeout)
            print(f"Found {len(matches)} total matches in SBD {sport} feed.")
            sport_parsed = 0
            for match in matches:
                try:
                    vals = event_values(match, within_minutes=args.within_minutes)
                    if vals:
                        vals["within_minutes"] = args.within_minutes
                        parsed_games.append(vals)
                        sport_parsed += 1
                except Exception as exc:
                    print(f"Skipping malformed SBD {sport} event: {exc}", file=sys.stderr)
            print(f"  -> {sport_parsed} games starting within target window.")
        except Exception as exc:
            print(f"Error fetching SBD {sport} API: {exc}", file=sys.stderr)

    if args.dry_run:
        print(f"\nDry-run: {len(parsed_games)} games matched within target window:")
        for values in parsed_games:
            print(
                f"[{values.get('sbd_id')}] {values['away_team']} @ {values['home_team']} {values['game_time']}: "
                f"spread {values['tickets_spread']}/{values['cash_spread']}, "
                f"total {values['tickets_total']}/{values['cash_total']}, "
                f"ML {values['tickets_moneyline']}/{values['cash_moneyline']}"
            )
        return 0

    try:
        conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
    except Exception as exc:
        print(f"Unable to connect to sports database: {exc}", file=sys.stderr)
        return 1

    updated = 0
    unmatched = 0
    matchup_counts = Counter(
        (values["game_date"], values["away_team"], values["home_team"])
        for values in parsed_games
    )
    assigned_row_ids = set()

    try:
        conn.autocommit = True
        with conn.cursor() as cursor:
            ensure_sbd_split_columns(cursor)
            for values in parsed_games:
                save_response_gz(values)
                matchup_key = (values["game_date"], values["away_team"], values["home_team"])
                values["excluded_ids"] = list(assigned_row_ids)
                values["max_time_diff_seconds"] = 7200 if matchup_counts[matchup_key] > 1 else None
                cursor.execute(UPDATE_GAME_SQL, values)
                row_ids = [row[0] for row in cursor.fetchall()]
                if row_ids:
                    assigned_row_ids.update(row_ids)
                    updated += len(row_ids)
                    print(f"Updated {values['away_team']} @ {values['home_team']} (sbd_id: {values['sbd_id']}): {row_ids}")
                else:
                    unmatched += 1
                    print(
                        f"No sports.data match for {values['away_team']} @ "
                        f"{values['home_team']} on {values['game_date']}"
                    )
    finally:
        conn.close()

    print(f"SBD import complete: {updated} row(s) updated, {unmatched} game(s) unmatched.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
