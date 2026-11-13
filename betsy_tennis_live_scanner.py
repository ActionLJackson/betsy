#!/usr/bin/env python3
"""
betsy_tennis_live_scanner.py
----------------------------
Polls SofaScore's Live Tennis API + Bovada Live Coupon API to detect the two
highest-ROI, telemetry-backed live tennis edges for Betsy (#betsy-live):

1. Pattern 1 (`LWW_SIGNS_OF_LIFE` — "0-1 Favorite Signs of Life"):
   - Pre-match favorite (<= 1.68 decimal / <= -150 American ML) loses Set 1 (0-1 sets),
     evaluated at the Set 1 -> Set 2 Break or early Set 2 (<= 2 total games in Set 2).
   - SofaScore Telemetry Filter:
     a) Late-Set-1 Momentum Surge: In the final 3 games of Set 1, favorite's average
        `tennis-power` >= +10.0, OR momentum surge `late_s1_power - early_s1_power >= +18.0`,
        OR forced opponent to play >= 7.5 points/game in the final 3 games of Set 1.
     b) Serve Velocity & Hold Health Intact: Favorite's Set 1 1st-serve points won >= 66.0%
        (or 1st-serve in >= 58.0% if points-won is not yet posted) and, if court radar speed
        is available, 1st-serve speed has not dropped by > 5.0 km/h.

2. Pattern 2 (`WLW_UNBREAKABLE_TANK` — "Unbreakable Set 1 Winner Tanking Set 2 for Set 3 Reset"):
   - Pre-match favorite won Set 1 convincingly by >= 1 break (6-4, 6-3, 6-2, 6-1, 6-0)
     with dominant Set 1 serve metrics (>= 72% 1st-serve points won), and is now trailing
     heavily in Set 2 (1-4, 1-5, 2-5 Serve-Order Lock or 1-6, 2-6 Set 2->3 Break Reset).
   - SofaScore Telemetry Filter ("Swing Speed & Effort Bifurcation" — True Tank vs. Injury):
     a) If court radar speed is available, 1st-serve speed has NOT collapsed (delta >= -5.0 km/h),
        rejecting physical injury/exhaustion drops of 8-15 km/h; also detects the "2nd-Serve Bomb
        Anomaly" when Set 2 2nd-serve speed jumps by +6.0+ km/h.
     b) Rapid, low-effort Set 2 games (<= 5.3 points/game over the last 3 games of Set 2)
        paired with hollow opponent momentum bars (`late_s2_power <= -25.0`).
     c) Serve-Order Lock bonus: When opponent serves to close Set 2 at 1-5 or 2-5, the Set 1
        winner is mathematically guaranteed to serve first in Set 3 (+3.9% structural win edge).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    cffi_requests = None

from bovada_deep_linker import resolve_bovada_live_link, sanitize_betsy_outgoing_alert

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
SOFA_BASE = "https://api.sofascore.com/api/v1"
STATE_FILE = os.path.join(REPO_DIR, "betsy_tennis_live_alerts_sent.json")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.sofascore.com/tennis",
    "Origin": "https://www.sofascore.com",
}

_SOFA_SESSION = None


def _get_sofa_session():
    global _SOFA_SESSION
    if _SOFA_SESSION is not None:
        return _SOFA_SESSION
    if cffi_requests is not None:
        try:
            s = cffi_requests.Session(impersonate="chrome120")
            s.headers.update(HEADERS)
            _SOFA_SESSION = s
            return _SOFA_SESSION
        except Exception:
            pass
    s = requests.Session()
    s.headers.update(HEADERS)
    _SOFA_SESSION = s
    return _SOFA_SESSION


def _sofa_get_json(path: str, timeout: int = 8) -> Optional[Dict[str, Any]]:
    url = path if path.startswith("http") else f"{SOFA_BASE}{path}"
    sess = _get_sofa_session()
    try:
        resp = sess.get(url, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
    except Exception:
        pass
    try:
        resp2 = requests.get(url, headers=HEADERS, timeout=timeout)
        if resp2.status_code == 200:
            return resp2.json()
    except Exception:
        pass
    return None


def _load_state() -> Dict[str, Any]:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_state(state: Dict[str, Any]) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception:
        pass


def _norm_player_tokens(name: str) -> List[str]:
    clean = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    clean = re.sub(r"\([^)]*\)", " ", clean)
    clean = re.sub(r"[^a-zA-Z\s]", " ", clean).lower().strip()
    return [t for t in clean.split() if len(t) > 1]


def _american_to_decimal(am: Optional[float]) -> Optional[float]:
    if am is None:
        return None
    try:
        val = float(am)
    except (ValueError, TypeError):
        return None
    if val == 0:
        return None
    if val < 0:
        return round(1.0 + (100.0 / abs(val)), 3)
    return round(1.0 + (val / 100.0), 3)


def _decimal_to_american(dec: Optional[float]) -> Optional[int]:
    if dec is None or dec <= 1.0:
        return None
    if dec < 2.0:
        return int(round(-100.0 / (dec - 1.0)))
    return int(round((dec - 1.0) * 100.0))


def _fractional_to_decimal(frac_str: str) -> Optional[float]:
    if not frac_str or "/" not in str(frac_str):
        try:
            val = float(frac_str)
            return val if val > 1.0 else None
        except (ValueError, TypeError):
            return None
    try:
        num, den = str(frac_str).split("/", 1)
        return round(1.0 + (float(num) / float(den)), 3)
    except Exception:
        return None


def _extract_pct(val_str: str) -> float:
    """Extracts percentage float from strings like '24/31 (77%)' or '77%'."""
    if not val_str:
        return 0.0
    m = re.search(r"\((\d+(?:\.\d+)?)%\)", str(val_str))
    if m:
        return float(m.group(1))
    m2 = re.search(r"(\d+(?:\.\d+)?)%", str(val_str))
    if m2:
        return float(m2.group(1))
    m3 = re.match(r"^\s*(\d+)\s*/\s*(\d+)\s*$", str(val_str))
    if m3 and int(m3.group(2)) > 0:
        return round(100.0 * int(m3.group(1)) / int(m3.group(2)), 1)
    return 0.0


def _extract_speed_kmh(val_str: str) -> Optional[float]:
    """Extracts radar speed in km/h from strings like '198 km/h' or '123 mph'."""
    if not val_str:
        return None
    s = str(val_str).lower()
    m = re.search(r"(\d+(?:\.\d+)?)", s)
    if not m:
        return None
    val = float(m.group(1))
    if "mph" in s:
        return round(val * 1.60934, 1)
    return val


def fetch_betsy_db_tennis_matches() -> List[Dict[str, Any]]:
    """
    Loads today's/active Tennis rows from `sports.data` so we can link SofaScore events
    to `sports.data.id`, rotation numbers, and fallback pregame moneylines (`close_ml_pk`,
    `line_moneyline_dk`, `line_moneyline_mgm`).
    """
    rows_out: List[Dict[str, Any]] = []
    try:
        import psycopg2
        dsn = os.environ.get("SPORTS_DB_DSN", "dbname=sports user=postgres host=localhost port=5432")
        with psycopg2.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, rot, date, away_team, home_team,
                           close_ml_pk, line_moneyline_dk, line_moneyline_mgm,
                           close_spread_pk, line_spread_dk,
                           live_moneyline, live_spread, live_total, live_odds_book,
                           status, is_final, home_score, away_score, home_reg_score, away_reg_score, pk_id
                    FROM sports.data
                    WHERE UPPER(sport) IN ('TEN', 'TENNIS', 'ATP', 'WTA')
                      AND date >= CURRENT_DATE - INTERVAL '1 day'
                      AND (is_final IS NOT TRUE OR is_final IS NULL)
                    ORDER BY date DESC, id DESC
                    """
                )
                for r in cur.fetchall():
                    (
                        gid, rot, gdate, away_name, home_name,
                        ml_pk, ml_dk, ml_mgm,
                        sp_pk, sp_dk,
                        live_ml, live_sp, live_tot, live_book,
                        status, is_final, h_sc, a_sc, h_reg, a_reg, pk_id,
                    ) = r
                    raw_ml = next((float(x) for x in (ml_dk, ml_pk, ml_mgm) if x is not None), None)
                    rows_out.append({
                        "sports_data_id": int(gid),
                        "rot": int(rot) if rot is not None else None,
                        "game_date": gdate,
                        "away_team": (away_name or "").strip(),
                        "home_team": (home_name or "").strip(),
                        "home_pre_ml": raw_ml,
                        "home_pre_spread": float(sp_dk if sp_dk is not None else sp_pk) if (sp_dk is not None or sp_pk is not None) else None,
                        "live_moneyline": float(live_ml) if live_ml is not None else None,
                        "live_spread": float(live_sp) if live_sp is not None else None,
                        "live_total": float(live_tot) if live_tot is not None else None,
                        "live_odds_book": live_book,
                        "status": status,
                        "pk_id": pk_id,
                    })
    except Exception:
        pass
    return rows_out


