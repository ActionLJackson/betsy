#!/usr/bin/env python3
"""Refresh one sports.data row from its stored Pikkit event ID."""

import argparse
import json
import os
import sys

import psycopg2
import requests

from pikkit_get_league import fetch_event_foryou, load_dotenv
from pikkit_splits.import_to_pgsql import match_team


DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"


UPDATE_SQL = """
    UPDATE sports.data
    SET pk_id = %(event_id)s,
        tickets_pk = COALESCE(%(tickets_spread)s, tickets_pk),
        cash_pk = COALESCE(%(cash_spread)s, cash_pk),
        tickets_pk_ml = COALESCE(%(tickets_moneyline)s, tickets_pk_ml),
        cash_pk_ml = COALESCE(%(cash_moneyline)s, cash_pk_ml),
        tickets_pk_t = COALESCE(%(tickets_total)s, tickets_pk_t),
        cash_pk_t = COALESCE(%(cash_total)s, cash_pk_t),
        total_wagered_pk = COALESCE(%(total_wagered)s, total_wagered_pk),
        num_bets_pk = COALESCE(%(num_bets)s, num_bets_pk),
        lm_spread_change_pk = COALESCE(%(movement_spread)s, lm_spread_change_pk),
        lm_total_change_pk = COALESCE(%(movement_total)s, lm_total_change_pk),
        lm_ml_change_pk = COALESCE(%(movement_moneyline)s, lm_ml_change_pk),
        close_spread_pk = COALESCE(%(line_spread)s, close_spread_pk),
        close_total_pk = COALESCE(%(line_total)s, close_total_pk),
        close_ml_pk = COALESCE(%(line_moneyline)s, close_ml_pk)
    WHERE id = %(sports_data_id)s
    RETURNING id, away_team, home_team, pk_id, modified_at
"""


def percentage(value):
    if value in (None, ""):
        return None
    number = float(value)
    if abs(number) <= 1:
        number *= 100
    return int(round(number))


def closing_lines(event_data):
    for line in event_data.get("closing_line") or []:
        if line.get("key") != "full":
            continue
        odds = line.get("odds") or {}
        return {
            "line_spread": ((odds.get("spread") or {}).get("home") or {}).get("value"),
            "line_total": ((odds.get("total") or {}).get("over") or {}).get("value"),
            "line_moneyline": ((odds.get("moneyline") or {}).get("home") or {}).get("value"),
        }
    return {"line_spread": None, "line_total": None, "line_moneyline": None}


def extract_event_values(event_data):
    info = event_data.get("info") or {}
    event_info = info.get("event_info") or {}
    community = event_data.get("community") or {}
    breakdowns = community.get("breakdowns") or {}
    home_spread = (breakdowns.get("spread") or {}).get("home") or {}
    home_moneyline = (breakdowns.get("moneyline") or {}).get("home") or {}
    over_total = (breakdowns.get("total") or {}).get("over") or {}
    movement = event_data.get("line_movement") or {}

    values = {
        "event_id": info.get("_id"),
        "home_name": (event_info.get("home") or {}).get("full"),
        "away_name": (event_info.get("away") or {}).get("full"),
        "tickets_spread": percentage(home_spread.get("bet_pct")),
        "cash_spread": percentage(home_spread.get("handle_pct")),
        "tickets_moneyline": percentage(home_moneyline.get("bet_pct")),
        "cash_moneyline": percentage(home_moneyline.get("handle_pct")),
        "tickets_total": percentage(over_total.get("bet_pct")),
        "cash_total": percentage(over_total.get("handle_pct")),
        "total_wagered": community.get("total_wagered"),
        "num_bets": community.get("num_picks"),
        "movement_spread": percentage((movement.get("spread") or {}).get("change")),
        "movement_total": percentage((movement.get("total") or {}).get("change")),
        "movement_moneyline": percentage((movement.get("moneyline") or {}).get("change")),
    }
    values.update(closing_lines(event_data))
    return values


def validate_matchup(row, values):
    candidates = [row["away_team"], row["home_team"]]
    sport = (row["sport"] or "")[:3].upper()
    away_match = match_team(values["away_name"], candidates, sport)
    home_match = match_team(values["home_name"], candidates, sport)
    if away_match != row["away_team"] or home_match != row["home_team"]:
        raise ValueError(
            "Pikkit matchup does not match sports.data row: "
            f"{values['away_name']} ({away_match}) @ {values['home_name']} ({home_match}) "
            f"!= {row['away_team']} @ {row['home_team']}"
        )


def main():
    parser = argparse.ArgumentParser(description="Refresh one game from its exact Pikkit event")
    parser.add_argument("--sports-data-id", required=True, type=int)
    parser.add_argument("--event-id", help="override and store a Pikkit event ID")
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    load_dotenv()
    session_id = os.environ.get("PIKKIT_SESSION_ID")
    if not session_id:
        print("PIKKIT_SESSION_ID is not set in the environment.", file=sys.stderr)
        return 2

    try:
        conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
    except Exception as exc:
        print(f"Database connection failed: {exc}", file=sys.stderr)
        return 1

    try:
        conn.autocommit = True
        with conn.cursor() as cursor:
            cursor.execute("ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS pk_id text")
            cursor.execute(
                "SELECT id, pk_id, sport, away_team, home_team FROM sports.data WHERE id = %s",
                (args.sports_data_id,),
            )
            result = cursor.fetchone()
            if not result:
                print(f"sports.data row {args.sports_data_id} was not found.", file=sys.stderr)
                return 1
            row = dict(zip(("id", "pk_id", "sport", "away_team", "home_team"), result))

            event_id = args.event_id or row["pk_id"]
            if not event_id:
                print(
                    "No Pikkit event ID is stored for this row; run the full Pikkit import "
                    "or provide --event-id.",
                    file=sys.stderr,
                )
                return 1

            try:
                event_data = fetch_event_foryou(event_id, session_id, timeout=args.timeout)
            except requests.RequestException as exc:
                print(f"Pikkit request failed: {exc}", file=sys.stderr)
                return 1
            if not event_data:
                print(f"Pikkit returned no data for event {event_id}.", file=sys.stderr)
                return 1

            values = extract_event_values(event_data)
            if values["event_id"] and values["event_id"] != event_id:
                print("Pikkit returned a different event ID than requested.", file=sys.stderr)
                return 1
            if not any(
                values[key] is not None
                for key in ("tickets_spread", "tickets_moneyline", "tickets_total")
            ):
                print("Pikkit event contains no supported split percentages.", file=sys.stderr)
                return 1

            validate_matchup(row, values)
            values.update({"event_id": event_id, "sports_data_id": row["id"]})

            if args.dry_run:
                print(json.dumps(values, indent=2, default=str, sort_keys=True))
                return 0

            cursor.execute(UPDATE_SQL, values)
            updated = cursor.fetchone()
            if not updated:
                print("Pikkit update did not modify a row.", file=sys.stderr)
                return 1
            print(
                f"Updated Pikkit event {updated[3]} for {updated[1]} @ {updated[2]} "
                f"(sports.data id {updated[0]}) at {updated[4]}."
            )
            return 0
    except (ValueError, TypeError) as exc:
        print(f"Pikkit refresh failed: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
