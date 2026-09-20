#!/usr/bin/env python3
"""Refresh sports.data rows from stored Pikkit event IDs."""

from datetime import datetime
import argparse
import gzip
import json
import os
import sys
import time

import psycopg2
import requests
from thefuzz import fuzz

from pikkit_get_league import fetch_event_foryou, load_dotenv
from pikkit_lock import pikkit_lock, PikkitLockBusy, PikkitLockTimeout
from pikkit_splits.import_to_pgsql import match_team, load_team_translations_map

_GLOBAL_TRANSLATIONS = None

def get_translations(cursor=None):
    global _GLOBAL_TRANSLATIONS
    if _GLOBAL_TRANSLATIONS is not None:
        return _GLOBAL_TRANSLATIONS
    if cursor and hasattr(cursor, "connection") and cursor.connection:
        try:
            _GLOBAL_TRANSLATIONS = load_team_translations_map(cursor.connection)
        except Exception:
            _GLOBAL_TRANSLATIONS = {}
    return _GLOBAL_TRANSLATIONS or {}


DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"


UPDATE_SQL = """
    UPDATE sports.data
    SET date = CASE 
            WHEN (%(set_time)s IS TRUE OR UPPER(sport) IN ('TEN', 'TENNIS')) AND %(start_date)s IS NOT NULL THEN %(start_date)s 
            ELSE date 
        END,
        pk_id = %(event_id)s,
        is_final = CASE WHEN %(is_final)s THEN true ELSE is_final END,
        status_updated_at = CASE
            WHEN %(status)s IS NOT NULL AND %(status)s <> ''
                 AND (status IS DISTINCT FROM %(status)s OR status_updated_at IS NULL)
            THEN NOW()
            ELSE status_updated_at
        END,
        status = COALESCE(NULLIF(%(status)s, ''), status),
        is_overtime = %(is_overtime)s,
        home_score = COALESCE(%(home_score)s, home_score),
        away_score = COALESCE(%(away_score)s, away_score),
        home_reg_score = COALESCE(%(home_reg_score)s, home_reg_score),
        away_reg_score = COALESCE(%(away_reg_score)s, away_reg_score),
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
    RETURNING id, away_team, home_team, pk_id, modified_at, is_final, is_overtime, home_score, away_score, date
"""


def percentage(value):
    if value in (None, ""):
        return None
    number = float(value)
    if abs(number) <= 1:
        number *= 100
    return int(round(number))


def decimal_to_american(dec):
    if dec is None:
        return None
    try:
        dec = float(dec)
        if dec <= 1.0:
            return None
        if dec >= 2.0:
            return int(round((dec - 1.0) * 100))
        else:
            return int(round(-100.0 / (dec - 1.0)))
    except (ValueError, TypeError):
        return None


def extract_pikkit_spread(spread_dict):
    """
    Safely extracts the standard home spread line from Pikkit's spread odds dict.
    Detects and filters out alternate spread lines (e.g. MISS +24.5 @ 1.04 vs LSU -2.5 @ 1.90).
    """
    if not isinstance(spread_dict, dict):
        return None

    home_obj = spread_dict.get("home") or {}
    away_obj = spread_dict.get("away") or {}

    home_val = home_obj.get("value") if isinstance(home_obj, dict) else spread_dict.get("value")
    away_val = away_obj.get("value") if isinstance(away_obj, dict) else None

    home_odds = home_obj.get("odds") if isinstance(home_obj, dict) else None
    away_odds = away_obj.get("odds") if isinstance(away_obj, dict) else None

    try:
        h_v = float(home_val) if home_val is not None else None
    except (ValueError, TypeError):
        h_v = None
    try:
        a_v = float(away_val) if away_val is not None else None
    except (ValueError, TypeError):
        a_v = None
    try:
        h_o = float(home_odds) if home_odds is not None else None
    except (ValueError, TypeError):
        h_o = None
    try:
        a_o = float(away_odds) if away_odds is not None else None
    except (ValueError, TypeError):
        a_o = None

    TARGET_ODDS = 1.909  # standard -110 juice

    if h_v is not None and a_v is not None:
        # If home and away spreads sum close to 0, lines are balanced
        if abs(h_v + a_v) <= 2.0:
            return h_v

        # Divergence detected: one or both is an alternate line
        h_dist = abs(h_o - TARGET_ODDS) if h_o and h_o > 1.0 else 999.0
        a_dist = abs(a_o - TARGET_ODDS) if a_o and a_o > 1.0 else 999.0

        # If away has standard odds and is clearly closer than home
        if a_dist < 0.40 and a_dist < h_dist:
            return -a_v
        elif h_dist < 0.40 and h_dist < a_dist:
            return h_v
        else:
            return None

    if h_v is not None:
        if h_o is not None and (h_o < 1.40 or h_o > 2.80):
            return None
        return h_v

    if a_v is not None:
        if a_o is not None and (a_o < 1.40 or a_o > 2.80):
            return None
        return -a_v

    return None