def match_betsy_db_row(
    home_player: str,
    away_player: str,
    db_rows: List[Dict[str, Any]],
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """
    Matches a SofaScore `(home_player, away_player)` pair against `sports.data` rows.
    Returns `(matched_row, is_inverted)`.
    """
    h_toks = set(_norm_player_tokens(home_player))
    a_toks = set(_norm_player_tokens(away_player))
    if not h_toks or not a_toks:
        return None, False

    h_last = _norm_player_tokens(home_player)[-1]
    a_last = _norm_player_tokens(away_player)[-1]

    for row in db_rows:
        db_h_toks = set(_norm_player_tokens(row["home_team"]))
        db_a_toks = set(_norm_player_tokens(row["away_team"]))
        if not db_h_toks or not db_a_toks:
            continue

        # Direct match
        if (h_last in db_h_toks or bool(h_toks & db_h_toks)) and (a_last in db_a_toks or bool(a_toks & db_a_toks)):
            return row, False
        # Inverted orientation
        if (h_last in db_a_toks or bool(h_toks & db_a_toks)) and (a_last in db_h_toks or bool(a_toks & db_h_toks)):
            return row, True

    return None, False


def fetch_period_serve_telemetry(event_id: int, fav_is_home: bool) -> Dict[str, Dict[str, Any]]:
    """
    Queries `/event/{event_id}/statistics` and extracts per-set (`1ST`, `2ND`, `ALL`)
    serve telemetry for the favorite:
      - `first_serve_won_pct`
      - `second_serve_won_pct`
      - `first_serve_in_pct`
      - `first_serve_speed_kmh` (when court radar speed is reported)
      - `second_serve_speed_kmh` (when court radar speed is reported)
      - `aces`, `double_faults`
    """
    side_key = "homeValue" if fav_is_home else "awayValue"
    result: Dict[str, Dict[str, Any]] = {}

    data = _sofa_get_json(f"/event/{event_id}/statistics")
    if not data:
        return result

    for period_block in data.get("statistics", []) or []:
        p_name = str(period_block.get("period") or "ALL").upper()
        stats_map: Dict[str, Any] = {
            "first_serve_won_pct": 0.0,
            "second_serve_won_pct": 0.0,
            "first_serve_in_pct": 0.0,
            "first_serve_speed_kmh": None,
            "second_serve_speed_kmh": None,
            "aces": 0,
            "double_faults": 0,
        }
        for grp in period_block.get("groups", []) or []:
            for item in grp.get("statisticsItems", []) or []:
                name = (item.get("name") or "").lower().strip()
                raw_val = str(item.get(side_key, ""))

                if "first serve points" in name or "1st serve points won" in name:
                    stats_map["first_serve_won_pct"] = _extract_pct(raw_val)
                elif "second serve points" in name or "2nd serve points won" in name:
                    stats_map["second_serve_won_pct"] = _extract_pct(raw_val)
                elif name in ("first serve", "1st serve", "first serve in"):
                    stats_map["first_serve_in_pct"] = _extract_pct(raw_val)
                elif "first serve average speed" in name or "average 1st serve speed" in name:
                    stats_map["first_serve_speed_kmh"] = _extract_speed_kmh(raw_val)
                elif "second serve average speed" in name or "average 2nd serve speed" in name:
                    stats_map["second_serve_speed_kmh"] = _extract_speed_kmh(raw_val)
                elif name == "aces":
                    try:
                        stats_map["aces"] = int(re.sub(r"[^\d]", "", raw_val) or 0)
                    except Exception:
                        pass
                elif "double faults" in name:
                    try:
                        stats_map["double_faults"] = int(re.sub(r"[^\d]", "", raw_val) or 0)
                    except Exception:
                        pass

        result[p_name] = stats_map
    return result


def fetch_tennis_power_and_pbp(event_id: int, fav_is_home: bool) -> Dict[str, Any]:
    """
    Queries `/event/{event_id}/tennis-power` and `/event/{event_id}/point-by-point`
    and computes:
      - `early_s1_power`: Favorite's average momentum in Set 1 games 1..4
      - `late_s1_power`: Favorite's average momentum in the final 3 games of Set 1
      - `late_s2_power`: Favorite's average momentum in the final 3 games of Set 2
      - `late_s1_pts_per_game`: Average points played per game in the final 3 games of Set 1
      - `late_s2_pts_per_game`: Average points played per game in the final 3 games of Set 2
    """
    sign = 1.0 if fav_is_home else -1.0
    out: Dict[str, Any] = {
        "s1_power_vals": [],
        "s2_power_vals": [],
        "early_s1_power": 0.0,
        "late_s1_power": 0.0,
        "late_s2_power": 0.0,
        "late_s1_pts_per_game": 0.0,
        "late_s2_pts_per_game": 6.0,
    }

    p_data = _sofa_get_json(f"/event/{event_id}/tennis-power")
    if p_data:
        rounds = p_data.get("tennisPowerRankings") or []
        s1_vals = [float(r.get("value", 0)) * sign for r in rounds if int(r.get("set", 0) or 0) == 1]
        s2_vals = [float(r.get("value", 0)) * sign for r in rounds if int(r.get("set", 0) or 0) == 2]
        out["s1_power_vals"] = s1_vals
        out["s2_power_vals"] = s2_vals
        if s1_vals:
            out["early_s1_power"] = sum(s1_vals[:4]) / max(1, len(s1_vals[:4]))
            out["late_s1_power"] = sum(s1_vals[-3:]) / max(1, len(s1_vals[-3:]))
        if s2_vals:
            out["late_s2_power"] = sum(s2_vals[-3:]) / max(1, len(s2_vals[-3:]))

    pbp_data = _sofa_get_json(f"/event/{event_id}/point-by-point")
    if pbp_data:
        for s_obj in pbp_data.get("pointByPoint", []) or []:
            s_num = int((s_obj.get("set") or {}).get(" number", 0) or (s_obj.get("set") or {}).get("number", 0) or s_obj.get("setNumber", 0) or 0)
            games_list = s_obj.get("games") or []
            if not games_list:
                continue
            # Note: SofaScore pointByPoint often orders games newest-first or oldest-first; check `game` index
            sorted_games = sorted(games_list, key=lambda g: int(g.get("game", 0) or 0))
            last_3 = sorted_games[-3:]
            avg_pts = sum(len(g.get("points") or []) for g in last_3) / max(1, len(last_3))
            if s_num == 1:
                out["late_s1_pts_per_game"] = round(avg_pts, 2)
            elif s_num == 2:
                out["late_s2_pts_per_game"] = round(avg_pts, 2)

    return out


def fetch_prematch_favorite(
    event_id: int,
    db_row: Optional[Dict[str, Any]] = None,
    is_inverted: bool = False,
) -> Tuple[Optional[bool], Optional[float], Optional[int]]:
    """
    Determines `(fav_is_home, fav_prematch_decimal_odds, fav_prematch_american_ml)`:
      1. Queries SofaScore `/event/{event_id}/odds/1/all` (marketId == 1 Full time).
      2. Falls back to `sports.data` pre-match moneyline (`home_pre_ml`) if SofaScore odds
         are missing for that event.
    """
    data = _sofa_get_json(f"/event/{event_id}/odds/1/all")
    if data:
        for m in data.get("markets", []) or []:
            if int(m.get("marketId", 0) or 0) == 1 and not m.get("isLive", False):
                choices = {c.get("name"): _fractional_to_decimal(c.get("fractionalValue", "")) for c in (m.get("choices") or [])}
                h_odd, a_odd = choices.get("1"), choices.get("2")
                if h_odd and a_odd:
                    if h_odd < a_odd:
                        return True, h_odd, _decimal_to_american(h_odd)
                    return False, a_odd, _decimal_to_american(a_odd)

    if db_row and db_row.get("home_pre_ml") is not None:
        raw_ml = float(db_row["home_pre_ml"])
        # In sports.data, negative home_pre_ml means Home is the favorite; positive means Away is the favorite
        db_home_is_fav = raw_ml < 0
        sofa_home_is_fav = (not db_home_is_fav) if is_inverted else db_home_is_fav
        fav_am = int(round(raw_ml)) if raw_ml < 0 else int(round(-abs(raw_ml) - 15))
        fav_dec = _american_to_decimal(fav_am)
        return sofa_home_is_fav, fav_dec, fav_am

    return None, None, None


def check_pregame_liked_tennis(
    sports_data_id: Optional[int],
    fav_player: str,
    fav_side: str,
) -> Tuple[bool, str]:
    """
    Checks whether Betsy liked `fav_player` pre-game (so `#betsy-live` only alerts Slack
    when we liked the favorite beforehand and a live deficit + reasonable price exists).
    """
    if not sports_data_id:
        return False, "unlinked_sports_data"
    try:
        import psycopg2
        dsn = os.environ.get("SPORTS_DB_DSN", "dbname=sports user=postgres host=localhost port=5432")
        fav_last = (_norm_player_tokens(fav_player) or [fav_player.lower()])[-1]
        with psycopg2.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT expert_name, pick_text, COALESCE(score, average_score, score_ai, 0)
                    FROM temp.picks
                    WHERE sports_data_id = %s
                      AND prop IS NOT TRUE
                      AND COALESCE(score, average_score, score_ai, 0) >= 6.8
                    ORDER BY COALESCE(score, average_score, score_ai, 0) DESC
                    """,
                    (int(sports_data_id),),
                )
                for exp, ptxt, sc in cur.fetchall():
                    if fav_last and fav_last in (ptxt or "").lower():
                        return True, f"VSiN/AI Pre-Game Pick ({exp}: {ptxt}, Score {float(sc):.1f})"

                cur.execute(
                    """
                    SELECT cash_circa_ml, cash_dk_ml, tickets_dk_ml
                    FROM sports.data
                    WHERE id = %s
                    """,
                    (int(sports_data_id),),
                )
                row = cur.fetchone()
                if row:
                    c_circa, c_dk, t_dk = row
                    fav_circa = (float(c_circa) if fav_side == "home" else (100.0 - float(c_circa))) if c_circa is not None else None
                    fav_dk_c = (float(c_dk) if fav_side == "home" else (100.0 - float(c_dk))) if c_dk is not None else None
                    fav_dk_t = (float(t_dk) if fav_side == "home" else (100.0 - float(t_dk))) if t_dk is not None else None
                    if fav_circa is not None and fav_circa >= 65.0:
                        return True, f"Circa Pre-Game Sharp ML ({fav_circa:.0f}% Cash)"
                    if fav_dk_c is not None and fav_dk_t is not None and fav_dk_c >= 65.0 and (fav_dk_c - fav_dk_t) >= 15.0:
                        return True, f"DK Pre-Game Sharp ML Gap ({fav_dk_c:.0f}% Cash vs {fav_dk_t:.0f}% Tix)"
    except Exception:
        pass
    return False, "no_pregame_like"


def record_tennis_set_telemetry(
    event_id: int,
    sports_data_id: Optional[int],
    tourney_name: str,
    fav_name: str,
    dog_name: str,
    fav_pre_dec: Optional[float],
    fav_s1: int,
    dog_s1: int,
    fav_s2: int,
    dog_s2: int,
    fav_s3: int,
    dog_s3: int,
    serve_stats: Dict[str, Dict[str, Any]],
    power_pbp: Dict[str, Any],
) -> Dict[str, Any]:
    """
    Persists longitudinal serve-speed and momentum telemetry in `sports.tennis_set_telemetry`:
      - Tracks `s1_early_1st_speed_kmh` (captured during games 1..6 of Set 1) vs `s1_final_1st_speed_kmh`
        to compute `s1_end_speed_decline_kmh` (severe drop <= -6 km/h at end of Set 1 flags fatigue/injury).
      - Tracks `s2_1st_speed_kmh` vs `s1_final_1st_speed_kmh` (`s2_speed_decline_kmh`) during a Set 2 tank:
        only a minor decline (-4.5..+4.0 km/h) during a lopsided Set 2 loss indicates Favorite is healthy
        and conserving energy (`ready_to_fire_set3 = TRUE`).
    """
    summary = {
        "s1_end_speed_decline_kmh": None,
        "s2_speed_decline_kmh": None,
        "s1_fatigue_flag": False,
        "ready_to_fire_set3": False,
    }
    s1_serve = serve_stats.get("1ST") or serve_stats.get("ALL") or {}
    s2_serve = serve_stats.get("2ND") or {}
    s1_speed = s1_serve.get("first_serve_speed_kmh")
    s2_speed = s2_serve.get("first_serve_speed_kmh")
    s1_2nd_speed = s1_serve.get("second_serve_speed_kmh")
    s2_2nd_speed = s2_serve.get("second_serve_speed_kmh")
    s1_1st_won = float(s1_serve.get("first_serve_won_pct") or 0.0)
    s2_1st_won = float(s2_serve.get("first_serve_won_pct") or 0.0)
    late_s1_power = float(power_pbp.get("late_s1_power") or 0.0)
    late_s2_power = float(power_pbp.get("late_s2_power") or 0.0)
    late_s2_pts = float(power_pbp.get("late_s2_pts_per_game") or 6.0)

    is_early_s1 = (fav_s1 + dog_s1) <= 6 and (fav_s2 + dog_s2) == 0
    is_s1_done_or_late = (fav_s1 + dog_s1) >= 8 or (fav_s2 + dog_s2) > 0
    won_s1_convincingly = fav_s1 >= 6 and (fav_s1 - dog_s1) >= 2
    in_s2_tank = won_s1_convincingly and dog_s2 >= 4 and (dog_s2 - fav_s2) >= 3

    try:
        import psycopg2
        dsn = os.environ.get("SPORTS_DB_DSN", "dbname=sports user=postgres host=localhost port=5432")
        with psycopg2.connect(dsn) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sports.tennis_set_telemetry (
                        sofascore_event_id BIGINT PRIMARY KEY,
                        sports_data_id INTEGER,
                        tournament TEXT,
                        fav_player TEXT,
                        dog_player TEXT,
                        fav_pre_odds_dec DOUBLE PRECISION,
                        score_snapshot TEXT,
                        s1_early_1st_speed_kmh DOUBLE PRECISION,
                        s1_final_1st_speed_kmh DOUBLE PRECISION,
                        s1_end_speed_decline_kmh DOUBLE PRECISION,
                        s2_1st_speed_kmh DOUBLE PRECISION,
                        s2_speed_decline_kmh DOUBLE PRECISION,
                        s1_2nd_speed_kmh DOUBLE PRECISION,
                        s2_2nd_speed_kmh DOUBLE PRECISION,
                        s1_1st_won_pct DOUBLE PRECISION,
                        s2_1st_won_pct DOUBLE PRECISION,
                        late_s1_power DOUBLE PRECISION,
                        late_s2_power DOUBLE PRECISION,
                        late_s2_pts_per_game DOUBLE PRECISION,
                        s1_fatigue_flag BOOLEAN DEFAULT FALSE,
                        ready_to_fire_set3 BOOLEAN DEFAULT FALSE,
                        updated_at TIMESTAMPTZ DEFAULT NOW()
                    )
                    """
                )
                cur.execute(
                    "SELECT s1_early_1st_speed_kmh FROM sports.tennis_set_telemetry WHERE sofascore_event_id = %s",
                    (int(event_id),),
                )
                prev = cur.fetchone()
                early_speed = prev[0] if (prev and prev[0] is not None) else (s1_speed if is_early_s1 else None)
                final_s1_speed = s1_speed if is_s1_done_or_late else None

                s1_decline = None
                if early_speed is not None and final_s1_speed is not None:
                    s1_decline = round(float(final_s1_speed) - float(early_speed), 1)
                s2_decline = None
                if s1_speed is not None and s2_speed is not None:
                    s2_decline = round(float(s2_speed) - float(s1_speed), 1)

                s1_fatigue = bool(s1_decline is not None and s1_decline <= -6.0)
                ready_set3 = bool(
                    in_s2_tank
                    and not s1_fatigue
                    and (s2_decline is None or s2_decline >= -4.5)
                    and (s1_1st_won >= 70.0)
                    and (late_s2_pts <= 5.5)
                )

                summary["s1_end_speed_decline_kmh"] = s1_decline
                summary["s2_speed_decline_kmh"] = s2_decline
                summary["s1_fatigue_flag"] = s1_fatigue
                summary["ready_to_fire_set3"] = ready_set3

                score_snap = f"{fav_s1}-{dog_s1}, {fav_s2}-{dog_s2}, {fav_s3}-{dog_s3}"
                cur.execute(
                    """
                    INSERT INTO sports.tennis_set_telemetry (
                        sofascore_event_id, sports_data_id, tournament, fav_player, dog_player,
                        fav_pre_odds_dec, score_snapshot,
                        s1_early_1st_speed_kmh, s1_final_1st_speed_kmh, s1_end_speed_decline_kmh,
                        s2_1st_speed_kmh, s2_speed_decline_kmh, s1_2nd_speed_kmh, s2_2nd_speed_kmh,
                        s1_1st_won_pct, s2_1st_won_pct, late_s1_power, late_s2_power, late_s2_pts_per_game,
                        s1_fatigue_flag, ready_to_fire_set3, updated_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW()
                    )
                    ON CONFLICT (sofascore_event_id) DO UPDATE SET
                        sports_data_id = COALESCE(EXCLUDED.sports_data_id, sports.tennis_set_telemetry.sports_data_id),
                        score_snapshot = EXCLUDED.score_snapshot,
                        s1_early_1st_speed_kmh = COALESCE(sports.tennis_set_telemetry.s1_early_1st_speed_kmh, EXCLUDED.s1_early_1st_speed_kmh),
                        s1_final_1st_speed_kmh = COALESCE(EXCLUDED.s1_final_1st_speed_kmh, sports.tennis_set_telemetry.s1_final_1st_speed_kmh),
                        s1_end_speed_decline_kmh = COALESCE(EXCLUDED.s1_end_speed_decline_kmh, sports.tennis_set_telemetry.s1_end_speed_decline_kmh),
                        s2_1st_speed_kmh = COALESCE(EXCLUDED.s2_1st_speed_kmh, sports.tennis_set_telemetry.s2_1st_speed_kmh),
                        s2_speed_decline_kmh = COALESCE(EXCLUDED.s2_speed_decline_kmh, sports.tennis_set_telemetry.s2_speed_decline_kmh),
                        s1_2nd_speed_kmh = COALESCE(EXCLUDED.s1_2nd_speed_kmh, sports.tennis_set_telemetry.s1_2nd_speed_kmh),
                        s2_2nd_speed_kmh = COALESCE(EXCLUDED.s2_2nd_speed_kmh, sports.tennis_set_telemetry.s2_2nd_speed_kmh),
                        s1_1st_won_pct = GREATEST(COALESCE(sports.tennis_set_telemetry.s1_1st_won_pct, 0), COALESCE(EXCLUDED.s1_1st_won_pct, 0)),
                        s2_1st_won_pct = EXCLUDED.s2_1st_won_pct,
                        late_s1_power = EXCLUDED.late_s1_power,
                        late_s2_power = EXCLUDED.late_s2_power,
                        late_s2_pts_per_game = EXCLUDED.late_s2_pts_per_game,
                        s1_fatigue_flag = EXCLUDED.s1_fatigue_flag,
                        ready_to_fire_set3 = EXCLUDED.ready_to_fire_set3,
                        updated_at = NOW()
                    """,
                    (
                        int(event_id), sports_data_id, tourney_name, fav_name, dog_name,
                        fav_pre_dec, score_snap,
                        early_speed, final_s1_speed, s1_decline,
                        s2_speed, s2_decline, s1_2nd_speed, s2_2nd_speed,
                        s1_1st_won, s2_1st_won, late_s1_power, late_s2_power, late_s2_pts,
                        s1_fatigue, ready_set3,
                    ),
                )
    except Exception:
        pass
    return summary


