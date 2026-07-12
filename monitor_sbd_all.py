#!/usr/bin/env python3
"""Import SportsBettingDime MLB betting splits into sports.data."""

import argparse
import json
import os
import sys
import urllib.request
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg2

from dk_splits_db import ensure_sbd_split_columns


SBD_URL = "https://www.sportsbettingdime.com/wp-json/adpt/v1/mlb-odds?format=us"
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
    WHERE left(upper(sport), 3) = 'MLB'
      AND date::date = %(game_date)s::date
      AND away_team = %(away_team)s
      AND home_team = %(home_team)s
      AND NOT (id = ANY(%(excluded_ids)s::int[]))
      AND (
          %(max_time_diff_seconds)s IS NULL
          OR abs(extract(epoch FROM (date - %(game_time)s::timestamp))) <= %(max_time_diff_seconds)s
      )
    ORDER BY abs(extract(epoch FROM (date - %(game_time)s::timestamp))), id
    LIMIT 1
)
UPDATE sports.data AS target
SET tickets_sbd = %(tickets_spread)s,
    cash_sbd = %(cash_spread)s,
    tickets_sbd_t = %(tickets_total)s,
    cash_sbd_t = %(cash_total)s,
    tickets_sbd_ml = %(tickets_moneyline)s,
    cash_sbd_ml = %(cash_moneyline)s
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


def event_values(match):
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
    splits = match.get("bettingSplits") or {}
    if not splits:
        return None

    away_spread = (splits.get("spread") or {}).get("away") or {}
    over_total = (splits.get("total") or {}).get("over") or {}
    away_moneyline = (splits.get("moneyline") or {}).get("away") or {}
    return {
        "away_team": away_code,
        "home_team": home_code,
        "game_date": game_date,
        "game_time": scheduled_eastern.replace(tzinfo=None),
        "tickets_spread": parse_percentage(away_spread.get("betsPercentage")),
        "cash_spread": parse_percentage(away_spread.get("stakePercentage")),
        "tickets_total": parse_percentage(over_total.get("betsPercentage")),
        "cash_total": parse_percentage(over_total.get("stakePercentage")),
        "tickets_moneyline": parse_percentage(away_moneyline.get("betsPercentage")),
        "cash_moneyline": parse_percentage(away_moneyline.get("stakePercentage")),
    }


def fetch_matches(url, timeout):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Betsy betting-splits monitor)"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return payload.get("data") or []


def main():
    parser = argparse.ArgumentParser(description="Import SportsBettingDime MLB splits")
    parser.add_argument("--dry-run", action="store_true", help="fetch and parse without updating PostgreSQL")
    parser.add_argument("--timeout", type=int, default=30, help="HTTP timeout in seconds")
    args = parser.parse_args()

    url = os.environ.get("SBD_SPLITS_URL", SBD_URL)
    try:
        matches = fetch_matches(url, args.timeout)
    except Exception as exc:
        print(f"Error fetching SBD API: {exc}", file=sys.stderr)
        return 1

    print(f"Found {len(matches)} matches in SBD feed.")
    parsed_games = []
    for match in matches:
        try:
            values = event_values(match)
        except Exception as exc:
            print(f"Skipping malformed SBD event: {exc}")
            continue
        if values:
            parsed_games.append(values)
    if args.dry_run:
        for values in parsed_games:
            print(
                f"{values['away_team']} @ {values['home_team']} {values['game_time']}: "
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
                matchup_key = (values["game_date"], values["away_team"], values["home_team"])
                values["excluded_ids"] = list(assigned_row_ids)
                values["max_time_diff_seconds"] = 7200 if matchup_counts[matchup_key] > 1 else None
                cursor.execute(UPDATE_GAME_SQL, values)
                row_ids = [row[0] for row in cursor.fetchall()]
                if row_ids:
                    assigned_row_ids.update(row_ids)
                    updated += len(row_ids)
                    print(f"Updated {values['away_team']} @ {values['home_team']}: {row_ids}")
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