def extract_pikkit_total(total_dict):
    """
    Safely extracts the standard total line from Pikkit's total odds dict.
    Detects and filters out alternate total lines (e.g. Over 31.5 @ 1.05 vs Under 48.5 @ 1.91).
    """
    if not isinstance(total_dict, dict):
        return None

    over_obj = total_dict.get("over") or {}
    under_obj = total_dict.get("under") or {}

    over_val = over_obj.get("value") if isinstance(over_obj, dict) else total_dict.get("value")
    under_val = under_obj.get("value") if isinstance(under_obj, dict) else None

    over_odds = over_obj.get("odds") if isinstance(over_obj, dict) else None
    under_odds = under_obj.get("odds") if isinstance(under_obj, dict) else None

    try:
        o_v = float(over_val) if over_val is not None else None
    except (ValueError, TypeError):
        o_v = None
    try:
        u_v = float(under_val) if under_val is not None else None
    except (ValueError, TypeError):
        u_v = None
    try:
        o_o = float(over_odds) if over_odds is not None else None
    except (ValueError, TypeError):
        o_o = None
    try:
        u_o = float(under_odds) if under_odds is not None else None
    except (ValueError, TypeError):
        u_o = None

    TARGET_ODDS = 1.909

    if o_v is not None and u_v is not None:
        if abs(o_v - u_v) <= 2.0:
            return o_v

        # Divergence detected: compare odds distance to standard
        o_dist = abs(o_o - TARGET_ODDS) if o_o and o_o > 1.0 else 999.0
        u_dist = abs(u_o - TARGET_ODDS) if u_o and u_o > 1.0 else 999.0

        if u_dist < 0.40 and u_dist < o_dist:
            return u_v
        elif o_dist < 0.40 and o_dist < u_dist:
            return o_v
        else:
            return None

    if o_v is not None:
        if o_o is not None and (o_o < 1.40 or o_o > 2.80):
            return None
        return o_v

    if u_v is not None:
        if u_o is not None and (u_o < 1.40 or u_o > 2.80):
            return None
        return u_v

    return None


def closing_lines(event_data):
    lines_source = event_data.get("closing_line") or event_data.get("odds") or []
    for line in lines_source:
        if line.get("key") != "full":
            continue
        odds = line.get("odds") or {}
        
        spread_val = extract_pikkit_spread(odds.get("spread"))
        total_val = extract_pikkit_total(odds.get("total"))
        
        ml_home_dict = (odds.get("moneyline") or {}).get("home") or {}
        ml_val = ml_home_dict.get("value")
        if ml_val is None:
            dec_odds = ml_home_dict.get("odds")
            ml_val = decimal_to_american(dec_odds)

        return {
            "line_spread": spread_val,
            "line_total": total_val,
            "line_moneyline": ml_val,
        }
    return {"line_spread": None, "line_total": None, "line_moneyline": None}