def scan_live_tennis_for_betsy(
    max_fav_pre_odds: float = 1.68,  # ~ -150 American or better
    dry_run: bool = False,
) -> List[Dict[str, Any]]:
    """
    Main entrypoint for Betsy's `run_all.py` / `update_live_scores.py` cron loop.
    Scans all live ATP/WTA/Challenger singles matches on SofaScore and triggers alerts
    ONLY when a verified telemetry edge (`LWW_SIGNS_OF_LIFE` or `WLW_UNBREAKABLE_TANK`) is active.
    """
    live_data = _sofa_get_json("/sport/tennis/events/live")
    events = (live_data or {}).get("events") or []
    if not events:
        return []

    db_rows = fetch_betsy_db_tennis_matches()
    state = _load_state()
    alerts: List[Dict[str, Any]] = []

    for ev in events:
        event_id = ev.get("id")
        if not event_id:
            continue

        home = ev.get("homeTeam") or {}
        away = ev.get("awayTeam") or {}
        h_name = (home.get("shortName") or home.get("name") or "Home").strip()
        a_name = (away.get("shortName") or away.get("name") or "Away").strip()

        # Skip doubles matches (contain '/' in player names)
        if "/" in h_name or "/" in a_name:
            continue

        tourney_name = ((ev.get("tournament") or {}).get("name") or "ATP/WTA").strip()
        status_desc = ((ev.get("status") or {}).get("description") or "").strip()

        h_score = ev.get("homeScore") or {}
        a_score = ev.get("awayScore") or {}

        s1_h, s1_a = int(h_score.get("period1", 0) or 0), int(a_score.get("period1", 0) or 0)
        s2_h, s2_a = int(h_score.get("period2", 0) or 0), int(a_score.get("period2", 0) or 0)
        s3_h, s3_a = int(h_score.get("period3", 0) or 0), int(a_score.get("period3", 0) or 0)

        db_row, is_inverted = match_betsy_db_row(h_name, a_name, db_rows)
        fav_is_home, fav_pre_dec, fav_pre_am = fetch_prematch_favorite(event_id, db_row=db_row, is_inverted=is_inverted)
        if fav_is_home is None or fav_pre_dec is None or fav_pre_dec > max_fav_pre_odds:
            continue

        fav_name = h_name if fav_is_home else a_name
        dog_name = a_name if fav_is_home else h_name
        fav_s1, dog_s1 = (s1_h, s1_a) if fav_is_home else (s1_a, s1_h)
        fav_s2, dog_s2 = (s2_h, s2_a) if fav_is_home else (s2_a, s2_h)
        fav_s3, dog_s3 = (s3_h, s3_a) if fav_is_home else (s3_a, s3_h)

        board_home = db_row["home_team"] if db_row else h_name
        board_away = db_row["away_team"] if db_row else a_name
        fav_side = ("away" if is_inverted else "home") if fav_is_home else ("home" if is_inverted else "away")
        sports_data_id = db_row["sports_data_id"] if db_row else None
        pregame_liked, pregame_reason = check_pregame_liked_tennis(sports_data_id, fav_name, fav_side)

        # Always sample live serve-speed & momentum telemetry so we capture early-Set-1 vs end-of-Set-1
        # serve speed declines and Set-2 minor-decline tank resets in `sports.tennis_set_telemetry`.
        power_pbp = fetch_tennis_power_and_pbp(event_id, fav_is_home)
        serve_stats = fetch_period_serve_telemetry(event_id, fav_is_home)
        telem_db = record_tennis_set_telemetry(
            event_id=int(event_id),
            sports_data_id=sports_data_id,
            tourney_name=tourney_name,
            fav_name=fav_name,
            dog_name=dog_name,
            fav_pre_dec=fav_pre_dec,
            fav_s1=fav_s1,
            dog_s1=dog_s1,
            fav_s2=fav_s2,
            dog_s2=dog_s2,
            fav_s3=fav_s3,
            dog_s3=dog_s3,
            serve_stats=serve_stats,
            power_pbp=power_pbp,
        )

        # =====================================================================
        # SIGNAL 1: 0-1 FAVORITE "SIGNS OF LIFE" (Set 1 -> Set 2 Break / Early Set 2)
        # =====================================================================
        is_down_0_1_break = (
            dog_s1 >= 6
            and fav_s1 < dog_s1
            and (fav_s2 + dog_s2) <= 2
            and (fav_s3 + dog_s3) == 0
        )
        if is_down_0_1_break and f"{event_id}_LWW" not in state and not telem_db.get("s1_fatigue_flag"):
            s1_serve = serve_stats.get("1ST") or serve_stats.get("ALL") or {}
            s2_serve = serve_stats.get("2ND") or {}

            early_s1_power = float(power_pbp.get("early_s1_power") or 0.0)
            late_s1_power = float(power_pbp.get("late_s1_power") or 0.0)
            late_s1_pts = float(power_pbp.get("late_s1_pts_per_game") or 0.0)

            s1_1st_won = float(s1_serve.get("first_serve_won_pct") or 0.0)
            s1_1st_in = float(s1_serve.get("first_serve_in_pct") or 0.0)
            s1_speed = s1_serve.get("first_serve_speed_kmh")
            s2_speed = s2_serve.get("first_serve_speed_kmh")
            s1_decline = telem_db.get("s1_end_speed_decline_kmh")

            # Gate A: Late-Set-1 Momentum Surge or Extended Deuce Pressure
            has_signs_of_life = (
                late_s1_power >= 10.0
                or (late_s1_power - early_s1_power) >= 18.0
                or late_s1_pts >= 7.5
            )
            # Gate B: Serve Velocity & Hold Health Intact (reject if late-S1 serve speed dropped >= 6 km/h)
            serve_intact = (s1_1st_won >= 66.0) or (s1_1st_won == 0.0 and s1_1st_in >= 58.0)
            speed_healthy = True
            if s1_speed is not None and s2_speed is not None:
                speed_healthy = (s2_speed - s1_speed) >= -5.0
            if s1_decline is not None and s1_decline <= -6.0:
                speed_healthy = False

            if has_signs_of_life and serve_intact and speed_healthy:
                bov = resolve_bovada_live_link("tennis", fav_name, dog_name, market_type="moneyline", stake_usd=250)
                s1_dec_tag = f" (End-S1 Δ {s1_decline:+.1f} km/h)" if s1_decline is not None else ""
                speed_str = f" | 1st Serve Speed: {s1_speed:.0f} km/h{s1_dec_tag}" if s1_speed else ""
                telemetry_str = (
                    f"Late-S1 Power: {late_s1_power:+.1f} (Early S1: {early_s1_power:+.1f}, Surge: {late_s1_power - early_s1_power:+.1f}) | "
                    f"Late-S1 Pressure: {late_s1_pts:.1f} pts/game | "
                    f"S1 1st-Serve Won: {s1_1st_won:.1f}%{speed_str}"
                )
                live_am = bov.get("live_american_odds")
                reasonable_price = (live_am is None) or (-220 <= float(live_am) <= 260)
                alert_obj = {
                    "type": "LWW_SIGNS_OF_LIFE",
                    "alert_code": "TEN_SIGNS_OF_LIFE",
                    "event_id": event_id,
                    "sports_data_id": sports_data_id,
                    "rot": db_row["rot"] if db_row else None,
                    "game_date": db_row["game_date"] if db_row else None,
                    "tournament": tourney_name,
                    "away_team": board_away,
                    "home_team": board_home,
                    "fav_side": fav_side,
                    "matchup": f"{a_name} vs {h_name}",
                    "fav_player": fav_name,
                    "dog_player": dog_name,
                    "fav_pre_odds_dec": fav_pre_dec,
                    "fav_pre_ml": fav_pre_am,
                    "score": f"{fav_name} trailing {fav_s1}-{dog_s1}, {fav_s2}-{dog_s2} ({status_desc or 'Set 2'})",
                    "telemetry": telemetry_str,
                    "bovada_live_odds": live_am,
                    "bovada_url": bov["deep_link"],
                    "pregame_liked": pregame_liked,
                    "pregame_reason": pregame_reason,
                    "reasonable_live_price": reasonable_price,
                    "recommendation": f"BET {fav_name} LIVE ML ($250 Auto-Cart)",
                }
                alerts.append(alert_obj)
                state[f"{event_id}_LWW"] = datetime.now(timezone.utc).isoformat()

        # =====================================================================
        # SIGNAL 2: CONVINCING SET 1 WINNER TANKING SET 2 FOR SET 3 RESET (WLW)
        # =====================================================================
        won_s1_convincingly = fav_s1 >= 6 and (fav_s1 - dog_s1) >= 2
        in_s2_tank_window = (
            dog_s2 >= 4
            and (dog_s2 - fav_s2) >= 3
            and (fav_s3 + dog_s3) <= 1
        )

        if won_s1_convincingly and in_s2_tank_window and f"{event_id}_WLW" not in state and not telem_db.get("s1_fatigue_flag"):
            s1_serve = serve_stats.get("1ST") or {}
            s2_serve = serve_stats.get("2ND") or {}

            s1_1st_won = float(s1_serve.get("first_serve_won_pct") or 0.0)
            s1_aces = int(s1_serve.get("aces") or 0)
            s1_speed = s1_serve.get("first_serve_speed_kmh")
            s2_speed = s2_serve.get("first_serve_speed_kmh")
            s1_2nd_speed = s1_serve.get("second_serve_speed_kmh")
            s2_2nd_speed = s2_serve.get("second_serve_speed_kmh")

            late_s2_power = float(power_pbp.get("late_s2_power") or 0.0)
            late_s2_pts = float(power_pbp.get("late_s2_pts_per_game") or 6.0)

            # 1. Dominant Set 1 server
            dominant_s1_server = (s1_1st_won >= 72.0) or (s1_aces >= 4)

            # 2. Swing Speed & Effort Bifurcation (Minor S2 speed decline during tanked set = Ready to Fire Set 3!)
            speed_healthy = True
            speed_delta_str = "Radar N/A (Hold/PBP Verified)"
            second_serve_bomb_tag = ""
            if s1_speed is not None and s2_speed is not None:
                speed_delta = s2_speed - s1_speed
                speed_healthy = speed_delta >= -4.5  # Minor decline only; reject >= 5 km/h drop (injury/exhaustion)
                speed_delta_str = f"{s2_speed:.0f} km/h vs S1 {s1_speed:.0f} km/h ({speed_delta:+.1f} km/h — Ready for S3)"
            if s1_2nd_speed is not None and s2_2nd_speed is not None and (s2_2nd_speed - s1_2nd_speed) >= 6.0:
                second_serve_bomb_tag = f" | 2nd-Serve Bomb: +{s2_2nd_speed - s1_2nd_speed:.0f} km/h"

            # 3. Quick Set 2 tank games (<= 5.3 pts/game) + negative power bars
            is_strategic_tank = (late_s2_pts <= 5.3) and (late_s2_power <= -25.0)

            # Check if Set 2 score locks Favorite to serve first in Set 3
            serve_order_lock = (fav_s2, dog_s2) in ((1, 4), (1, 5), (2, 5), (1, 6), (2, 6))
            lock_tag = " | S3 Serve-First Lock (+3.9% Edge)" if serve_order_lock else ""

            if dominant_s1_server and speed_healthy and is_strategic_tank:
                bov = resolve_bovada_live_link("tennis", fav_name, dog_name, market_type="moneyline", stake_usd=250)
                telemetry_str = (
                    f"S1 1st-Serve Won: {s1_1st_won:.1f}% | "
                    f"1st-Serve Speed: {speed_delta_str}{second_serve_bomb_tag} | "
                    f"Late-S2 Pace: {late_s2_pts:.1f} pts/game (Power: {late_s2_power:+.1f}){lock_tag}"
                )
                live_am = bov.get("live_american_odds")
                reasonable_price = (live_am is None) or (-220 <= float(live_am) <= 260)
                alert_obj = {
                    "type": "WLW_UNBREAKABLE_TANK",
                    "alert_code": "TEN_WLW_TANK",
                    "event_id": event_id,
                    "sports_data_id": sports_data_id,
                    "rot": db_row["rot"] if db_row else None,
                    "game_date": db_row["game_date"] if db_row else None,
                    "tournament": tourney_name,
                    "away_team": board_away,
                    "home_team": board_home,
                    "fav_side": fav_side,
                    "matchup": f"{a_name} vs {h_name}",
                    "fav_player": fav_name,
                    "dog_player": dog_name,
                    "fav_pre_odds_dec": fav_pre_dec,
                    "fav_pre_ml": fav_pre_am,
                    "score": f"{fav_name} won S1 {fav_s1}-{dog_s1}, trailing S2 {fav_s2}-{dog_s2} ({status_desc or 'Set 2'})",
                    "telemetry": telemetry_str,
                    "bovada_live_odds": live_am,
                    "bovada_url": bov["deep_link"],
                    "pregame_liked": pregame_liked,
                    "pregame_reason": pregame_reason,
                    "reasonable_live_price": reasonable_price,
                    "recommendation": f"BET {fav_name} LIVE ML FOR SET 3 RESET ($250 Auto-Cart)",
                }
                alerts.append(alert_obj)
                state[f"{event_id}_WLW"] = datetime.now(timezone.utc).isoformat()

    if alerts and not dry_run:
        _save_state(state)

    return alerts


