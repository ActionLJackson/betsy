#!/usr/bin/env python3
"""Refresh sports.data rows from stored Pikkit event IDs."""

from datetime import datetime, timezone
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
from pikkit_cache import find_cached_response, save_cached_response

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


from kickoff_cutoff import freeze_split_col_sql, is_kicked_off_py

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

_PK_REFRESH_PREGAME = "%(is_pregame_splits)s IS TRUE"

UPDATE_SQL = f"""
    UPDATE sports.data
    SET date = CASE 
            WHEN (%(set_time)s IS TRUE OR UPPER(sport) IN ('TEN', 'TENNIS')) AND %(start_date)s IS NOT NULL THEN %(start_date)s 
            ELSE date 
        END,
        start_time_confirmed = CASE 
            WHEN (%(set_time)s IS TRUE OR UPPER(sport) IN ('TEN', 'TENNIS')) AND %(start_date)s IS NOT NULL AND %(start_date)s::time != '00:00:00' THEN TRUE
            ELSE start_time_confirmed 
        END,
        pk_id = %(event_id)s,
        is_final = CASE 
            WHEN %(set_time)s IS TRUE AND %(status)s IN ('not_started', 'pre_match', 'scheduled') THEN false
            WHEN %(is_final)s THEN true 
            ELSE is_final 
        END,
        status_updated_at = CASE
            WHEN %(status)s IS NOT NULL AND %(status)s <> ''
                 AND (status IS DISTINCT FROM %(status)s OR status_updated_at IS NULL)
            THEN NOW()
            ELSE status_updated_at
        END,
        status = CASE
            WHEN is_final IS TRUE THEN status
            WHEN status IN ('inprogress', 'halftime') AND %(status)s IN ('notstarted', 'not_started', 'pre_match', 'scheduled') THEN status
            ELSE COALESCE(NULLIF(%(status)s, ''), status)
        END,
        is_overtime = CASE 
            WHEN %(set_time)s IS TRUE AND %(status)s IN ('notstarted', 'not_started', 'pre_match', 'scheduled') THEN false
            WHEN is_overtime IS TRUE THEN true
            ELSE COALESCE(%(is_overtime)s, is_overtime)
        END,
        home_score = CASE 
            WHEN %(status)s IN ('notstarted', 'not_started', 'pre_match', 'scheduled') AND status NOT IN ('inprogress', 'halftime', 'finished') THEN NULL
            WHEN %(status)s IN ('notstarted', 'not_started', 'pre_match', 'scheduled') THEN home_score
            WHEN is_final IS TRUE AND home_score IS NOT NULL THEN home_score
            WHEN %(is_final)s IS NOT TRUE AND home_score IS NOT NULL AND %(home_score)s IS NOT NULL THEN GREATEST(home_score, %(home_score)s)
            ELSE COALESCE(%(home_score)s, home_score)
        END,
        away_score = CASE 
            WHEN %(status)s IN ('notstarted', 'not_started', 'pre_match', 'scheduled') AND status NOT IN ('inprogress', 'halftime', 'finished') THEN NULL
            WHEN %(status)s IN ('notstarted', 'not_started', 'pre_match', 'scheduled') THEN away_score
            WHEN is_final IS TRUE AND away_score IS NOT NULL THEN away_score
            WHEN %(is_final)s IS NOT TRUE AND away_score IS NOT NULL AND %(away_score)s IS NOT NULL THEN GREATEST(away_score, %(away_score)s)
            ELSE COALESCE(%(away_score)s, away_score)
        END,
        home_reg_score = CASE 
            WHEN %(status)s IN ('notstarted', 'not_started', 'pre_match', 'scheduled') AND status NOT IN ('inprogress', 'halftime', 'finished') THEN NULL
            WHEN %(status)s IN ('notstarted', 'not_started', 'pre_match', 'scheduled') THEN home_reg_score
            WHEN is_final IS TRUE AND home_reg_score IS NOT NULL THEN home_reg_score
            ELSE COALESCE(%(home_reg_score)s, home_reg_score)
        END,
        away_reg_score = CASE 
            WHEN %(status)s IN ('notstarted', 'not_started', 'pre_match', 'scheduled') AND status NOT IN ('inprogress', 'halftime', 'finished') THEN NULL
            WHEN %(status)s IN ('notstarted', 'not_started', 'pre_match', 'scheduled') THEN away_reg_score
            WHEN is_final IS TRUE AND away_reg_score IS NOT NULL THEN away_reg_score
            ELSE COALESCE(%(away_reg_score)s, away_reg_score)
        END,
        -- STRICT T-0 FREEZE: Pre-game Pikkit handle/tickets/LM freeze once kickoff passes
        tickets_pk = {freeze_split_col_sql("tickets_pk", "%(tickets_spread)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        cash_pk = {freeze_split_col_sql("cash_pk", "%(cash_spread)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        tickets_pk_ml = {freeze_split_col_sql("tickets_pk_ml", "%(tickets_moneyline)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        cash_pk_ml = {freeze_split_col_sql("cash_pk_ml", "%(cash_moneyline)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        tickets_pk_t = {freeze_split_col_sql("tickets_pk_t", "%(tickets_total)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        cash_pk_t = {freeze_split_col_sql("cash_pk_t", "%(cash_total)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        total_wagered_pk = {freeze_split_col_sql("total_wagered_pk", "%(total_wagered)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        num_bets_pk = {freeze_split_col_sql("num_bets_pk", "%(num_bets)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        lm_spread_change_pk = {freeze_split_col_sql("lm_spread_change_pk", "%(movement_spread)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        lm_total_change_pk = {freeze_split_col_sql("lm_total_change_pk", "%(movement_total)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        lm_ml_change_pk = {freeze_split_col_sql("lm_ml_change_pk", "%(movement_moneyline)s", alias="", new_date_expr="%(start_date)s", pregame_cond=_PK_REFRESH_PREGAME, archive_backfill_cond=_PK_REFRESH_PREGAME)},
        close_spread_pk = COALESCE(%(line_spread)s, close_spread_pk),
        close_total_pk = COALESCE(%(line_total)s, close_total_pk),
        close_ml_pk = COALESCE(NULLIF(%(line_moneyline)s, 0), close_ml_pk)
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


def lm_percentage(value):
    """Deprecated: raw fraction -> percent. Use pikkit_lm.oriented_line_movement_pct for DB values."""
    if value in (None, ""):
        return None
    try:
        return round(float(value) * 100.0, 1)
    except (TypeError, ValueError):
        return None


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


from pikkit_lines_helper import extract_pikkit_spread, extract_pikkit_total


def closing_lines(event_data):
    info = event_data.get("info") or {}
    raw_status = str(info.get("status") or "").strip().lower()
    is_pregame_status = raw_status in ("open", "scheduled", "notstarted", "not_started", "pre_match", "")
    pregame_snap = event_data.get("_pregame_snapshot") if isinstance(event_data.get("_pregame_snapshot"), dict) else None

    if is_pregame_status:
        lines_source = event_data.get("closing_line") or event_data.get("odds") or []
    elif pregame_snap:
        lines_source = event_data.get("closing_line") or pregame_snap.get("odds") or []
    else:
        # Never fall back to live in-play odds once match has started!
        lines_source = event_data.get("closing_line") or []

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
        if ml_val in (0, 0.0, "0"):
            ml_val = None

        return {
            "line_spread": spread_val,
            "line_total": total_val,
            "line_moneyline": ml_val,
        }
    return {"line_spread": None, "line_total": None, "line_moneyline": None}


_MIN_FINAL_ELAPSED_MINUTES = {
    "NFL": 155,
    "CFB": 155,
    "NCAAF": 155,
    "NBA": 115,
    "WNBA": 105,
    "NHL": 125,
    "MLB": 125,
    "CBB": 95,
    "NCAAB": 95,
    "WCBB": 95,
    "SOC": 100,
    "SOCCER": 100,
    "MLS": 100,
    "TEN": 45,
    "TENNIS": 45,
}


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

    # Guard against Pikkit's `status == "closed"` (betting markets locked mid-game!) prematurely
    # finalizing a game before realistic minimum elapsed duration since kickoff.
    if status == "finished":
        start_raw = info.get("start_time")
        if start_raw:
            try:
                st_utc = datetime.fromisoformat(str(start_raw).replace("Z", "+00:00"))
                now_utc = datetime.now(st_utc.tzinfo or timezone.utc)
                elapsed_min = (now_utc - st_utc).total_seconds() / 60.0
                min_req = _MIN_FINAL_ELAPSED_MINUTES.get((sport_code or "").upper(), 95)
                if elapsed_min < min_req:
                    status = "inprogress" if elapsed_min >= -5 else "notstarted"
            except Exception:
                pass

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
    elif sport_upper in ("NBA", "WNBA", "NFL", "NCAAF", "NCAAB", "NCAAM", "NCAAW", "CFB", "CBB"):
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
    raw_status = str(info.get("status") or "").strip().lower()
    is_pregame_status = raw_status in ("open", "scheduled", "notstarted", "not_started", "pre_match", "")
    pregame_snap = event_data.get("_pregame_snapshot") if isinstance(event_data.get("_pregame_snapshot"), dict) else None
    snap_comm = pregame_snap.get("community") if (pregame_snap and isinstance(pregame_snap.get("community"), dict)) else None
    live_comm = event_data.get("community") if isinstance(event_data.get("community"), dict) else {}
    snap_vol = float((snap_comm or {}).get("total_wagered") or 0)
    live_vol = float(live_comm.get("total_wagered") or 0)
    has_pregame_snapshot = bool(snap_comm and snap_vol > 0 and (live_vol <= 0 or snap_vol >= 0.85 * live_vol))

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

    kicked_off_now = is_kicked_off_py(start_date, status=raw_status, grace_minutes=20)
    has_live_comm = bool(live_comm and live_comm.get("breakdowns"))
    is_pregame_splits = bool(((is_pregame_status or has_live_comm) and not kicked_off_now) or has_pregame_snapshot or has_live_comm)

    if (is_pregame_status or has_live_comm) and not kicked_off_now:
        community = live_comm
        lm_source = event_data
    elif has_pregame_snapshot:
        community = snap_comm or {}
        lm_source = {
            "info": info,
            "closing_line": event_data.get("closing_line") or pregame_snap.get("odds"),
            "odds": pregame_snap.get("odds") or event_data.get("odds"),
            "line_movement": pregame_snap.get("line_movement") or event_data.get("line_movement"),
        }
    elif has_live_comm:
        community = live_comm
        lm_source = event_data
    else:
        community = {}
        lm_source = None

    best_vol = max(live_vol, snap_vol) if (live_vol > 0 or snap_vol > 0) else community.get("total_wagered")
    live_bets = int(live_comm.get("num_picks") or 0)
    snap_bets = int((snap_comm or {}).get("num_picks") or 0)
    best_bets = max(live_bets, snap_bets) if (live_bets > 0 or snap_bets > 0) else community.get("num_picks")

    breakdowns = community.get("breakdowns") or {}
    home_spread = (breakdowns.get("spread") or {}).get("home") or {}
    home_moneyline = (breakdowns.get("moneyline") or {}).get("home") or {}
    over_total = (breakdowns.get("total") or {}).get("over") or {}
    from pikkit_lm import oriented_line_movement_pct
    lm_sp, lm_tot, lm_ml = oriented_line_movement_pct(lm_source) if lm_source else (None, None, None)

    values = {
        "event_id": info.get("_id"),
        "home_name": (event_info.get("home") or {}).get("full"),
        "away_name": (event_info.get("away") or {}).get("full"),
        "start_date": start_date,
        "tennis_date": start_date,
        "set_time": bool(set_time),
        "is_pregame_splits": is_pregame_splits,
        "tickets_spread": percentage(home_spread.get("bet_pct")),
        "cash_spread": percentage(home_spread.get("handle_pct")),
        "tickets_moneyline": percentage(home_moneyline.get("bet_pct")),
        "cash_moneyline": percentage(home_moneyline.get("handle_pct")),
        "tickets_total": percentage(over_total.get("bet_pct")),
        "cash_total": percentage(over_total.get("handle_pct")),
        "total_wagered": best_vol,
        "num_bets": best_bets,
        "movement_spread": lm_sp,
        "movement_total": lm_tot,
        "movement_moneyline": lm_ml,
    }
    values.update(closing_lines(event_data))
    values.update(extract_scores_and_status(event_data, sport_code))
    return values


def _invert_refresh_values(values):
    """Invert home/away directional fields on extract_event_values dict when DK home/away is reversed."""
    if not isinstance(values, dict) or values.get("_inverted_match"):
        return
    values["_inverted_match"] = True
    for k in ("tickets_spread", "cash_spread", "tickets_moneyline", "cash_moneyline"):
        if values.get(k) is not None:
            values[k] = 100 - int(values[k])
    for k in ("line_spread", "movement_spread", "movement_moneyline"):
        if values.get(k) is not None:
            values[k] = -float(values[k])
    values["line_moneyline"] = None
    values["home_score"], values["away_score"] = values.get("away_score"), values.get("home_score")
    values["home_reg_score"], values["away_reg_score"] = values.get("away_reg_score"), values.get("home_reg_score")


def validate_matchup(row, values, translations=None):
    from pikkit_probe_event_range import normalize_pikkit_sport, team_match_score, resolve_team_alias
    sport = normalize_pikkit_sport(row.get("sport") or "")[:3].upper()
    try:
        from matchup_dedup_ai import check_matchup_orientation
        ori = check_matchup_orientation(
            sport,
            row.get("away_team") or "",
            row.get("home_team") or "",
            values.get("away_name") or "",
            values.get("home_name") or "",
        )
        if ori is False:
            return True
        if ori is True:
            _invert_refresh_values(values)
            return True
    except Exception:
        pass
    if sport == "MLB":
        try:
            from mlb_team_map import normalize_mlb_team
            a_norm = normalize_mlb_team(values.get("away_name"))
            h_norm = normalize_mlb_team(values.get("home_name"))
            db_a = normalize_mlb_team(row.get("away_team"))
            db_h = normalize_mlb_team(row.get("home_team"))
            if a_norm == db_a and h_norm == db_h:
                return True
        except Exception:
            pass

    candidates = [row["away_team"], row["home_team"]]
    away_match = match_team(values["away_name"], candidates, sport, translations=translations)
    home_match = match_team(values["home_name"], candidates, sport, translations=translations)
    
    if away_match == row["away_team"] and home_match == row["home_team"]:
        return True
    if away_match == row["home_team"] and home_match == row["away_team"]:
        _invert_refresh_values(values)
        return True

    # Token-level school/team matcher (handles UConn/Connecticut, SMU/Southern Methodist, Saint Mary's/ST Marys, etc.)
    db_a_res = resolve_team_alias(row.get("away_team"), sport, translations)
    db_h_res = resolve_team_alias(row.get("home_team"), sport, translations)
    pk_a_res = resolve_team_alias(values.get("away_name"), sport, translations)
    pk_h_res = resolve_team_alias(values.get("home_name"), sport, translations)
    if team_match_score(db_a_res, pk_a_res) > 0 and team_match_score(db_h_res, pk_h_res) > 0:
        return True
    if team_match_score(db_a_res, pk_h_res) > 0 and team_match_score(db_h_res, pk_a_res) > 0:
        _invert_refresh_values(values)
        return True

    # Check reversed / inverted matchup
    away_match_inv = match_team(values["away_name"], [row["home_team"]], sport, translations=translations)
    home_match_inv = match_team(values["home_name"], [row["away_team"]], sport, translations=translations)
    if away_match_inv == row["home_team"] and home_match_inv == row["away_team"]:
        _invert_refresh_values(values)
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


def refresh_single_row(cursor, row, session_id, event_id_override=None, timeout=30, dry_run=False, delay=2.0, set_time=False, use_cache=False):
    event_id = event_id_override or row.get("pk_id")
    if not event_id:
        print(f"Row {row['id']}: No Pikkit event ID is stored.", file=sys.stderr)
        return False

    repo_dir = os.path.dirname(os.path.realpath(__file__))
    event_data = None
    if use_cache or dry_run:
        event_data, _ = find_cached_response(event_id)

    if not event_data:
        if use_cache:
            print(f"Row {row['id']}: No cached file for pk_id {event_id}. Skipping online fetch.", file=sys.stderr)
            return False
        try:
            event_data = fetch_event_foryou(event_id, session_id, timeout=timeout, delay=delay)
        except requests.RequestException as exc:
            print(f"Row {row['id']}: Pikkit request failed: {exc}", file=sys.stderr)
            return False

        if event_data and not dry_run:
            try:
                save_cached_response(event_id, event_data, target_dir="pikkit_splits", mirror_clean=True)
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

    if values.get("_inverted_match"):
        try:
            from matchup_dedup_ai import mark_row_neutral_site
            mark_row_neutral_site(cursor, row["id"], row.get("sport") or "")
        except Exception:
            pass

    is_final = updated[5]
    is_ot = updated[6]
    h_score = updated[7]
    a_score = updated[8]

    # Record pre-game player prop ticket breakdowns into sports.pikkit_prop_markets
    try:
        from pikkit_props_store import upsert_pikkit_event_props
        upsert_pikkit_event_props(
            cursor,
            event_data,
            sports_data_id=updated[0],
            sport=row.get("sport"),
            game_date=updated[9] or values.get("start_date"),
            away_team=updated[1],
            home_team=updated[2],
        )
    except Exception as prop_exc:
        print(f"Row {row['id']}: Non-fatal prop market store warning: {prop_exc}", file=sys.stderr)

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
    parser.add_argument("--cached", "--use-cache", dest="cached", action="store_true", help="Use local cached response files (in pikkit_splits/ or pikkit_db/clean/) without calling Pikkit API")
    parser.add_argument("--sport", "-s", type=str, default=None, help="Filter games by sport (e.g. MLB, CFB, TEN)")
    parser.add_argument("--today", action="store_true", help="Filter games to today only")
    parser.add_argument("--force", action="store_true", help="Include games even if already marked final (useful when fixing false-final games)")
    parser.add_argument("--sleep", "--delay", type=float, default=10.0, dest="sleep_delay", help="Pause in seconds between API requests (default: 10.0s, enforced minimum 10.0s)")
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    args.sleep_delay = max(10.0, float(args.sleep_delay))

    if not args.sports_data_id and not args.all_open and not args.pk_id:
        parser.error("Must specify either --sports-data-id, --pk-id, or --all-open.")

    if args.cached:
        return _run_refresh_main(args)

    try:
        with pikkit_lock(blocking=True, timeout=90.0, caller="pikkit_refresh_event"):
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
    if not session_id and not args.cached:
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
                    cursor, row, session_id, event_id_override=args.event_id, timeout=args.timeout, dry_run=args.dry_run, delay=args.sleep_delay, set_time=args.set_time, use_cache=args.cached
                )
            else:
                # Refresh open / in-progress unfinalized games with stored pk_id (ordered soonest starting first)
                order_clause = """
                    ORDER BY
                        CASE
                            WHEN date >= (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '20 minutes'
                                 OR LOWER(COALESCE(status, '')) IN ('notstarted', 'upcoming') THEN 0
                            WHEN date >= (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '45 minutes' THEN 1
                            ELSE 2
                        END ASC,
                        date ASC,
                        id ASC
                """
                filters = ["pk_id IS NOT NULL", "pk_id <> ''"]
                params = []

                if not (args.force or args.set_time):
                    filters.append("(is_final IS NOT TRUE)")

                if args.sport:
                    filters.append("UPPER(sport) = %s")
                    params.append(args.sport.upper())

                if args.today:
                    filters.append("date::date = (NOW() AT TIME ZONE 'America/New_York')::date")

                if args.ignore_window or (args.within_minutes is not None and args.within_minutes < 0):
                    window_msg = "all matching games"
                else:
                    time_conds = [
                        "(date::date = (NOW() AT TIME ZONE 'America/New_York')::date AND (tickets_pk IS NULL OR cash_pk IS NULL))",
                        "(date::time = '00:00:00' AND date::date >= (NOW() AT TIME ZONE 'America/New_York')::date - 1)",
                        "(date <= ((NOW() AT TIME ZONE 'America/New_York') + (%s || ' minutes')::interval) AND date >= ((NOW() AT TIME ZONE 'America/New_York') - INTERVAL '180 minutes'))"
                    ]
                    if args.set_time:
                        time_conds.append("date::date = (NOW() AT TIME ZONE 'America/New_York')::date")
                    filters.append(f"({' OR '.join(time_conds)})")
                    params.append(args.within_minutes)
                    window_msg = f"starting within {args.within_minutes}m, open today lacking splits, or in-progress / unfinalized"

                where_clause = " WHERE " + " AND ".join(filters)
                cursor.execute(
                    f"SELECT id, pk_id, sport, away_team, home_team, date FROM sports.data {where_clause} {order_clause}",
                    tuple(params),
                )

                rows = [dict(zip(("id", "pk_id", "sport", "away_team", "home_team", "date"), r)) for r in cursor.fetchall()]
                print(f"Found {len(rows)} games with stored pk_id ({window_msg}) to refresh.")

                # Fast-path: if most matched games are 60+ minutes away, skip the 60+m middle block
                # and jump straight to the bottom (live/in-progress games + imminent <60m / end-of-script re-check)
                # so updates finish quickly without burning 10s/game on distant slates.
                if (
                    rows
                    and not args.ignore_window
                    and not args.set_time
                    and not args.force
                    and not args.cached
                ):
                    from datetime import time as dt_time, timedelta
                    from zoneinfo import ZoneInfo

                    now_ny = datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)
                    repo_dir = os.path.dirname(os.path.realpath(__file__))
                    splits_dir = os.path.join(repo_dir, "pikkit_splits")

                    def _is_60m_plus_away(row_item):
                        gdt = row_item.get("date")
                        if gdt is None:
                            return False
                        if gdt.time() == dt_time(0, 0):
                            # Unconfirmed midnight placeholder: treat as 60+m away if already cached within 45m
                            pk_val = str(row_item.get("pk_id") or "").strip()
                            gz_p = os.path.join(splits_dir, f"response_{pk_val}.json.gz")
                            if pk_val and os.path.isfile(gz_p) and (time.time() - os.path.getmtime(gz_p)) < 2700:
                                return True
                            return False
                        return (gdt - now_ny).total_seconds() > 3600.0

                    far_rows = [r for r in rows if _is_60m_plus_away(r)]
                    if len(rows) >= 2 and len(far_rows) > (len(rows) / 2.0):
                        urgent_and_bottom_rows = [r for r in rows if not _is_60m_plus_away(r)]
                        if not urgent_and_bottom_rows:
                            # Quiet window (0 live or <60m games): sample at most 2 stale 60-120m games for T-2h baseline, then skip to bottom
                            t2h_candidates = []
                            for r in far_rows:
                                gdt = r.get("date")
                                if gdt and 3600.0 < (gdt - now_ny).total_seconds() <= 7500.0:
                                    pk_val = str(r.get("pk_id") or "").strip()
                                    gz_p = os.path.join(splits_dir, f"response_{pk_val}.json.gz")
                                    if not os.path.isfile(gz_p) or (time.time() - os.path.getmtime(gz_p)) >= 1800:
                                        t2h_candidates.append(r)
                                    if len(t2h_candidates) >= 2:
                                        break
                            skipped_n = len(rows) - len(t2h_candidates)
                            print(
                                f"[Fast-Skip 60m+] {len(far_rows)}/{len(rows)} games are 60+m away; "
                                f"skipping {skipped_n} distant game(s) to bottom (sampling {len(t2h_candidates)} T-2h game(s))."
                            )
                            rows = t2h_candidates
                        else:
                            # Even when live/<60m games exist, include at most 1 uncached/stale (>30m) T-90m game before skipping to bottom
                            one_t90 = []
                            for r in far_rows:
                                gdt = r.get("date")
                                if gdt and 3600.0 < (gdt - now_ny).total_seconds() <= 5400.0:
                                    pk_val = str(r.get("pk_id") or "").strip()
                                    gz_p = os.path.join(splits_dir, f"response_{pk_val}.json.gz")
                                    if not os.path.isfile(gz_p) or (time.time() - os.path.getmtime(gz_p)) >= 1800:
                                        one_t90.append(r)
                                        break
                            kept_rows = one_t90 + urgent_and_bottom_rows
                            skipped_n = len(rows) - len(kept_rows)
                            print(
                                f"[Fast-Skip 60m+] {len(far_rows)}/{len(rows)} games are 60+m away; "
                                f"skipping {skipped_n} distant game(s) to jump straight to {len(urgent_and_bottom_rows)} <60m/live bottom game(s)."
                            )
                            rows = kept_rows

                count = 0
                for r in rows:
                    try:
                        if refresh_single_row(cursor, r, session_id, timeout=args.timeout, dry_run=args.dry_run, delay=args.sleep_delay, set_time=args.set_time, use_cache=args.cached):
                            count += 1
                    except Exception as exc:
                        print(f"Row {r.get('id')}: Refresh error: {exc}", file=sys.stderr)

                # End of script: re-update games starting within 20 minutes for freshest pre-game lines (only when online)
                if not args.cached and not args.set_time:
                    cursor.execute(
                        """
                        SELECT id, pk_id, sport, away_team, home_team, date
                        FROM sports.data
                        WHERE pk_id IS NOT NULL AND pk_id <> ''
                          AND (is_final IS NOT TRUE)
                          AND date >= ((NOW() AT TIME ZONE 'America/New_York') - INTERVAL '25 minutes')
                          AND date <= ((NOW() AT TIME ZONE 'America/New_York') + INTERVAL '10 minutes')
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

                if not args.dry_run and count > 0:
                    try:
                        cursor.execute(
                            """
                            INSERT INTO sports.source_feed_status (source_key, last_updated_at)
                            VALUES ('pk', NOW())
                            ON CONFLICT (source_key) DO UPDATE SET last_updated_at = NOW();
                            """
                        )
                    except Exception:
                        pass
                    try:
                        from pikkit_props_store import sync_pikkit_props_to_temp_picks
                        sync_pikkit_props_to_temp_picks(conn, days=7)
                    except Exception as sync_exc:
                        print(f"[Prop Sync Warning]: {sync_exc}", file=sys.stderr)

                print(f"Finished refreshing {count}/{len(rows)} games.")
                return 0

    except Exception as exc:
        print(f"Pikkit refresh failed: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