def extract_scores_and_status(event_data, sport_code=""):
    info = event_data.get("info") or {}
    raw_status = str(info.get("status") or "").strip().lower()
    if raw_status in ("halftime", "half_time", "half time"):
        status = "halftime"
    elif raw_status in ("closed", "final", "finished", "completed", "ended"):
        status = "finished"
    elif raw_status in ("live", "inprogress", "in_progress", "in progress"):
        status = "inprogress"
    elif raw_status in ("open", "scheduled", "notstarted", "not_started"):
        status = "notstarted"
    else:
        status = raw_status or None
    is_final = status == "finished"

    ctx = info.get("event_context") or {}
    home_ctx = ctx.get("home") or {}
    away_ctx = ctx.get("away") or {}

    raw_home_score = home_ctx.get("score")
    raw_away_score = away_ctx.get("score")

    home_score, away_score = None, None
    try:
        if raw_home_score not in (None, "", "N/A"):
            home_score = int(raw_home_score)
        if raw_away_score not in (None, "", "N/A"):
            away_score = int(raw_away_score)
    except (ValueError, TypeError):
        pass

    home_scoring = home_ctx.get("scoring") or []
    away_scoring = away_ctx.get("scoring") or []

    sport_upper = (sport_code or "").upper()
    if sport_upper in ("MLB",):
        reg_periods = 9
    elif sport_upper in ("NBA", "WNBA", "NFL", "NCAAF", "NCAAB", "CFB", "CBB"):
        reg_periods = 4
    elif sport_upper in ("NHL",):
        reg_periods = 3
    elif sport_upper in ("MLS", "SOCCER", "UCL", "UEL", "WORLDCUP"):
        reg_periods = 2
    else:
        reg_periods = None

    is_ot = False
    home_reg_score = None
    away_reg_score = None

    if sport_upper in ("TEN", "TENNIS"):
        home_reg_score = home_score  # In Pikkit event_context, 'score' is Sets Won
        away_reg_score = away_score
        if home_scoring and away_scoring and isinstance(home_scoring, list) and isinstance(away_scoring, list):
            try:
                h_g = sum(int(p.get("score", p) if isinstance(p, dict) else p) for p in home_scoring if isinstance(p, (int, float)) or (isinstance(p, dict) and isinstance(p.get("score"), (int, float))))
                a_g = sum(int(p.get("score", p) if isinstance(p, dict) else p) for p in away_scoring if isinstance(p, (int, float)) or (isinstance(p, dict) and isinstance(p.get("score"), (int, float))))
                if h_g > 0 or a_g > 0:
                    home_score = h_g
                    away_score = a_g
            except Exception:
                pass
    elif reg_periods and isinstance(home_scoring, list) and isinstance(away_scoring, list) and home_scoring:
        h_reg, a_reg = 0, 0
        max_p = 0
        for idx, p in enumerate(home_scoring, start=1):
            if isinstance(p, dict):
                p_num_raw = p.get("number", idx)
                p_val_raw = p.get("score", 0)
            else:
                p_num_raw = idx
                p_val_raw = p

            try:
                p_num = int(p_num_raw)
            except (ValueError, TypeError):
                p_num = idx

            try:
                p_val = int(p_val_raw)
            except (ValueError, TypeError):
                p_val = 0

            max_p = max(max_p, p_num)
            if p_num <= reg_periods:
                h_reg += p_val

        for idx, p in enumerate(away_scoring, start=1):
            if isinstance(p, dict):
                p_num_raw = p.get("number", idx)
                p_val_raw = p.get("score", 0)
            else:
                p_num_raw = idx
                p_val_raw = p

            try:
                p_num = int(p_num_raw)
            except (ValueError, TypeError):
                p_num = idx

            try:
                p_val = int(p_val_raw)
            except (ValueError, TypeError):
                p_val = 0

            max_p = max(max_p, p_num)
            if p_num <= reg_periods:
                a_reg += p_val

        if max_p > reg_periods or len(home_scoring) > reg_periods:
            is_ot = True

        home_reg_score = h_reg
        away_reg_score = a_reg
    else:
        home_reg_score = home_score
        away_reg_score = away_score

    return {
        "status": status,
        "is_final": is_final,
        "is_overtime": is_ot,
        "home_score": home_score,
        "away_score": away_score,
        "home_reg_score": home_reg_score,
        "away_reg_score": away_reg_score,
    }