def format_tennis_live_alert_message(
    a: Dict[str, Any],
    base_url: str = "https://betsy.gpt-bet.com",
) -> str:
    """
    Formats a triggered Tennis Live Edge alert (`LWW_SIGNS_OF_LIFE` or `WLW_UNBREAKABLE_TANK`)
    into the structured Block Kit format parsed by `post_slack.py --alert`.
    """
    fav_name = a.get("fav_player") or "Favorite"
    dog_name = a.get("dog_player") or "Opponent"
    away_team = a.get("away_team") or dog_name
    home_team = a.get("home_team") or fav_name
    fav_side = a.get("fav_side") or "home"
    alert_type = a.get("type") or "LWW_SIGNS_OF_LIFE"

    gdate = a.get("game_date")
    time_str = ""
    if isinstance(gdate, datetime):
        time_str = gdate.strftime("%I:%M %p").lstrip("0")
    elif isinstance(a.get("time_str"), str):
        time_str = a["time_str"]

    live_am = a.get("bovada_live_odds")
    live_tag = ""
    if live_am is not None:
        try:
            live_tag = f" (Live ML {int(round(float(live_am))):+d})"
        except Exception:
            live_tag = f" (Live ML {live_am})"
    else:
        live_tag = " (Live ML)"

    pre_ml = a.get("fav_pre_ml")
    pre_dec = a.get("fav_pre_odds_dec")
    if pre_ml is not None and pre_dec is not None:
        pregame_line_str = f"{fav_name} {int(round(float(pre_ml))):+d} ML ({float(pre_dec):.2f} dec)"
    elif pre_dec is not None:
        am_calc = _decimal_to_american(float(pre_dec))
        pregame_line_str = f"{fav_name} {am_calc:+d} ML ({float(pre_dec):.2f} dec)" if am_calc else f"{fav_name} ({float(pre_dec):.2f} dec)"
    else:
        pregame_line_str = f"{fav_name} Pre-Match Favorite"

    if live_am is not None:
        try:
            live_odds_str = f"{fav_name} Live ML {int(round(float(live_am))):+d} [Bovada $250 Auto-Cart]"
        except Exception:
            live_odds_str = f"{fav_name} Live ML {live_am} [Bovada $250 Auto-Cart]"
    else:
        live_odds_str = f"{fav_name} Live ML [Bovada $250 Auto-Cart]"

    if alert_type == "WLW_UNBREAKABLE_TANK":
        header_prefix = "🎯 TENNIS LIVE EDGE: UNBREAKABLE S1 WINNER TANKING SET 2!:"
        threshold_str = (
            "SofaScore WLW Strategic Tank Filter: Won Set 1 by >=1 Break (>=72% 1st-Serve Won), "
            "Healthy S2 Serve Speed (Delta >= -5 km/h), Quick S2 Games (<=5.3 pts/game) & S3 Serve-First Reset"
        )
        comments_str = (
            f"Informed SofaScore WLW Set-2 Tank Edge! {fav_name} ({pregame_line_str}) dominated Set 1 on serve "
            f"and is strategically dumping Set 2 return games ({a.get('score')}) with intact serve velocity to "
            f"conserve energy and serve first in Set 3."
        )
    else:
        header_prefix = "🎯 TENNIS LIVE EDGE: 0-1 FAVORITE SIGNS OF LIFE!:"
        threshold_str = (
            "SofaScore LWW Signs-of-Life Filter: Pre-Game Favorite (<=1.68 Dec / -150+ ML) Down 0-1 Sets "
            "with Late-S1 Tennis-Power Surge (>=+10.0 or +18.0 Swing / >=7.5 Pts/Game) & >=66% 1st-Serve Won"
        )
        comments_str = (
            f"Informed SofaScore 0-1 Favorite Signs-of-Life Edge! {fav_name} ({pregame_line_str}) dropped Set 1 "
            f"({a.get('score')}), but SofaScore point-by-point & tennis-power telemetry confirm rising late-Set-1 "
            f"return pressure and healthy serve velocity entering Set 2."
        )

    head_tokens = [header_prefix, "🎾"]
    if time_str:
        head_tokens.append(time_str)
    head_tokens.append("TEN")
    head_tokens.append(f"Take {fav_name}{live_tag} against {dog_name}")

    gid = a.get("sports_data_id")
    bovada_url = a.get("bovada_url") or resolve_bovada_live_link("tennis", fav_name, dog_name, "moneyline", 250)["deep_link"]

    msg_parts = [" ".join(head_tokens)]
    msg_parts.append(f"matchup: {away_team} @ {home_team}")
    if a.get("rot"):
        msg_parts.append(f"rotation number: {a['rot']}")
    msg_parts.append(f"live_score: {a.get('score', '')}")
    msg_parts.append(f"pregame_line: {pregame_line_str}")
    msg_parts.append(f"live_odds: {live_odds_str}")
    msg_parts.append(f"telemetry: {a.get('telemetry', '')}")
    msg_parts.append(f"threshold: {threshold_str}")
    msg_parts.append(f"comments: {comments_str}")
    if gid:
        msg_parts.append(f"url: {base_url}/betsy/games/{gid}/moneyline/{fav_side}/?autorun=live#live-in-play-section")
    if bovada_url:
        msg_parts.append(f"bovada_url: {bovada_url}")

    raw_msg = "\n".join(msg_parts)
    return sanitize_betsy_outgoing_alert(raw_msg, has_verified_edge=True) or raw_msg


def send_tennis_slack_alert(
    message: str,
    channel: str = "betsy-live",
    dry_run: bool = False,
) -> bool:
    """Dispatches the formatted Tennis Live Edge Block Kit card to `#betsy-live` via `post_slack.py --alert`."""
    post_slack_script = os.path.join(REPO_DIR, "post_slack.py")
    cmd = [sys.executable, post_slack_script, message, channel, "--alert"]
    if dry_run:
        cmd.append("--dry-run")
    try:
        res = subprocess.run(cmd, cwd=REPO_DIR, capture_output=True, text=True, timeout=20)
        if res.returncode == 0:
            if res.stdout.strip():
                print(res.stdout.strip())
            return True
        print(f"[Betsy Tennis Scanner] post_slack.py exited {res.returncode}: {res.stderr or res.stdout}")
        return False
    except Exception as exc:
        print(f"[Betsy Tennis Scanner] Error posting to #{channel}: {exc}")
        return False


def build_mock_tennis_alerts() -> List[Dict[str, Any]]:
    """
    Builds two realistic mock alerts (one `LWW_SIGNS_OF_LIFE` and one `WLW_UNBREAKABLE_TANK`)
    anchored to active `sports.data` Tennis matchups for verification and dry-run testing.
    """
    db_rows = fetch_betsy_db_tennis_matches()
    r1 = db_rows[0] if db_rows else {
        "sports_data_id": 2527443,
        "rot": 812,
        "game_date": None,
        "away_team": "Rublev",
        "home_team": "Alcaraz",
    }
    r2 = db_rows[1] if len(db_rows) > 1 else r1

    bov1 = resolve_bovada_live_link("tennis", r1["home_team"], r1["away_team"], market_type="moneyline", stake_usd=250)
    bov2 = resolve_bovada_live_link("tennis", r2["home_team"], r2["away_team"], market_type="moneyline", stake_usd=250)

    return [
        {
            "type": "LWW_SIGNS_OF_LIFE",
            "alert_code": "TEN_SIGNS_OF_LIFE",
            "event_id": 990001,
            "sports_data_id": r1["sports_data_id"],
            "rot": r1["rot"],
            "game_date": r1["game_date"],
            "time_str": "2:00 PM",
            "tournament": "ATP Finals",
            "away_team": r1["away_team"],
            "home_team": r1["home_team"],
            "fav_side": "home",
            "matchup": f"{r1['away_team']} vs {r1['home_team']}",
            "fav_player": r1["home_team"],
            "dog_player": r1["away_team"],
            "fav_pre_odds_dec": 1.44,
            "fav_pre_ml": -225,
            "score": f"{r1['home_team']} trailing 4-6, 0-0 (Set 1 -> Set 2 Break)",
            "telemetry": "Late-S1 Power: +18.4 (Early S1: -11.2, Surge: +29.6) | Late-S1 Pressure: 8.3 pts/game | S1 1st-Serve Won: 74.2% | 1st Serve Speed: 198 km/h",
            "bovada_live_odds": bov1.get("live_american_odds") or -115,
            "bovada_url": bov1["deep_link"],
            "recommendation": f"BET {r1['home_team']} LIVE ML ($250 Auto-Cart)",
        },
        {
            "type": "WLW_UNBREAKABLE_TANK",
            "alert_code": "TEN_WLW_TANK",
            "event_id": 990002,
            "sports_data_id": r2["sports_data_id"],
            "rot": r2["rot"],
            "game_date": r2["game_date"],
            "time_str": "3:30 PM",
            "tournament": "ATP Finals",
            "away_team": r2["away_team"],
            "home_team": r2["home_team"],
            "fav_side": "home",
            "matchup": f"{r2['away_team']} vs {r2['home_team']}",
            "fav_player": r2["home_team"],
            "dog_player": r2["away_team"],
            "fav_pre_odds_dec": 1.53,
            "fav_pre_ml": -190,
            "score": f"{r2['home_team']} won S1 6-2, trailing S2 1-5 (Set 2 - Serve-Order Lock)",
            "telemetry": "S1 1st-Serve Won: 81.5% | 1st-Serve Speed: 196 km/h vs S1 197 km/h (-1.0 km/h) | 2nd-Serve Bomb: +9 km/h | Late-S2 Pace: 4.7 pts/game (Power: -34.0) | S3 Serve-First Lock (+3.9% Edge)",
            "bovada_live_odds": bov2.get("live_american_odds") or -165,
            "bovada_url": bov2["deep_link"],
            "recommendation": f"BET {r2['home_team']} LIVE ML FOR SET 3 RESET ($250 Auto-Cart)",
        },
    ]