def extract_event_values(event_data, sport_code="", set_time=False):
    info = event_data.get("info") or {}
    event_info = info.get("event_info") or {}
    community = event_data.get("community") or {}
    breakdowns = community.get("breakdowns") or {}
    home_spread = (breakdowns.get("spread") or {}).get("home") or {}
    home_moneyline = (breakdowns.get("moneyline") or {}).get("home") or {}
    over_total = (breakdowns.get("total") or {}).get("over") or {}
    movement = event_data.get("line_movement") or {}

    start_time = info.get("start_time")
    start_date = None
    if start_time:
        try:
            from zoneinfo import ZoneInfo
            start_utc = datetime.fromisoformat(start_time.replace('Z', '+00:00'))
            start_eastern = start_utc.astimezone(ZoneInfo('America/New_York'))
            start_date = start_eastern.replace(tzinfo=None)
        except Exception:
            start_date = None

    values = {
        "event_id": info.get("_id"),
        "home_name": (event_info.get("home") or {}).get("full"),
        "away_name": (event_info.get("away") or {}).get("full"),
        "start_date": start_date,
        "tennis_date": start_date,
        "set_time": bool(set_time),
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
    values.update(extract_scores_and_status(event_data, sport_code))
    return values


def validate_matchup(row, values, translations=None):
    candidates = [row["away_team"], row["home_team"]]
    sport = (row["sport"] or "")[:3].upper()
    away_match = match_team(values["away_name"], candidates, sport, translations=translations)
    home_match = match_team(values["home_name"], candidates, sport, translations=translations)
    
    if away_match == row["away_team"] and home_match == row["home_team"]:
        return True

    # Check reversed / inverted matchup
    away_match_inv = match_team(values["away_name"], [row["home_team"]], sport, translations=translations)
    home_match_inv = match_team(values["home_name"], [row["away_team"]], sport, translations=translations)
    if away_match_inv == row["home_team"] and home_match_inv == row["away_team"]:
        return True

    # Direct translation matching
    away_raw = (values.get("away_name") or "").lower().strip()
    home_raw = (values.get("home_name") or "").lower().strip()
    db_away = (row.get("away_team") or "").lower().strip()
    db_home = (row.get("home_team") or "").lower().strip()

    if translations:
        away_trans = translations.get((sport, away_raw), translations.get(('', away_raw), away_raw)).lower().strip()
        home_trans = translations.get((sport, home_raw), translations.get(('', home_raw), home_raw)).lower().strip()
        db_away_trans = translations.get((sport, db_away), translations.get(('', db_away), db_away)).lower().strip()
        db_home_trans = translations.get((sport, db_home), translations.get(('', db_home), db_home)).lower().strip()

        away_ok = (away_trans == db_away or away_raw == db_away_trans or away_trans == db_away_trans or fuzz.token_set_ratio(away_trans, db_away) >= 70)
        home_ok = (home_trans == db_home or home_raw == db_home_trans or home_trans == db_home_trans or fuzz.token_set_ratio(home_trans, db_home) >= 70)
        if away_ok and home_ok:
            return True

    # Fallback fuzzy word overlap check
    away_score = fuzz.token_set_ratio(away_raw, db_away)
    home_score = fuzz.token_set_ratio(home_raw, db_home)

    if away_score >= 60 and home_score >= 60:
        return True

    # If event_id is confirmed to be the stored pk_id on the row, we already verified this game previously
    if values.get("event_id") and values.get("event_id") == row.get("pk_id"):
        if away_match == row["away_team"] or home_match == row["home_team"]:
            return True
        if (away_score >= 75 or home_score >= 75) and (away_score >= 40 and home_score >= 40):
            return True

    raise ValueError(
        "Pikkit matchup does not match sports.data row: "
        f"{values['away_name']} ({away_match}) @ {values['home_name']} ({home_match}) "
        f"!= {row['away_team']} @ {row['home_team']}"
    )


def refresh_single_row(cursor, row, session_id, event_id_override=None, timeout=30, dry_run=False, delay=2.0, set_time=False):
    event_id = event_id_override or row.get("pk_id")
    if not event_id:
        print(f"Row {row['id']}: No Pikkit event ID is stored.", file=sys.stderr)
        return False

    cache_gz = os.path.join("pikkit_splits", f"response_{event_id}.json.gz")
    cache_json = os.path.join("pikkit_splits", f"response_{event_id}.json")
    os.makedirs("pikkit_splits", exist_ok=True)

    event_data = None
    if dry_run and (os.path.exists(cache_gz) or os.path.exists(cache_json)):
        try:
            if os.path.exists(cache_gz):
                with gzip.open(cache_gz, "rt", encoding="utf-8") as f:
                    event_data = json.load(f)
            else:
                with open(cache_json, "r", encoding="utf-8") as f:
                    event_data = json.load(f)
        except Exception:
            event_data = None

    if not event_data:
        try:
            event_data = fetch_event_foryou(event_id, session_id, timeout=timeout, delay=delay)
        except requests.RequestException as exc:
            print(f"Row {row['id']}: Pikkit request failed: {exc}", file=sys.stderr)
            return False

        if event_data and not dry_run:
            try:
                with gzip.open(cache_gz, "wt", encoding="utf-8") as f:
                    json.dump(event_data, f, indent=2)
            except Exception as exc:
                print(f"Warning: Failed to write gzipped cache for {event_id}: {exc}", file=sys.stderr)

    if not event_data:
        print(f"Row {row['id']}: Pikkit returned no data for event {event_id}.", file=sys.stderr)
        return False

    values = extract_event_values(event_data, row.get("sport") or "", set_time=set_time)
    if values["event_id"] and values["event_id"] != event_id:
        print(f"Row {row['id']}: Pikkit returned a different event ID.", file=sys.stderr)
        return False

    try:
        translations = get_translations(cursor)
        validate_matchup(row, values, translations=translations)
    except ValueError as val_err:
        print(f"Row {row['id']}: Matchup validation warning: {val_err}. Skipping...", file=sys.stderr)
        return False

    values.update({"event_id": event_id, "sports_data_id": row["id"]})

    if dry_run:
        print(json.dumps(values, indent=2, default=str, sort_keys=True))
        return True

    cursor.execute(UPDATE_SQL, values)
    updated = cursor.fetchone()
    if not updated:
        print(f"Row {row['id']}: Pikkit update did not modify a row.", file=sys.stderr)
        return False

    is_final = updated[5]
    is_ot = updated[6]
    h_score = updated[7]
    a_score = updated[8]

    # If final and scores present, grade the game
    if is_final and h_score is not None and a_score is not None:
        cursor.execute("SELECT grade_sports_data_game(%s)", (updated[0],))

    ot_str = " (OT)" if is_ot else ""
    final_str = f" [FINAL {h_score}-{a_score}{ot_str}]" if is_final else " [IN PROGRESS/NOT STARTED]"
    print(
        f"Updated Pikkit event {updated[3]} for {updated[1]} @ {updated[2]} "
        f"(id {updated[0]}){final_str}."
    )
    return True


def refresh_single_pikkit_event(sports_data_id=None, pk_id=None, set_time=True, dry_run=False, conn=None, session_id=None, delay=0.0):
    """
    Refreshes live score, status, splits, and optionally sets start time for a single sports.data row.
    Accepts sports_data_id (integer) or pk_id (string).
    """
    load_dotenv()
    session_id = session_id or os.environ.get("PIKKIT_SESSION_ID")
    if not session_id:
        print("PIKKIT_SESSION_ID is not set in the environment.", file=sys.stderr)
        return False

    close_conn = False
    if conn is None:
        try:
            conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
            conn.autocommit = True
            close_conn = True
        except Exception as exc:
            print(f"Database connection failed: {exc}", file=sys.stderr)
            return False

    try:
        with pikkit_lock(blocking=True, timeout=20.0, caller="refresh_single_pikkit_event"):
            with conn.cursor() as cursor:
                if sports_data_id:
                    cursor.execute("SELECT id, pk_id, sport, away_team, home_team, date FROM sports.data WHERE id = %s", (sports_data_id,))
                elif pk_id:
                    cursor.execute("SELECT id, pk_id, sport, away_team, home_team, date FROM sports.data WHERE pk_id = %s LIMIT 1", (pk_id,))
                else:
                    return False

                res = cursor.fetchone()
                if not res:
                    return False
                row = dict(zip(("id", "pk_id", "sport", "away_team", "home_team", "date"), res))
                if pk_id and not row.get("pk_id"):
                    row["pk_id"] = pk_id
                return refresh_single_row(cursor, row, session_id, delay=delay, dry_run=dry_run, set_time=set_time)
    except (PikkitLockBusy, PikkitLockTimeout) as lock_exc:
        print(f"[pikkit_refresh_event] Single event lock unavailable: {lock_exc}", file=sys.stderr)
        return False
    finally:
        if close_conn:
            conn.close()


def main():
    parser = argparse.ArgumentParser(description="Refresh sports.data rows from Pikkit event IDs")
    parser.add_argument("--sports-data-id", type=int, help="ID of single row to refresh")
    parser.add_argument("--pk-id", "--pk_id", help="Pikkit ObjectId (_id) of single row to refresh")
    parser.add_argument("--set-time", "--set_time", action="store_true", help="Always update start time from Pikkit payload")
    parser.add_argument("--all-open", action="store_true", help="Refresh all non-final rows that have a pk_id")
    parser.add_argument("--within-minutes", type=int, default=100, help="Only fetch unstarted games starting within N minutes of start time (default: 100)")
    parser.add_argument("--ignore-window", "--all-time", default=False, dest="ignore_window", action="store_true", help="Ignore start time window and fetch all open games")
    parser.add_argument("--event-id", help="override and store a Pikkit event ID")
    parser.add_argument("--sleep", "--delay", type=float, default=9.0, dest="sleep_delay", help="Pause in seconds between API requests (default: 10.0s)")
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not args.sports_data_id and not args.all_open and not args.pk_id:
        parser.error("Must specify either --sports-data-id, --pk-id, or --all-open.")

    is_batch = bool(args.all_open)
    try:
        with pikkit_lock(blocking=not is_batch, timeout=25.0, caller="pikkit_refresh_event"):
            return _run_refresh_main(args)
    except PikkitLockBusy:
        print("[pikkit_refresh_event] Another Pikkit job is currently running. Skipping background pass to prevent 429/403.")
        return 0
    except PikkitLockTimeout:
        print("[pikkit_refresh_event] Timed out waiting for Pikkit lock. Another process is busy.", file=sys.stderr)
        return 1


def _run_refresh_main(args):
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
            if args.sports_data_id or args.pk_id:
                if args.sports_data_id:
                    cursor.execute(
                        "SELECT id, pk_id, sport, away_team, home_team, date FROM sports.data WHERE id = %s",
                        (args.sports_data_id,),
                    )
                else:
                    cursor.execute(
                        "SELECT id, pk_id, sport, away_team, home_team, date FROM sports.data WHERE pk_id = %s LIMIT 1",
                        (args.pk_id,),
                    )
                result = cursor.fetchone()
                if not result:
                    print(f"sports.data row was not found for sports_data_id={args.sports_data_id} pk_id={args.pk_id}.", file=sys.stderr)
                    return 1
                row = dict(zip(("id", "pk_id", "sport", "away_team", "home_team", "date"), result))
                if args.pk_id and not row.get("pk_id"):
                    row["pk_id"] = args.pk_id
                success = refresh_single_row(
                    cursor, row, session_id, event_id_override=args.event_id, timeout=args.timeout, dry_run=args.dry_run, delay=args.sleep_delay, set_time=args.set_time
                )
            else:
                # Refresh open / in-progress unfinalized games with stored pk_id (ordered soonest starting first)
                order_clause = """
                    ORDER BY
                        CASE
                            WHEN date >= NOW() - INTERVAL '15 minutes' THEN 0
                            WHEN date >= NOW() - INTERVAL '30 minutes' THEN 1
                            ELSE 2
                        END ASC,
                        date ASC,
                        id ASC
                """
                if args.ignore_window or (args.within_minutes is not None and args.within_minutes < 0):
                    cursor.execute(
                        f"SELECT id, pk_id, sport, away_team, home_team, date FROM sports.data WHERE pk_id IS NOT NULL AND pk_id <> '' AND (is_final IS NOT TRUE) {order_clause}"
                    )
                    window_msg = "all open / in-progress games"
                else:
                    cursor.execute(
                        f"""SELECT id, pk_id, sport, away_team, home_team, date 
                            FROM sports.data 
                            WHERE pk_id IS NOT NULL AND pk_id <> '' 
                              AND (is_final IS NOT TRUE) 
                              AND (
                                  (date::date = CURRENT_DATE AND (tickets_pk IS NULL OR cash_pk IS NULL))
                                  OR (date::time = '00:00:00' AND date::date = CURRENT_DATE) 
                                  OR (date <= (NOW() + (%s || ' minutes')::interval) AND date >= (NOW() - INTERVAL '100 minutes'))
                              ) 
                            {order_clause}""",
                        (args.within_minutes,),
                    )
                    window_msg = f"starting within {args.within_minutes}m, open today lacking splits, or in-progress / unfinalized"

                rows = [dict(zip(("id", "pk_id", "sport", "away_team", "home_team", "date"), r)) for r in cursor.fetchall()]
                print(f"Found {len(rows)} open games with stored pk_id ({window_msg}) to refresh.")
                count = 0
                for r in rows:
                    try:
                        if refresh_single_row(cursor, r, session_id, timeout=args.timeout, dry_run=args.dry_run, delay=args.sleep_delay):
                            count += 1
                    except Exception as exc:
                        print(f"Row {r.get('id')}: Refresh error: {exc}", file=sys.stderr)

                # End of script: re-update games starting within 20 minutes for freshest pre-game lines
                cursor.execute(
                    """
                    SELECT id, pk_id, sport, away_team, home_team, date
                    FROM sports.data
                    WHERE pk_id IS NOT NULL AND pk_id <> ''
                      AND (is_final IS NOT TRUE)
                      AND date >= (NOW() - INTERVAL '15 minutes')
                      AND date <= (NOW() + INTERVAL '5 minutes')
                    ORDER BY date ASC, id ASC
                    """
                )
                imminent_rows = [dict(zip(("id", "pk_id", "sport", "away_team", "home_team", "date"), r)) for r in cursor.fetchall()]
                if imminent_rows:
                    print(f"\n[End-of-Script Re-check] Refreshing {len(imminent_rows)} game(s) starting within 30 minutes...")
                    for r in imminent_rows:
                        try:
                            if refresh_single_row(cursor, r, session_id, timeout=args.timeout, dry_run=args.dry_run, delay=args.sleep_delay):
                                count += 1
                        except Exception as exc:
                            print(f"Row {r.get('id')}: Re-check refresh error: {exc}", file=sys.stderr)

                print(f"Finished refreshing {count}/{len(rows)} games (including end-of-script re-checks).")
                return 0

    except Exception as exc:
        print(f"Pikkit refresh failed: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