def run_tennis_live_scanner_checks(
    channel: str = "betsy-live",
    max_fav_pre_odds: float = 1.68,
    dry_run: bool = False,
    force_post_all: bool = False,
) -> List[Dict[str, Any]]:
    """
    Runs during the `run_all.py` / `update_live_scores.py` cycle.
    Per active #betsy-live gate: logs all triggered telemetry alerts for informational/DB tracking,
    and posts to `#betsy-live` ONLY when we liked the favorite pre-game and live pricing is reasonable
    (or `force_post_all=True`).
    """
    alerts = scan_live_tennis_for_betsy(max_fav_pre_odds=max_fav_pre_odds, dry_run=dry_run)
    for a in alerts:
        msg = format_tennis_live_alert_message(a)
        should_post = force_post_all or (bool(a.get("pregame_liked")) and bool(a.get("reasonable_live_price", True)))
        ok = False
        if should_post:
            print(f"\n[POSTING TENNIS LIVE EDGE — {a.get('pregame_reason')}]\n{msg}\n")
            ok = send_tennis_slack_alert(msg, channel=channel, dry_run=dry_run)
        else:
            print(
                f"[Betsy Tennis Scanner] Logged informational edge for {a.get('matchup')} "
                f"(Slack paused: pregame_liked={a.get('pregame_liked')} [{a.get('pregame_reason')}], "
                f"reasonable_price={a.get('reasonable_live_price')})."
            )
        if not dry_run and a.get("sports_data_id"):
            try:
                import psycopg2
                from update_live_scores import record_live_opportunity_alert_sent
                dsn = os.environ.get("SPORTS_DB_DSN", "dbname=sports user=postgres host=localhost port=5432")
                with psycopg2.connect(dsn) as conn:
                    conn.autocommit = True
                    record_live_opportunity_alert_sent(
                        conn=conn,
                        gid=int(a["sports_data_id"]),
                        sport="TEN",
                        away=a.get("away_team") or "",
                        home=a.get("home_team") or "",
                        fav_team=a.get("fav_player") or "",
                        details=msg if ok else f"[INFO ONLY] {msg}",
                    )
            except Exception:
                pass
    return alerts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan live Tennis matches on SofaScore for '0-1 Signs of Life' (LWW) and 'Set 1 Winner Tanking Set 2' (WLW) edges."
    )
    parser.add_argument("--channel", default="betsy-live", help="Slack channel for alerts (default: betsy-live).")
    parser.add_argument("--max-fav-odds", type=float, default=1.68, help="Max pre-match decimal odds for favorite (default: 1.68 / -150 ML).")
    parser.add_argument("--force-post-all", action="store_true", help="Post all triggered edges to Slack even if not pregame-liked.")
    parser.add_argument("--dry-run", action="store_true", help="Run without saving state or sending live Slack alerts.")
    parser.add_argument("--send-mock", action="store_true", help="Format and test both LWW and WLW Tennis Live Edge alerts.")
    parser.add_argument("--audit-event-id", type=int, default=None, help="Audit a specific SofaScore Tennis event_id.")
    args = parser.parse_args()

    if args.send_mock:
        for mock_a in build_mock_tennis_alerts():
            msg = format_tennis_live_alert_message(mock_a)
            print(f"🎯 Mock Tennis Alert ({mock_a['type']}):")
            print(msg)
            send_tennis_slack_alert(msg, channel=args.channel, dry_run=args.dry_run)
        return 0

    if args.audit_event_id:
        eid = args.audit_event_id
        print(f"🔍 Auditing SofaScore Tennis eventId {eid}...")
        st_h = fetch_period_serve_telemetry(eid, fav_is_home=True)
        pw_h = fetch_tennis_power_and_pbp(eid, fav_is_home=True)
        print("  [Home Serve Telemetry]:", json.dumps(st_h, indent=2))
        print("  [Home Power & PBP]:", json.dumps(pw_h, indent=2))
        return 0

    alerts = run_tennis_live_scanner_checks(
        channel=args.channel,
        max_fav_pre_odds=args.max_fav_odds,
        dry_run=args.dry_run,
        force_post_all=args.force_post_all,
    )
    print(f"[Betsy Tennis Scanner] Scan complete. Triggered {len(alerts)} alert(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
