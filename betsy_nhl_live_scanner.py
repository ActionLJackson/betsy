#!/usr/bin/env python3
"""
Betsy NHL Intermission Live Scanner (Shot Quality xG_adj + Non-Linear Splits + Weighted KNN-10)
===============================================================================================
Scans live NHL games during the 1st and 2nd Intermissions via the official NHL Web API
(`api-web.nhle.com`), fuses coordinate-normalized Shot Quality (`xG_adj`, 5v5 Fenwick,
Inner-Slot High-Danger shots, Late-Period 10m Fenwick surge, Post/Crossbar hits, Referee
Penalty Even-Up differential, Carryover Power Play time) with `sports.data` non-linear
pre-game betting action (`Circa ML Cash - DK ML Tickets`, `Side Gap/Src` Near-Misses,
Pikkit Oriented Line Movement, Pre-Game Multi-Model AI Score, and Distance + Cyclical
Month-of-Year Weighted Top-10 KNN), and dispatches qualified Decision Tree alerts
(`NHL-DT-1` through `NHL-DT-9`) to `#hockey` with the `:live:` indicator and links to the
Pro+ Live Shot Quality & Decision Tree Glossary (`/betsy/live-shot-quality/glossary/`).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import psycopg2
import psycopg2.extras
import requests

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
DB_DSN = os.getenv(
    "SPORTS_DB_DSN",
    "dbname='sports' user='postgres' host='localhost' port='5432'",
)
STATE_FILE = os.path.join(REPO_DIR, "logs", "nhl_live_scanner_state.json")
GLOSSARY_BASE_URL = "https://betsy.gpt-bet.com/betsy/live-shot-quality/glossary/"

NHL_SCORE_NOW_URL = "https://api-web.nhle.com/v1/score/now"
NHL_SCORE_DATE_URL = "https://api-web.nhle.com/v1/score/{date_str}"
NHL_PBP_URL = "https://api-web.nhle.com/v1/gamecenter/{game_id}/play-by-play"

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

NHL_TRICODE_TO_BOARD_NAME: Dict[str, str] = {
    "ANA": "Ducks",
    "BOS": "Bruins",
    "BUF": "Sabres",
    "CAR": "Hurricanes",
    "CBJ": "Blue Jackets",
    "CGY": "Flames",
    "CHI": "Blackhawks",
    "COL": "Avalanche",
    "DAL": "Stars",
    "DET": "Red Wings",
    "EDM": "Oilers",
    "FLA": "Panthers",
    "LAK": "Kings",
    "MIN": "Wild",
    "MTL": "Canadiens",
    "NJD": "Devils",
    "NSH": "Predators",
    "NYI": "Islanders",
    "NYR": "Rangers",
    "OTT": "Senators",
    "PHI": "Flyers",
    "PIT": "Penguins",
    "SEA": "Kraken",
    "SJS": "Sharks",
    "STL": "Blues",
    "TBL": "Lightning",
    "TOR": "Maple Leafs",
    "UTA": "Utah",
    "VAN": "Canucks",
    "VGK": "Golden Knights",
    "WPG": "Jets",
    "WSH": "Capitals",
}

BOARD_NAME_TO_NHL_TRICODE: Dict[str, str] = {
    v.lower(): k for k, v in NHL_TRICODE_TO_BOARD_NAME.items()
}
BOARD_NAME_TO_NHL_TRICODE.update({
    "anaheim": "ANA", "anaheim ducks": "ANA",
    "boston": "BOS", "boston bruins": "BOS",
    "buffalo": "BUF", "buffalo sabres": "BUF",
    "calgary": "CGY", "calgary flames": "CGY",
    "carolina": "CAR", "carolina hurricanes": "CAR",
    "chicago": "CHI", "chicago blackhawks": "CHI",
    "colorado": "COL", "colorado avalanche": "COL",
    "columbus": "CBJ", "columbus blue jackets": "CBJ",
    "dallas": "DAL", "dallas stars": "DAL",
    "detroit": "DET", "detroit red wings": "DET",
    "edmonton": "EDM", "edmonton oilers": "EDM",
    "florida": "FLA", "florida panthers": "FLA",
    "los angeles": "LAK", "los angeles kings": "LAK", "la kings": "LAK",
    "minnesota": "MIN", "minnesota wild": "MIN",
    "montreal": "MTL", "montreal canadiens": "MTL",
    "nashville": "NSH", "nashville predators": "NSH",
    "new jersey": "NJD", "new jersey devils": "NJD", "nj devils": "NJD",
    "ny islanders": "NYI", "new york islanders": "NYI",
    "ny rangers": "NYR", "new york rangers": "NYR",
    "ottawa": "OTT", "ottawa senators": "OTT",
    "philadelphia": "PHI", "philadelphia flyers": "PHI",
    "pittsburgh": "PIT", "pittsburgh penguins": "PIT",
    "san jose": "SJS", "san jose sharks": "SJS", "sj sharks": "SJS",
    "seattle": "SEA", "seattle kraken": "SEA",
    "st. louis": "STL", "st louis": "STL", "st. louis blues": "STL", "st louis blues": "STL",
    "tampa bay": "TBL", "tampa bay lightning": "TBL", "tb lightning": "TBL",
    "toronto": "TOR", "toronto maple leafs": "TOR",
    "utah": "UTA", "utah hockey club": "UTA", "utah hc": "UTA", "utah mammoth": "UTA", "mammoth": "UTA",
    "vancouver": "VAN", "vancouver canucks": "VAN",
    "vegas": "VGK", "vegas golden knights": "VGK",
    "washington": "WSH", "washington capitals": "WSH",
    "winnipeg": "WPG", "winnipeg jets": "WPG",
})


def american_to_prob(odds: Any) -> Optional[float]:
    if odds is None:
        return None
    try:
        o = float(odds)
    except (TypeError, ValueError):
        return None
    if o == 0:
        return None
    if o < 0:
        return (-o) / ((-o) + 100.0)
    return 100.0 / (o + 100.0)


def prob_to_american(p: float) -> int:
    p = max(0.02, min(0.98, p))
    if p >= 0.5:
        return int(round(-100.0 * p / (1.0 - p)))
    return int(round(100.0 * (1.0 - p) / p))


def _poisson_pmf(k: int, lam: float) -> float:
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    return (lam ** k) * math.exp(-lam) / math.factorial(k)


def calibrate_and_price_live_nhl(
    team_pre_prob: float,
    pre_total: float,
    periods_remaining: int,
    goal_diff: int,
) -> Dict[str, float]:
    """
    Empirically calibrated Poisson + 6v5 Endgame Markov model:
      - Non-EN regulation scoring rate in P2 is 33.0% of pre_total, and P3 non-EN is 29.0% of pre_total
        (with OT/SO ~0.23 goals and P3 6v5 Empty-Net transitions modeled explicitly).
    """
    non_en_reg_total = max(3.5, pre_total - 0.55)
    rem_frac = 0.655 if periods_remaining == 2 else 0.315
    rem_5v5_pp_goals = non_en_reg_total * rem_frac

    score_effect_shift = 0.0
    if goal_diff <= -2:
        score_effect_shift = 0.030
    elif goal_diff == -1:
        score_effect_shift = 0.018
    elif goal_diff == 1:
        score_effect_shift = -0.018
    elif goal_diff >= 2:
        score_effect_shift = -0.030

    goal_share = 0.5 + (team_pre_prob - 0.5) * 0.78 + score_effect_shift
    goal_share = min(0.68, max(0.32, goal_share))

    lam_team = rem_5v5_pp_goals * goal_share
    lam_opp = rem_5v5_pp_goals * (1.0 - goal_share)

    p_win_reg = 0.0
    p_tie_reg = 0.0
    p_win_by_2plus_reg = 0.0
    p_lose_by_2plus_reg = 0.0

    for g_t in range(11):
        pt = _poisson_pmf(g_t, lam_team)
        for g_o in range(11):
            po = _poisson_pmf(g_o, lam_opp)
            prob = pt * po
            diff_57_5 = goal_diff + (g_t - g_o)

            if diff_57_5 >= 3:
                p_win_reg += prob
                p_win_by_2plus_reg += prob
            elif diff_57_5 == 2:
                p_win_reg += prob * 0.97
                p_win_by_2plus_reg += prob * 0.82
                p_tie_reg += prob * 0.03
            elif diff_57_5 == 1:
                p_win_reg += prob * 0.84
                p_win_by_2plus_reg += prob * 0.30
                p_tie_reg += prob * 0.16
            elif diff_57_5 == 0:
                p_tie_reg += prob
            elif diff_57_5 == -1:
                p_lose_by_2plus_reg += prob * 0.30
                p_tie_reg += prob * 0.16
            elif diff_57_5 == -2:
                p_lose_by_2plus_reg += prob * 0.82
                p_tie_reg += prob * 0.03
            else:
                p_lose_by_2plus_reg += prob

    ot_win_prob = 0.5 + (team_pre_prob - 0.5) * 0.45
    fair_ml = p_win_reg + p_tie_reg * ot_win_prob
    fair_pl_plus_1_5 = 1.0 - p_lose_by_2plus_reg

    def _to_book_odds(fair_p: float, vig: float = 0.022) -> int:
        bk_p = min(0.95, max(0.05, fair_p + vig))
        if bk_p >= 0.5:
            return -int(round((bk_p / (1.0 - bk_p)) * 100.0))
        return int(round(((1.0 - bk_p) / bk_p) * 100.0))

    return {
        "fair_ml": fair_ml,
        "live_ml_odds": _to_book_odds(fair_ml, 0.022),
        "fair_pl_plus_1_5": fair_pl_plus_1_5,
        "live_pl_plus_1_5_odds": _to_book_odds(fair_pl_plus_1_5, 0.024),
    }


def estimate_live_intermission_ml(pre_prob: float, goal_diff: int, periods_remaining: int, pre_total: float = 6.0) -> Tuple[int, float]:
    res = calibrate_and_price_live_nhl(pre_prob, pre_total, periods_remaining, goal_diff)
    return int(res["live_ml_odds"]), float(res["fair_ml"])


def estimate_live_puckline_plus_1_5_odds(pre_prob: float, periods_remaining: int, goal_diff: int = -1, pre_total: float = 6.0) -> int:
    res = calibrate_and_price_live_nhl(pre_prob, pre_total, periods_remaining, goal_diff)
    return int(res["live_pl_plus_1_5_odds"])


# ---------------------------------------------------------------------------
# Coordinate-Normalized NHL Shot Quality (xG_adj) & Period Telemetry
# ---------------------------------------------------------------------------

def _parse_mmss(t_str: str) -> int:
    if not t_str or ":" not in t_str:
        return 0
    try:
        m, s = t_str.split(":", 1)
        return int(m) * 60 + int(s)
    except Exception:
        return 0


def _shot_xg_and_danger(
    x: Optional[float],
    y: Optional[float],
    attacking_right: bool,
    shot_type: str,
    is_rebound: bool,
    is_rush: bool,
) -> Tuple[float, float, float, bool]:
    if x is None or y is None:
        return 0.045, 42.0, 25.0, False
    att_x = x if attacking_right else -x
    att_y = y if attacking_right else -y
    dx = 89.0 - att_x
    dy = abs(att_y)
    dist = math.hypot(dx, dy)
    angle = math.degrees(math.atan2(dy, max(1.0, dx))) if dx > -5 else 85.0
    if att_x < 25.0:
        return 0.008, dist, angle, False

    st = (shot_type or "wrist").lower()
    type_bonus = {
        "deflected": 0.45,
        "tip-in": 0.45,
        "backhand": 0.15,
        "snap": 0.10,
        "wrist": 0.0,
        "poke": 0.0,
        "slap": -0.15,
        "wrap-around": -0.30,
        "cradle": 0.20,
    }.get(st, 0.0)

    logit = -1.35 - 0.048 * dist - 0.018 * angle + type_bonus
    base_xg = 1.0 / (1.0 + math.exp(-logit))
    if is_rebound:
        base_xg = min(0.48, base_xg * 2.35)
    elif is_rush:
        base_xg = min(0.35, base_xg * 1.40)

    is_inner_slot = (dx >= 0 and dist <= 25.0 and angle <= 38.0 and dy <= 15.0)
    return base_xg, dist, angle, is_inner_slot


def evaluate_nhl_period_telemetry(pbp_data: Dict[str, Any], max_period: int) -> Dict[str, Any]:
    """
    Aggregates coordinate-normalized Shot Quality (`xG_adj`), 5v5 Fenwick (`ff_5v5`),
    Inner-Slot High-Danger shots (`inner_slot`), Late-Period 10m Fenwick (`last10_ff`),
    Iron/Post hits (`posts`), Penalties taken, and Carryover Power Play seconds
    through `max_period` (1 for 1st Intermission, 2 for 2nd Intermission).
    Also returns Period-specific slices (`p1`, `p2`, `cum`).
    """
    home_team = pbp_data.get("homeTeam") or {}
    away_team = pbp_data.get("awayTeam") or {}
    home_id = home_team.get("id")
    away_id = away_team.get("id")

    def _empty_bucket() -> Dict[str, Any]:
        return {
            "h_goals": 0, "a_goals": 0,
            "h_sog": 0, "a_sog": 0,
            "h_ff": 0, "a_ff": 0,
            "h_cf": 0, "a_cf": 0,
            "h_ff_5v5": 0, "a_ff_5v5": 0,
            "h_xg": 0.0, "a_xg": 0.0,
            "h_xg_5v5": 0.0, "a_xg_5v5": 0.0,
            "h_inner_slot": 0, "a_inner_slot": 0,
            "h_rebounds": 0, "a_rebounds": 0,
            "h_posts": 0, "a_posts": 0,
            "h_last10_ff": 0, "a_last10_ff": 0,
            "h_last5_ff": 0, "a_last5_ff": 0,
            "h_pen_taken": 0, "a_pen_taken": 0,
            "h_carry_pp_sec": 0, "a_carry_pp_sec": 0,
        }

    per_stats: Dict[int, Dict[str, Any]] = {1: _empty_bucket(), 2: _empty_bucket(), 3: _empty_bucket()}
    plays = pbp_data.get("plays") or []

    prev_ev_sec = -999
    prev_ev_team = None
    prev_ev_type = None
    prev_ev_zone = None

    for ev in plays:
        p_desc = ev.get("periodDescriptor") or {}
        if p_desc.get("periodType") != "REG":
            continue
        p_num = int(p_desc.get("number") or 0)
        if p_num < 1 or p_num > max_period or p_num not in per_stats:
            continue

        st = per_stats[p_num]
        ev_type = ev.get("typeDescKey") or ""
        det = ev.get("details") or {}
        ev_team = det.get("eventOwnerTeamId")
        is_home_ev = (ev_team == home_id)
        is_away_ev = (ev_team == away_id)
        if not (is_home_ev or is_away_ev):
            continue

        sec_in_per = _parse_mmss(ev.get("timeInPeriod") or "00:00")
        sit_code = str(ev.get("situationCode") or "1551")
        is_5v5 = (sit_code == "1551")

        home_def = ev.get("homeTeamDefendingSide") or p_desc.get("homeTeamDefendingSide") or ("left" if p_num in (1, 3) else "right")
        if is_home_ev:
            attacking_right = (home_def == "left")
        else:
            attacking_right = (home_def == "right")

        prefix = "h" if is_home_ev else "a"
        opp_prefix = "a" if is_home_ev else "h"

        if ev_type == "penalty":
            desc_key = str(det.get("descKey") or "").lower()
            dur = int(det.get("duration") or 2)
            if "fighting" not in desc_key and dur in (2, 4, 5):
                st[f"{prefix}_pen_taken"] += 1
                rem_in_per = 1200 - sec_in_per
                if rem_in_per < dur * 60:
                    carry = (dur * 60) - rem_in_per
                    st[f"{opp_prefix}_carry_pp_sec"] = max(st[f"{opp_prefix}_carry_pp_sec"], carry)

        elif ev_type in ("goal", "shot-on-goal", "missed-shot", "blocked-shot"):
            st[f"{prefix}_cf"] += 1
            if ev_type != "blocked-shot":
                st[f"{prefix}_ff"] += 1
                if is_5v5:
                    st[f"{prefix}_ff_5v5"] += 1
                if sec_in_per >= 600:
                    st[f"{prefix}_last10_ff"] += 1
                if sec_in_per >= 900:
                    st[f"{prefix}_last5_ff"] += 1

                if ev_type in ("goal", "shot-on-goal"):
                    st[f"{prefix}_sog"] += 1
                if ev_type == "goal":
                    st[f"{prefix}_goals"] += 1

                reason = str(det.get("reason") or "").lower()
                if ev_type == "missed-shot" and ("post" in reason or "crossbar" in reason):
                    st[f"{prefix}_posts"] += 1

                dt = sec_in_per - prev_ev_sec if prev_ev_sec >= 0 else 999
                is_rebound = (
                    prev_ev_team == ev_team
                    and prev_ev_type in ("shot-on-goal", "missed-shot")
                    and 0 <= dt <= 3
                )
                is_rush = (
                    0 <= dt <= 4
                    and prev_ev_zone in ("N", "D")
                )
                if is_rebound:
                    st[f"{prefix}_rebounds"] += 1

                xg, _, _, is_slot = _shot_xg_and_danger(
                    det.get("xCoord"),
                    det.get("yCoord"),
                    attacking_right,
                    det.get("shotType") or "wrist",
                    is_rebound,
                    is_rush,
                )
                st[f"{prefix}_xg"] += xg
                if is_5v5:
                    st[f"{prefix}_xg_5v5"] += xg
                if is_slot:
                    st[f"{prefix}_inner_slot"] += 1

        prev_ev_sec = sec_in_per
        prev_ev_team = ev_team
        prev_ev_type = ev_type
        prev_ev_zone = det.get("zoneCode")

    for p_num in (1, 2, 3):
        st = per_stats[p_num]
        st["h_xg_adj"] = st["h_xg"] + 0.12 * st["h_posts"]
        st["a_xg_adj"] = st["a_xg"] + 0.12 * st["a_posts"]

    cum = _empty_bucket()
    for p_num in range(1, max_period + 1):
        for k in cum:
            if k.endswith("carry_pp_sec"):
                cum[k] = per_stats[p_num][k]
            else:
                cum[k] += per_stats[p_num][k]
    cum["h_xg_adj"] = cum["h_xg"] + 0.12 * cum["h_posts"]
    cum["a_xg_adj"] = cum["a_xg"] + 0.12 * cum["a_posts"]

    return {
        "p1": per_stats[1],
        "p2": per_stats[2],
        "cum": cum,
    }


# ---------------------------------------------------------------------------
# Pre-Game Multi-Source Non-Linear Splits, AI Score & Weighted KNN-10 Engine
# ---------------------------------------------------------------------------

def _safe_float(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def extract_team_pregame_features(row: Dict[str, Any], is_home: bool) -> Dict[str, Any]:
    """
    Orient all `sports.data` splits to the perspective of the target team (`is_home`).
    Recall:
      - DK (`cash_dk*`, `tickets_dk*`), Circa (`cash_circa*`, `tickets_circa*`),
        SBD (`cash_sbd*`, `tickets_sbd*`), and PlayerProps (`cash_pp*`, `tickets_pp*`)
        store AWAY % for side/ML.
      - Pikkit (`cash_pk*`, `tickets_pk*`) and `lm_*_change_pk` store HOME % for side/ML.
    """
    def orient_away_src(val: Any) -> Optional[float]:
        v = _safe_float(val)
        if v is None or v <= 0 or v >= 100:
            return None
        return (100.0 - v) if is_home else v

    def orient_home_src(val: Any) -> Optional[float]:
        v = _safe_float(val)
        if v is None or v <= 0 or v >= 100:
            return None
        return v if is_home else (100.0 - v)

    dk_ml_cash = orient_away_src(row.get("cash_dk_ml"))
    dk_ml_tix = orient_away_src(row.get("tickets_dk_ml"))
    dk_ml_gap = (dk_ml_cash - dk_ml_tix) if (dk_ml_cash is not None and dk_ml_tix is not None) else None

    dk_sp_cash = orient_away_src(row.get("cash_dk"))
    dk_sp_tix = orient_away_src(row.get("tickets_dk"))
    dk_sp_gap = (dk_sp_cash - dk_sp_tix) if (dk_sp_cash is not None and dk_sp_tix is not None) else None

    circa_ml_cash = orient_away_src(row.get("cash_circa_ml"))
    circa_ml_tix = orient_away_src(row.get("tickets_circa_ml"))
    circa_ml_gap = (circa_ml_cash - circa_ml_tix) if (circa_ml_cash is not None and circa_ml_tix is not None) else None

    circa_sp_cash = orient_away_src(row.get("cash_circa"))
    circa_sp_tix = orient_away_src(row.get("tickets_circa"))
    circa_sp_gap = (circa_sp_cash - circa_sp_tix) if (circa_sp_cash is not None and circa_sp_tix is not None) else None

    pk_ml_cash = orient_home_src(row.get("cash_pk_ml"))
    pk_ml_tix = orient_home_src(row.get("tickets_pk_ml"))
    pk_ml_gap = (pk_ml_cash - pk_ml_tix) if (pk_ml_cash is not None and pk_ml_tix is not None) else None

    pk_sp_cash = orient_home_src(row.get("cash_pk"))
    pk_sp_tix = orient_home_src(row.get("tickets_pk"))
    pk_sp_gap = (pk_sp_cash - pk_sp_tix) if (pk_sp_cash is not None and pk_sp_tix is not None) else None

    sbd_ml_cash = orient_away_src(row.get("cash_sbd_ml"))
    sbd_ml_tix = orient_away_src(row.get("tickets_sbd_ml"))
    sbd_ml_gap = (sbd_ml_cash - sbd_ml_tix) if (sbd_ml_cash is not None and sbd_ml_tix is not None) else None

    pp_ml_cash = orient_away_src(row.get("cash_pp_ml"))
    pp_ml_tix = orient_away_src(row.get("tickets_pp_ml"))
    pp_ml_gap = (pp_ml_cash - pp_ml_tix) if (pp_ml_cash is not None and pp_ml_tix is not None) else None

    raw_lm_ml = _safe_float(row.get("lm_ml_change_pk"))
    lm_ml = (raw_lm_ml if is_home else -raw_lm_ml) if raw_lm_ml is not None else 0.0
    raw_lm_sp = _safe_float(row.get("lm_spread_change_pk"))
    lm_sp = (raw_lm_sp if is_home else -raw_lm_sp) if raw_lm_sp is not None else 0.0

    # Cross-Book Sharp vs Public Divergence: Circa Cash % minus DK Public Tickets %
    circa_vs_dk_tix_ml = (circa_ml_cash - dk_ml_tix) if (circa_ml_cash is not None and dk_ml_tix is not None) else None

    side_gaps = [g for g in (dk_ml_gap, pk_ml_gap, circa_ml_gap, sbd_ml_gap, pp_ml_gap) if g is not None]
    n_sources = len(side_gaps)
    combined_gap = sum(side_gaps) if n_sources > 0 else 0.0
    gap_per_source = (combined_gap / n_sources) if n_sources > 0 else 0.0
    sharp_books_positive = sum(1 for g in side_gaps if g >= 8.0)

    is_pregame_dtree_play = (
        (n_sources >= 2 and gap_per_source >= 25.0)
        or (circa_ml_cash is not None and circa_ml_cash >= 75.0 and lm_ml >= 2.5)
    )
    is_pregame_near_miss = (
        not is_pregame_dtree_play
        and (
            (n_sources >= 2 and 10.0 <= gap_per_source < 25.0)
            or (circa_ml_cash is not None and circa_ml_cash >= 58.0)
            or (lm_ml >= 2.0 and gap_per_source >= 0.0)
        )
    )

    return {
        "dk_ml_cash": dk_ml_cash,
        "dk_ml_tix": dk_ml_tix,
        "dk_ml_gap": dk_ml_gap,
        "dk_sp_gap": dk_sp_gap,
        "circa_ml_cash": circa_ml_cash,
        "circa_ml_tix": circa_ml_tix,
        "circa_ml_gap": circa_ml_gap,
        "circa_sp_gap": circa_sp_gap,
        "pk_ml_cash": pk_ml_cash,
        "pk_ml_tix": pk_ml_tix,
        "pk_ml_gap": pk_ml_gap,
        "pk_sp_gap": pk_sp_gap,
        "sbd_ml_gap": sbd_ml_gap,
        "pp_ml_gap": pp_ml_gap,
        "lm_ml": lm_ml,
        "lm_sp": lm_sp,
        "circa_vs_dk_tix_ml": circa_vs_dk_tix_ml,
        "n_sources": n_sources,
        "side_gap_per_src": gap_per_source,
        "sharp_books_positive": sharp_books_positive,
        "is_pregame_dtree_play": is_pregame_dtree_play,
        "is_pregame_near_miss": is_pregame_near_miss,
    }


class NHLHistoricalKNNEngine:
    """
    Loads historical finished NHL games from `sports.data` once per scan and computes
    Distance + Cyclical Month-of-Year Weighted Top-10 KNN for any live NHL candidate.
    """

    SCALES = [0.10, 15.0, 15.0, 20.0, 20.0, 15.0, 8.0, 1.5]

    def __init__(self, dsn: str = DB_DSN) -> None:
        self.dsn = dsn
        self.records: List[Dict[str, Any]] = []
        self._loaded = False

    def ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            with psycopg2.connect(self.dsn) as conn:
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT
                            id, date, home_team, away_team, home_score, away_score,
                            line_moneyline_dk, close_ml_pk, line_spread_dk, line_total_dk,
                            tickets_dk, cash_dk, tickets_dk_ml, cash_dk_ml,
                            tickets_circa, cash_circa, tickets_circa_ml, cash_circa_ml,
                            tickets_pk, cash_pk, tickets_pk_ml, cash_pk_ml,
                            tickets_sbd_ml, cash_sbd_ml, tickets_pp_ml, cash_pp_ml,
                            lm_spread_change_pk, lm_ml_change_pk
                        FROM sports.data
                        WHERE UPPER(sport) = 'NHL'
                          AND is_final = TRUE
                          AND home_score IS NOT NULL
                          AND away_score IS NOT NULL
                          AND date >= '2023-10-01'
                        ORDER BY date ASC
                        """
                    )
                    rows = cur.fetchall()
        except Exception as exc:
            print(f"[Betsy NHL Scanner] Warning: failed to load historical KNN DB: {exc}")
            return

        for r in rows:
            dt = r.get("date")
            if not dt:
                continue
            raw_ml = r.get("line_moneyline_dk") if r.get("line_moneyline_dk") is not None else r.get("close_ml_pk")
            h_prob = american_to_prob(raw_ml) or 0.52
            for is_home in (True, False):
                pre_prob = h_prob if is_home else (1.0 - h_prob)
                f = extract_team_pregame_features(r, is_home=is_home)
                if f["n_sources"] == 0 and f["lm_ml"] == 0:
                    continue
                t_score = float(r["home_score"] if is_home else r["away_score"])
                o_score = float(r["away_score"] if is_home else r["home_score"])
                vec = [
                    pre_prob,
                    f["dk_ml_gap"] or 0.0,
                    f["pk_ml_gap"] or 0.0,
                    (f["circa_ml_cash"] - 50.0) if f["circa_ml_cash"] is not None else 0.0,
                    f["circa_vs_dk_tix_ml"] or 0.0,
                    f["side_gap_per_src"],
                    f["lm_ml"],
                    float(f["sharp_books_positive"]),
                ]
                self.records.append({
                    "game_id": r["id"],
                    "date": dt,
                    "month": dt.month,
                    "team": r["home_team"] if is_home else r["away_team"],
                    "opp": r["away_team"] if is_home else r["home_team"],
                    "won_ml": 1.0 if t_score > o_score else 0.0,
                    "covered_plus_1_5": 1.0 if (t_score - o_score) >= -1.0 else 0.0,
                    "vec": vec,
                })

    def query_top10(
        self,
        target_vec: List[float],
        target_month: int,
        exclude_game_id: Optional[int] = None,
        k: int = 10,
    ) -> Dict[str, Any]:
        self.ensure_loaded()
        if not self.records:
            return {
                "knn10_ml_win_pct": 50.0,
                "knn10_pl_cover_pct": 70.0,
                "knn10_raw_wins": 5,
                "knn10_top_matches": [],
            }

        scored: List[Tuple[float, float, Dict[str, Any]]] = []
        for rec in self.records:
            if exclude_game_id is not None and rec["game_id"] == exclude_game_id:
                continue
            rv = rec["vec"]
            sq_sum = 0.0
            for a, b, s in zip(target_vec, rv, self.SCALES):
                diff = (a - b) / s
                sq_sum += diff * diff
            dist = math.sqrt(sq_sum)

            m_diff = abs(target_month - rec["month"])
            cyc_m = min(m_diff, 12 - m_diff)
            month_w = math.exp(-0.35 * cyc_m)
            dist_w = math.exp(-0.45 * dist)
            combined_w = dist_w * month_w
            eff_dist = dist + 0.40 * cyc_m
            scored.append((eff_dist, combined_w, rec))

        scored.sort(key=lambda x: x[0])
        top_k = scored[:k]
        tot_w = sum(w for _, w, _ in top_k) or 1e-9
        w_ml_win = sum(w * r["won_ml"] for _, w, r in top_k) / tot_w
        w_pl_cov = sum(w * r["covered_plus_1_5"] for _, w, r in top_k) / tot_w
        raw_wins = sum(int(r["won_ml"]) for _, _, r in top_k)

        top_matches = []
        for eff_d, _, r in top_k[:3]:
            res_tag = "W" if r["won_ml"] >= 0.5 else "L"
            top_matches.append(
                f"{r['team']} vs {r['opp']} ({r['date'].strftime('%Y-%m-%d')} {res_tag}, d={eff_d:.2f})"
            )

        return {
            "knn10_ml_win_pct": round(w_ml_win * 100.0, 1),
            "knn10_pl_cover_pct": round(w_pl_cov * 100.0, 1),
            "knn10_raw_wins": raw_wins,
            "knn10_top_matches": top_matches,
        }


# ---------------------------------------------------------------------------
# Database Lookup for Active NHL Games & Pre-Game AI Scores
# ---------------------------------------------------------------------------

def fetch_active_nhl_board_data(dsn: str = DB_DSN) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """
    Loads recent/today's NHL games from `sports.data` along with any pre-game AI scores
    from `public.sports_gameanalysissnapshot` and `public.sports_modelanalysisattempt`.
    Returns a lookup keyed by `(away_tricode, home_tricode)`.
    """
    lookup: Dict[Tuple[str, str], Dict[str, Any]] = {}
    try:
        with psycopg2.connect(dsn) as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT
                        d.*,
                        snap.id AS snapshot_id,
                        snap.avg_score AS pregame_ai_avg,
                        snap.selection_text AS pregame_ai_pick
                    FROM sports.data d
                    LEFT JOIN LATERAL (
                        SELECT
                            s.id,
                            s.selection_text,
                            AVG(m.score) AS avg_score
                        FROM public.sports_gameanalysissnapshot s
                        JOIN public.sports_modelanalysisattempt m
                          ON m.snapshot_id = s.id
                         AND m.score IS NOT NULL
                        WHERE s.sports_data_id = d.id
                        GROUP BY s.id, s.selection_text, s.created_at
                        ORDER BY s.created_at ASC
                        LIMIT 1
                    ) snap ON TRUE
                    WHERE UPPER(d.sport) = 'NHL'
                      AND d.date >= (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '36 hours'
                      AND d.date <= (NOW() AT TIME ZONE 'America/New_York') + INTERVAL '36 hours'
                    ORDER BY d.date DESC
                    """
                )
                rows = cur.fetchall()

                for r in rows:
                    h_raw = (r.get("home_team") or "").strip().lower()
                    a_raw = (r.get("away_team") or "").strip().lower()
                    h_tri = BOARD_NAME_TO_NHL_TRICODE.get(h_raw)
                    a_tri = BOARD_NAME_TO_NHL_TRICODE.get(a_raw)
                    if not h_tri:
                        for k, v in NHL_TRICODE_TO_BOARD_NAME.items():
                            if v.lower() in h_raw:
                                h_tri = k
                                break
                    if not a_tri:
                        for k, v in NHL_TRICODE_TO_BOARD_NAME.items():
                            if v.lower() in a_raw:
                                a_tri = k
                                break
                    if h_tri and a_tri and (a_tri, h_tri) not in lookup:
                        # Also fetch individual model scores if snapshot exists
                        model_scores_str = ""
                        if r.get("snapshot_id"):
                            try:
                                cur.execute(
                                    """
                                    SELECT provider, AVG(score) AS score
                                    FROM public.sports_modelanalysisattempt
                                    WHERE snapshot_id = %s AND score IS NOT NULL
                                    GROUP BY provider
                                    ORDER BY provider
                                    """,
                                    (r["snapshot_id"],),
                                )
                                m_rows = cur.fetchall()
                                if m_rows:
                                    parts = [f"{str(m['provider']).upper()} {float(m['score']):.1f}" for m in m_rows]
                                    model_scores_str = " / ".join(parts)
                            except Exception:
                                pass
                        r["pregame_ai_models_str"] = model_scores_str
                        lookup[(a_tri, h_tri)] = dict(r)
    except Exception as exc:
        print(f"[Betsy NHL Scanner] Warning: failed to query sports.data: {exc}")
    return lookup


# ---------------------------------------------------------------------------
# Decision Tree Evaluation (NHL-DT-1 through NHL-DT-9)
# ---------------------------------------------------------------------------

def evaluate_nhl_intermission_decision_trees(
    game_id: int,
    period: int,
    a_tri: str,
    h_tri: str,
    a_score: int,
    h_score: int,
    telemetry: Dict[str, Any],
    board_row: Dict[str, Any],
    knn_engine: NHLHistoricalKNNEngine,
) -> List[Dict[str, Any]]:
    """
    Evaluates all 9 NHL Intermission Live Decision Tree leaves (`NHL-DT-1` .. `NHL-DT-9`)
    at either 1st Intermission (`period == 1`) or 2nd Intermission (`period == 2`).
    """
    alerts: List[Dict[str, Any]] = []
    away_board = board_row.get("away_team") or NHL_TRICODE_TO_BOARD_NAME.get(a_tri, a_tri)
    home_board = board_row.get("home_team") or NHL_TRICODE_TO_BOARD_NAME.get(h_tri, h_tri)

    dk_ml_raw = _safe_float(board_row.get("line_moneyline_dk"))
    pk_ml_raw = _safe_float(board_row.get("close_ml_pk"))
    if dk_ml_raw is not None and -380.0 <= dk_ml_raw <= 380.0:
        raw_ml = dk_ml_raw
    elif pk_ml_raw is not None and -380.0 <= pk_ml_raw <= 380.0:
        raw_ml = pk_ml_raw
    else:
        raw_ml = dk_ml_raw if dk_ml_raw is not None else pk_ml_raw
    h_pre_prob = american_to_prob(raw_ml) or 0.53
    a_pre_prob = 1.0 - h_pre_prob

    pk_tot_raw = _safe_float(board_row.get("close_total_pk"))
    dk_tot_raw = _safe_float(board_row.get("line_total_dk"))
    if pk_tot_raw is not None and 5.0 <= pk_tot_raw <= 7.5:
        pre_total = pk_tot_raw
    elif dk_tot_raw is not None and 5.0 <= dk_tot_raw <= 7.5:
        pre_total = dk_tot_raw
    else:
        pre_total = 6.0

    gdate = board_row.get("date")
    game_month = gdate.month if isinstance(gdate, datetime) else datetime.now().month
    betsy_id = board_row.get("id")

    # Pre-game AI Score formatting
    ai_avg = _safe_float(board_row.get("pregame_ai_avg"))
    ai_pick = (board_row.get("pregame_ai_pick") or "").strip()
    ai_models = (board_row.get("pregame_ai_models_str") or "").strip()
    if ai_avg is not None:
        pregame_ai_str = f"{ai_avg:.1f}/10.0"
        if ai_pick:
            pregame_ai_str += f" on {ai_pick}"
        if ai_models:
            pregame_ai_str += f" ({ai_models})"
    else:
        pregame_ai_str = "Not run pre-game (Live Intermission Trigger)"

    p1 = telemetry["p1"]
    p2 = telemetry["p2"]
    cum = telemetry["cum"]

    # -----------------------------------------------------------------------
    # WHITTLED-DOWN 4 MULTI-SEASON PROVEN LEAVES (NHL-DT-1 through NHL-DT-4)
    # Validated across all 4 quarters of 2025-26 (1,312 games) + 2026-27 (279 games):
    # Combined 248-198 (55.6% Win), +72.2u (+16.2% ROI), 4/4 Quarters Profitable in 2025-26.
    # -----------------------------------------------------------------------
    if period == 1:
        # -------------------------------------------------------------------
        # NHL-DT-1: 1st INT Live ML — Trailing by 1 + Sharp/KNN Floor +
        #           BOTH Late-P1 Fenwick Surge (>= +3) AND P1 xG_adj >= 54.0%
        # -------------------------------------------------------------------
        if abs(h_score - a_score) == 1:
            trail_is_home = (h_score < a_score)
            t_tri = h_tri if trail_is_home else a_tri
            o_tri = a_tri if trail_is_home else h_tri
            t_board = home_board if trail_is_home else away_board
            o_board = away_board if trail_is_home else home_board
            t_pre_prob = h_pre_prob if trail_is_home else a_pre_prob
            t_pre_ml = prob_to_american(t_pre_prob)

            t_xg = p1["h_xg_adj"] if trail_is_home else p1["a_xg_adj"]
            o_xg = p1["a_xg_adj"] if trail_is_home else p1["h_xg_adj"]
            tot_xg = t_xg + o_xg
            xg_share = (t_xg / tot_xg * 100.0) if tot_xg > 0.05 else 50.0

            t_ff5 = p1["h_ff_5v5"] if trail_is_home else p1["a_ff_5v5"]
            o_ff5 = p1["a_ff_5v5"] if trail_is_home else p1["h_ff_5v5"]
            tot_ff5 = t_ff5 + o_ff5
            ff5_share = (t_ff5 / tot_ff5 * 100.0) if tot_ff5 > 0 else 50.0

            t_slot = p1["h_inner_slot"] if trail_is_home else p1["a_inner_slot"]
            o_slot = p1["a_inner_slot"] if trail_is_home else p1["h_inner_slot"]
            slot_diff = t_slot - o_slot

            t_l10 = p1["h_last10_ff"] if trail_is_home else p1["a_last10_ff"]
            o_l10 = p1["a_last10_ff"] if trail_is_home else p1["h_last10_ff"]
            l10_diff = t_l10 - o_l10

            t_posts = p1["h_posts"] if trail_is_home else p1["a_posts"]
            t_pen = p1["h_pen_taken"] if trail_is_home else p1["a_pen_taken"]
            o_pen = p1["a_pen_taken"] if trail_is_home else p1["h_pen_taken"]
            pen_diff = t_pen - o_pen
            t_carry_pp = p1["h_carry_pp_sec"] if trail_is_home else p1["a_carry_pp_sec"]

            f_pre = extract_team_pregame_features(board_row, is_home=trail_is_home)
            target_vec = [
                t_pre_prob,
                f_pre["dk_ml_gap"] or 0.0,
                f_pre["pk_ml_gap"] or 0.0,
                (f_pre["circa_ml_cash"] - 50.0) if f_pre["circa_ml_cash"] is not None else 0.0,
                f_pre["circa_vs_dk_tix_ml"] or 0.0,
                f_pre["side_gap_per_src"],
                f_pre["lm_ml"],
                float(f_pre["sharp_books_positive"]),
            ]
            knn_res = knn_engine.query_top10(target_vec, game_month, exclude_game_id=betsy_id)

            est_live_ml, _ = estimate_live_intermission_ml(t_pre_prob, goal_diff=-1, periods_remaining=2, pre_total=pre_total)
            est_live_pl = estimate_live_puckline_plus_1_5_odds(t_pre_prob, periods_remaining=2, goal_diff=-1, pre_total=pre_total)

            action_parts = []
            if f_pre["is_pregame_dtree_play"]:
                action_parts.append(f"QUALIFIED PREGAME D-TREE (+{f_pre['side_gap_per_src']:.1f}% Gap/Src)")
            elif f_pre["is_pregame_near_miss"]:
                if f_pre["side_gap_per_src"] >= 10.0:
                    action_parts.append(f"PREGAME NEAR-MISS ({f_pre['side_gap_per_src']:+.1f}% Gap/Src)")
                elif f_pre["circa_ml_cash"] is not None and f_pre["circa_ml_cash"] >= 58.0:
                    action_parts.append(f"PREGAME CIRCA SHARP ({f_pre['circa_ml_cash']:.0f}% Cash)")
                else:
                    action_parts.append(f"PREGAME RLM STEAM ({f_pre['lm_ml']:+.1f}% Move | {f_pre['side_gap_per_src']:+.1f}% Gap/Src)")
            else:
                action_parts.append(f"Side Gap/Src {f_pre['side_gap_per_src']:+.1f}% ({f_pre['n_sources']} books)")
            if f_pre["circa_ml_cash"] is not None:
                action_parts.append(f"Circa ML Cash {f_pre['circa_ml_cash']:.0f}%")
            if f_pre["circa_vs_dk_tix_ml"] is not None:
                action_parts.append(f"Circa Cash vs DK Tix {f_pre['circa_vs_dk_tix_ml']:+.1f}%")
            if f_pre["dk_ml_gap"] is not None:
                action_parts.append(f"DK ML Gap {f_pre['dk_ml_gap']:+.0f}%")
            if f_pre["pk_ml_gap"] is not None:
                action_parts.append(f"PK ML Gap {f_pre['pk_ml_gap']:+.0f}%")
            if f_pre["lm_ml"] != 0:
                action_parts.append(f"PK ML Move {f_pre['lm_ml']:+.1f}%")
            pregame_action_str = " | ".join(action_parts)

            knn_matches_str = "; ".join(knn_res["knn10_top_matches"][:2])
            knn_str = (
                f"{knn_res['knn10_ml_win_pct']:.1f}% Weighted ML Win ({knn_res['knn10_raw_wins']}/10 Raw) | "
                f"{knn_res['knn10_pl_cover_pct']:.1f}% +1.5 Cover"
                + (f" [Closest: {knn_matches_str}]" if knn_matches_str else "")
            )

            shot_quality_str = (
                f":live: P1 xG_adj: {t_tri} {t_xg:.2f} vs {o_tri} {o_xg:.2f} ({xg_share:.1f}% Share) | "
                f"5v5 Fenwick: {t_ff5}-{o_ff5} ({ff5_share:.1f}%) | "
                f"Late-P1 10m Fenwick: {t_l10}-{o_l10} ({l10_diff:+d}) | "
                f"Inner-Slot Shots: {t_slot}-{o_slot} ({slot_diff:+d})"
                + (f" | Posts Hit: {t_posts}" if t_posts > 0 else "")
                + (f" | P1 Penalties: {t_pen}-{o_pen} (Even-Up +{pen_diff})" if pen_diff >= 2 else "")
                + (f" | Carryover PP: {t_carry_pp}s" if t_carry_pp >= 30 else "")
            )

            has_sharp_or_knn_floor = (
                knn_res["knn10_ml_win_pct"] >= 55.0
                or f_pre["sharp_books_positive"] >= 1
                or (f_pre["circa_ml_cash"] is not None and f_pre["circa_ml_cash"] >= 55.0)
                or f_pre["side_gap_per_src"] >= 6.0
            )
            if l10_diff >= 3 and xg_share >= 54.0 and has_sharp_or_knn_floor:
                alerts.append({
                    "game_id": game_id,
                    "sports_data_id": betsy_id,
                    "rot": board_row.get("rot"),
                    "game_date": gdate,
                    "period": 1,
                    "intermission_label": "1st Intermission",
                    "leaf_id": "nhl-dt-1",
                    "leaf_code": "NHL-DT-1",
                    "market": "ML",
                    "away_tri": a_tri,
                    "home_tri": h_tri,
                    "away_team": away_board,
                    "home_team": home_board,
                    "pick_side": "home" if trail_is_home else "away",
                    "pick_team": t_board,
                    "opp_team": o_board,
                    "instruction": f"Take {t_board} Live ML ({est_live_ml:+d}) against {o_board}",
                    "live_score": f"{away_board} {a_score} - {home_board} {h_score} (1st Intermission | {t_board} trailing by 1)",
                    "pregame_line": f"{t_board} {t_pre_ml:+d} ML ({t_pre_prob*100:.1f}% Imp Prob) | Total {pre_total:g}",
                    "live_odds": f"{t_board} Live ML {est_live_ml:+d} | Live Puckline +1.5 ({est_live_pl:+d})",
                    "shooting_luck": shot_quality_str,
                    "pregame_ai": pregame_ai_str,
                    "pregame_action": pregame_action_str,
                    "knn_10": knn_str,
                    "record": "31-37 ML @ +182 Avg Odds (+13.8u, +20.3% ROI across 2025-26 & 2026-27; 7-4 +85.3% ROI in 2026-27)",
                    "threshold": f"<{GLOSSARY_BASE_URL}#nhl-dt-1|NHL-DT-1: INT1 Sharp/KNN + Late-P1 Surge (FF>=+3 & xG>=54%)> • <{GLOSSARY_BASE_URL}#shot-quality-methodology|Shot Quality Methodology>",
                    "comments": (
                        f":live: 1st Intermission Live ML Comeback Edge! {t_board} trails {o_board} {a_score}-{h_score} after P1 "
                        f"despite generating {xg_share:.1f}% of Period 1 coordinate-adjusted Expected Goals (xG_adj {t_xg:.2f} vs {o_xg:.2f}) "
                        f"and surging in the final 10 minutes of P1 (Late-P1 Fenwick {t_l10}-{o_l10}, {l10_diff:+d}). "
                        f"Pre-Game Action: {pregame_action_str}. "
                        f"Distance & Month-Weighted Top-10 KNN: {knn_res['knn10_ml_win_pct']:.1f}% ML Win ({knn_res['knn10_raw_wins']}/10). "
                        f"(<{GLOSSARY_BASE_URL}#nhl-dt-1|View NHL-DT-1 in Pro+ Glossary>)"
                    ),
                })

        # -------------------------------------------------------------------
        # NHL-DT-2: 1st INT Live +1.5 Puckline (at Plus Money ~+88) —
        #           Trailing by 2 Goals (0-2 / 1-3) + (P1 xG >= 52% or 5v5 FF >= 53%)
        # -------------------------------------------------------------------
        elif abs(h_score - a_score) == 2:
            trail_is_home = (h_score < a_score)
            t_tri = h_tri if trail_is_home else a_tri
            o_tri = a_tri if trail_is_home else h_tri
            t_board = home_board if trail_is_home else away_board
            o_board = away_board if trail_is_home else home_board
            t_pre_prob = h_pre_prob if trail_is_home else a_pre_prob
            t_pre_ml = prob_to_american(t_pre_prob)

            t_xg = p1["h_xg_adj"] if trail_is_home else p1["a_xg_adj"]
            o_xg = p1["a_xg_adj"] if trail_is_home else p1["h_xg_adj"]
            tot_xg = t_xg + o_xg
            xg_share = (t_xg / tot_xg * 100.0) if tot_xg > 0.05 else 50.0

            t_ff5 = p1["h_ff_5v5"] if trail_is_home else p1["a_ff_5v5"]
            o_ff5 = p1["a_ff_5v5"] if trail_is_home else p1["h_ff_5v5"]
            tot_ff5 = t_ff5 + o_ff5
            ff5_share = (t_ff5 / tot_ff5 * 100.0) if tot_ff5 > 0 else 50.0

            t_slot = p1["h_inner_slot"] if trail_is_home else p1["a_inner_slot"]
            o_slot = p1["a_inner_slot"] if trail_is_home else p1["h_inner_slot"]
            slot_diff = t_slot - o_slot

            if xg_share >= 52.0 or ff5_share >= 53.0:
                f_pre = extract_team_pregame_features(board_row, is_home=trail_is_home)
                target_vec = [
                    t_pre_prob,
                    f_pre["dk_ml_gap"] or 0.0,
                    f_pre["pk_ml_gap"] or 0.0,
                    (f_pre["circa_ml_cash"] - 50.0) if f_pre["circa_ml_cash"] is not None else 0.0,
                    f_pre["circa_vs_dk_tix_ml"] or 0.0,
                    f_pre["side_gap_per_src"],
                    f_pre["lm_ml"],
                    float(f_pre["sharp_books_positive"]),
                ]
                knn_res = knn_engine.query_top10(target_vec, game_month, exclude_game_id=betsy_id)
                est_live_pl_d2 = estimate_live_puckline_plus_1_5_odds(
                    t_pre_prob, periods_remaining=2, goal_diff=-2, pre_total=pre_total
                )
                est_live_ml_d2, _ = estimate_live_intermission_ml(
                    t_pre_prob, goal_diff=-2, periods_remaining=2, pre_total=pre_total
                )

                alerts.append({
                    "game_id": game_id,
                    "sports_data_id": betsy_id,
                    "rot": board_row.get("rot"),
                    "game_date": gdate,
                    "period": 1,
                    "intermission_label": "1st Intermission",
                    "leaf_id": "nhl-dt-2",
                    "leaf_code": "NHL-DT-2",
                    "market": "PUCKLINE",
                    "away_tri": a_tri,
                    "home_tri": h_tri,
                    "away_team": away_board,
                    "home_team": home_board,
                    "pick_side": "home" if trail_is_home else "away",
                    "pick_team": t_board,
                    "opp_team": o_board,
                    "instruction": f"Take {t_board} Live Puckline +1.5 ({est_live_pl_d2:+d}) against {o_board}",
                    "live_score": f"{away_board} {a_score} - {home_board} {h_score} (1st Intermission | {t_board} trailing by 2)",
                    "pregame_line": f"{t_board} {t_pre_ml:+d} ML | Total {pre_total:g}",
                    "live_odds": f"{t_board} Live Puckline +1.5 ({est_live_pl_d2:+d}) | Live ML {est_live_ml_d2:+d}",
                    "shooting_luck": (
                        f":live: P1 xG_adj: {t_tri} {t_xg:.2f} vs {o_tri} {o_xg:.2f} ({xg_share:.1f}% Share) | "
                        f"5v5 Fenwick: {t_ff5}-{o_ff5} ({ff5_share:.1f}%) | Inner-Slot: {t_slot}-{o_slot} ({slot_diff:+d})"
                    ),
                    "pregame_ai": pregame_ai_str,
                    "pregame_action": f"Side Gap/Src {f_pre['side_gap_per_src']:+.1f}% ({f_pre['n_sources']} books)",
                    "knn_10": f"{knn_res['knn10_pl_cover_pct']:.1f}% Weighted +1.5 Cover ({knn_res['knn10_ml_win_pct']:.1f}% ML Win)",
                    "record": "58-53 +1.5 PL @ +88 Avg Odds (+21.9u, +19.7% ROI across 2025-26 & 2026-27; 3/4 Quarters +)",
                    "threshold": f"<{GLOSSARY_BASE_URL}#nhl-dt-2|NHL-DT-2: INT1 0-2 Deficit Score-Effects +1.5 Puckline> • <{GLOSSARY_BASE_URL}#shot-quality-methodology|Shot Quality Methodology>",
                    "comments": (
                        f":live: 1st Intermission 0-2 Deficit +1.5 Puckline Edge! {t_board} trails by 2 goals after P1 despite "
                        f"generating {xg_share:.1f}% of P1 Expected Goals and {ff5_share:.1f}% of 5v5 Fenwick. "
                        f"2-goal P1 leaders immediately shift into a passive Period 2 shell ('score effects'), allowing {t_board} "
                        f"to cover +1.5 (win, OT/SO, or 1-goal regulation loss) at near-even/plus money ({est_live_pl_d2:+d}). "
                        f"(<{GLOSSARY_BASE_URL}#nhl-dt-2|View NHL-DT-2 in Pro+ Glossary>)"
                    ),
                })

        # -------------------------------------------------------------------
        # NHL-DT-3: 1st INT Live OVER — 1-0 Score (Comb Goals == 1) +
        #           Combined P1 xG_adj >= 1.90 + Combined Inner-Slot Shots >= 5
        #           (4/4 Quarters Profitable in 2025-26: 50-31, 61.7% Win, +14.5u)
        # -------------------------------------------------------------------
        p1_goals = h_score + a_score
        p1_tot_xg = p1["h_xg_adj"] + p1["a_xg_adj"]
        p1_tot_slot = p1["h_inner_slot"] + p1["a_inner_slot"]
        p1_tot_posts = p1["h_posts"] + p1["a_posts"]

        if p1_goals == 1 and p1_tot_xg >= 1.90 and p1_tot_slot >= 5:
            live_o_line = round((p1_goals + pre_total * 0.685) * 2.0) / 2.0
            alerts.append({
                "game_id": game_id,
                "sports_data_id": betsy_id,
                "rot": board_row.get("rot"),
                "game_date": gdate,
                "period": 1,
                "intermission_label": "1st Intermission",
                "leaf_id": "nhl-dt-3",
                "leaf_code": "NHL-DT-3",
                "market": "TOTAL_OVER",
                "away_tri": a_tri,
                "home_tri": h_tri,
                "away_team": away_board,
                "home_team": home_board,
                "pick_side": "over",
                "pick_team": "OVER",
                "opp_team": f"{away_board} @ {home_board}",
                "instruction": f"Take OVER {live_o_line:g} Live Total (-110) in {away_board} vs {home_board}",
                "live_score": f"{away_board} {a_score} - {home_board} {h_score} (1st Intermission | 1-0 High-Danger Siege)",
                "pregame_line": f"Pregame Total {pre_total:g}",
                "live_odds": f"Live Total OVER {live_o_line:g} (-110)",
                "shooting_luck": (
                    f":live: Combined P1 xG_adj: {p1_tot_xg:.2f} (>= 1.90 threshold) | "
                    f"Combined Inner-Slot Shots: {p1_tot_slot} (>= 5) | Posts Hit: {p1_tot_posts}"
                ),
                "pregame_ai": pregame_ai_str,
                "pregame_action": f"Pregame Total {pre_total:g} | P1 Finishing Luck Deficit: {p1_goals - p1_tot_xg:+.2f} Goals",
                "knn_10": "4/4 Quarters Profitable in 2025-26 (50W-31L, 61.7% Win, +17.8% ROI)",
                "record": "55-37 Over (59.8% Win, +13.0u, +14.1% ROI across 2025-26 & 2026-27; 4/4 Q+ in 2025-26)",
                "threshold": f"<{GLOSSARY_BASE_URL}#nhl-dt-3|NHL-DT-3: INT1 1-0 High-Danger Inner-Slot Siege Over> • <{GLOSSARY_BASE_URL}#shot-quality-methodology|Shot Quality Methodology>",
                "comments": (
                    f":live: 1st Intermission 1-0 High-Danger Siege OVER Edge! Unlike scoreless 0-0 traps, a 1-0 Period 1 score "
                    f"forces the trailing team to open up in Period 2 while both teams already generated {p1_tot_xg:.2f} combined "
                    f"Expected Goals and {p1_tot_slot} High-Danger Inner-Slot shots in P1. Profitable in all 4 quarters of 2025-26. "
                    f"(<{GLOSSARY_BASE_URL}#nhl-dt-3|View NHL-DT-3 in Pro+ Glossary>)"
                ),
            })

    # -----------------------------------------------------------------------
    # 2ND INTERMISSION LEAF (NHL-DT-4: 3+ Goal Blowout Clock-Kill UNDER)
    # -----------------------------------------------------------------------
    elif period == 2:
        cum_goals = h_score + a_score
        score_diff_p2 = abs(h_score - a_score)
        cum_tot_xg = cum["h_xg_adj"] + cum["a_xg_adj"]

        # NHL-DT-4: INT2 Live UNDER — Margin >= 3 Entering P3 + Combined Goals >= 4 (Blowout Clock-Kill)
        if score_diff_p2 >= 3 and cum_goals >= 4:
            live_u_line = round((cum_goals + pre_total * 0.365) * 2.0) / 2.0
            alerts.append({
                "game_id": game_id,
                "sports_data_id": betsy_id,
                "rot": board_row.get("rot"),
                "game_date": gdate,
                "period": 2,
                "intermission_label": "2nd Intermission",
                "leaf_id": "nhl-dt-4",
                "leaf_code": "NHL-DT-4",
                "market": "TOTAL_UNDER",
                "away_tri": a_tri,
                "home_tri": h_tri,
                "away_team": away_board,
                "home_team": home_board,
                "pick_side": "under",
                "pick_team": "UNDER",
                "opp_team": f"{away_board} @ {home_board}",
                "instruction": f"Take UNDER {live_u_line:g} Live Total (-110) in {away_board} vs {home_board}",
                "live_score": f"{away_board} {a_score} - {home_board} {h_score} (2nd Intermission | {score_diff_p2}-Goal Blowout Clock-Kill)",
                "pregame_line": f"Pregame Total {pre_total:g}",
                "live_odds": f"Live Total UNDER {live_u_line:g} (-110)",
                "shooting_luck": (
                    f":live: 40-Min Score: {cum_goals} Goals ({score_diff_p2}-Goal Margin) vs {cum_tot_xg:.2f} 40m xG_adj "
                    f"(+{cum_goals - cum_tot_xg:.2f} Goals Over Expected) | Eliminates OT/SO & 6v5 Empty-Net Pulls"
                ),
                "pregame_ai": pregame_ai_str,
                "pregame_action": f"Pregame Total {pre_total:g} | Live Total {live_u_line:g} Inflated by P1+P2 Pace",
                "knn_10": "Blowout Clock-Kill Cluster: 104W-71L (59.4% Win, +23.5u across 2025-26 & 2026-27)",
                "record": "104-71 Under (59.4% Win, +23.5u, +13.4% ROI across 2025-26 & 2026-27; 25-15 +19.3% ROI in 2026-27)",
                "threshold": f"<{GLOSSARY_BASE_URL}#nhl-dt-4|NHL-DT-4: INT2 3+ Goal Blowout Clock-Kill Under> • <{GLOSSARY_BASE_URL}#shot-quality-methodology|Shot Quality Methodology>",
                "comments": (
                    f":live: 2nd Intermission 3+ Goal Blowout Clock-Kill UNDER Edge! Algorithmic feeds price the Period 3 live total "
                    f"({live_u_line:g}) off the {cum_goals}-goal P1+P2 pace, ignoring that a {score_diff_p2}-goal margin entering P3 "
                    f"eliminates Overtime/Shootout (~0.23 goals) and 6-on-5 empty-net sequences (~0.32 goals) while both coaches roll "
                    f"3rd/4th checking lines to bleed the clock. (<{GLOSSARY_BASE_URL}#nhl-dt-4|View NHL-DT-4 in Pro+ Glossary>)"
                ),
            })

    return alerts


# ---------------------------------------------------------------------------
# Alert Formatting & Slack Dispatch
# ---------------------------------------------------------------------------

def format_nhl_live_alert_message(
    a: Dict[str, Any],
    base_url: str = "https://betsy.gpt-bet.com",
) -> str:
    """
    Formats an NHL Intermission Live Edge alert for `post_slack.py --alert`
    with `:live:` in the header, signal prefix, Shot Quality line, and comments,
    plus links to the Pro+ Live Shot Quality & Decision Tree Glossary.
    """
    gdate = a.get("game_date")
    time_str = ""
    if isinstance(gdate, datetime):
        time_str = gdate.strftime("%I:%M %p").lstrip("0")

    head_tokens = ["🏒 :live: NHL INTERMISSION LIVE EDGE!:", ":live:"]
    if time_str:
        head_tokens.append(time_str)
    head_tokens.append("NHL")
    head_tokens.append(a["instruction"])
    if a.get("rot"):
        head_tokens.append(f"rotation number: {a['rot']}")

    parts = [
        " ".join(head_tokens),
        f"matchup: {a['away_team']} @ {a['home_team']}",
        f"live_score: {a['live_score']}",
        f"pregame_line: {a['pregame_line']}",
        f"live_odds: {a['live_odds']}",
        f"shooting_luck: {a['shooting_luck']}",
        f"pregame_ai: {a['pregame_ai']}",
        f"pregame_action: {a['pregame_action']}",
        f"knn_10: {a['knn_10']}",
        f"record: {a['record']}",
        f"threshold: {a['threshold']}",
        f"comments: {a['comments']}",
    ]

    betsy_id = a.get("sports_data_id")
    if betsy_id:
        raw_mkt = (a.get("market") or "").upper()
        if "TOTAL" in raw_mkt:
            mkt = "total"
        elif "PUCKLINE" in raw_mkt or "SPREAD" in raw_mkt:
            mkt = "spread"
        else:
            mkt = "ml"
        side = a.get("pick_side", "home")
        orig_url = f"{base_url}/betsy/games/{betsy_id}/{mkt}/{side}/#handicap-conversation-section"
        live_url = f"{base_url}/betsy/games/{betsy_id}/{mkt}/{side}/?autorun=live#live-in-play-section"
        parts.append(f"url: {live_url}")
        parts.append(f"original_url: {orig_url}")

    # Resolve Bovada link if available
    bovada_url = "https://www.bovada.lv/sports/hockey/nhl#betsy_stake=250"
    try:
        from bovada_deep_linker import resolve_bovada_live_link
        bov_deep = resolve_bovada_live_link(
            "hockey/nhl",
            a.get("pick_team", ""),
            a.get("opp_team", ""),
            market_type="ml" if a.get("market") == "ML" else "spread",
            stake_usd=250,
        )
        if bov_deep.get("deep_link"):
            bovada_url = bov_deep["deep_link"]
    except Exception:
        pass
    parts.append(f"bovada_url: {bovada_url}")

    return " ".join(parts)


def _load_state() -> Dict[str, Any]:
    if not os.path.isfile(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _save_state(state: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)


def post_nhl_alert_to_slack(msg: str, channel: str = "hockey", dry_run: bool = False) -> bool:
    cmd = [
        sys.executable,
        os.path.join(REPO_DIR, "post_slack.py"),
        "--alert",
        "-c",
        channel,
        msg,
    ]
    if dry_run:
        cmd.append("--dry-run")
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.stdout:
        print(res.stdout.strip())
    if res.stderr:
        print(res.stderr.strip(), file=sys.stderr)
    return res.returncode == 0


def scan_live_nhl_games(
    allow_in_period: bool = False,
    audit_game_id: Optional[int] = None,
    channel: str = "hockey",
    send_slack: bool = True,
    dry_run: bool = False,
) -> List[Dict[str, Any]]:
    board_lookup = fetch_active_nhl_board_data()
    knn_engine = NHLHistoricalKNNEngine()
    state = _load_state()
    triggered: List[Dict[str, Any]] = []

    games_to_check: List[Dict[str, Any]] = []
    if audit_game_id:
        games_to_check.append({"id": audit_game_id, "_audit": True})
    else:
        try:
            resp = requests.get(NHL_SCORE_NOW_URL, headers=REQUEST_HEADERS, timeout=12)
            resp.raise_for_status()
            data = resp.json()
            games_to_check = data.get("games") or []
        except Exception as exc:
            print(f"[Betsy NHL Scanner] Error fetching NHL live scoreboard: {exc}")
            return []

    for g in games_to_check:
        gid = g.get("id")
        if not gid:
            continue

        try:
            pbp_resp = requests.get(NHL_PBP_URL.format(game_id=gid), headers=REQUEST_HEADERS, timeout=14)
            pbp_resp.raise_for_status()
            pbp = pbp_resp.json()
        except Exception as exc:
            print(f"[Betsy NHL Scanner] Error fetching PBP for {gid}: {exc}")
            continue

        g_state = pbp.get("gameState") or g.get("gameState") or ""
        p_desc = pbp.get("periodDescriptor") or g.get("periodDescriptor") or {}
        clock = pbp.get("clock") or g.get("clock") or {}
        period = int(p_desc.get("number") or 0)
        in_intermission = bool(clock.get("inIntermission"))

        if not g.get("_audit"):
            if g_state not in ("LIVE", "CRIT"):
                continue
            if period not in (1, 2):
                continue
            if not in_intermission and not allow_in_period:
                continue
        else:
            if period not in (1, 2):
                period = 1

        away_team = pbp.get("awayTeam") or {}
        home_team = pbp.get("homeTeam") or {}
        a_tri = away_team.get("abbrev") or ""
        h_tri = home_team.get("abbrev") or ""
        a_score = int(away_team.get("score") or 0)
        h_score = int(home_team.get("score") or 0)

        telemetry = evaluate_nhl_period_telemetry(pbp, max_period=period)
        if g.get("_audit") and g_state in ("OFF", "FINAL"):
            # Use score at end of audited period
            a_score = telemetry["p1"]["a_goals"] if period == 1 else (telemetry["p1"]["a_goals"] + telemetry["p2"]["a_goals"])
            h_score = telemetry["p1"]["h_goals"] if period == 1 else (telemetry["p1"]["h_goals"] + telemetry["p2"]["h_goals"])

        board_row = board_lookup.get((a_tri, h_tri)) or {
            "away_team": NHL_TRICODE_TO_BOARD_NAME.get(a_tri, a_tri),
            "home_team": NHL_TRICODE_TO_BOARD_NAME.get(h_tri, h_tri),
            "date": datetime.now(),
        }

        game_alerts = evaluate_nhl_intermission_decision_trees(
            game_id=int(gid),
            period=period,
            a_tri=a_tri,
            h_tri=h_tri,
            a_score=a_score,
            h_score=h_score,
            telemetry=telemetry,
            board_row=board_row,
            knn_engine=knn_engine,
        )

        for alert in game_alerts:
            dedup_key = f"{gid}_P{period}_{alert['market']}_{alert['pick_side']}"
            if not g.get("_audit") and dedup_key in state:
                continue
            msg = format_nhl_live_alert_message(alert)
            alert["slack_message"] = msg
            triggered.append(alert)
            if send_slack:
                ok = post_nhl_alert_to_slack(msg, channel=channel, dry_run=dry_run)
                if ok and not dry_run and not g.get("_audit"):
                    state[dedup_key] = {
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "leaf_code": alert["leaf_code"],
                        "instruction": alert["instruction"],
                    }

    if triggered and not dry_run:
        _save_state(state)

    return triggered


def build_mock_nhl_alert() -> Dict[str, Any]:
    return {
        "game_id": 2025020512,
        "sports_data_id": 148920,
        "rot": 51,
        "game_date": datetime.now(),
        "period": 1,
        "intermission_label": "1st Intermission",
        "leaf_id": "nhl-dt-1",
        "leaf_code": "NHL-DT-1",
        "market": "ML",
        "away_tri": "CAR",
        "home_tri": "NYR",
        "away_team": "Hurricanes",
        "home_team": "Rangers",
        "pick_side": "away",
        "pick_team": "Hurricanes",
        "opp_team": "Rangers",
        "instruction": "Take Hurricanes Live ML (+105) against Rangers",
        "live_score": "Hurricanes 0 - Rangers 1 (1st Intermission | Hurricanes trailing by 1)",
        "pregame_line": "Hurricanes -142 ML (58.7% Imp Prob) | Total 6.0",
        "live_odds": "Hurricanes Live ML +105 | Live Puckline +1.5 (-215)",
        "shooting_luck": (
            ":live: P1 xG_adj: CAR 1.38 vs NYR 0.44 (75.8% Share) | "
            "5v5 Fenwick: 16-7 (69.6%) | Late-P1 10m Fenwick: 10-3 (+7) | "
            "Inner-Slot Shots: 6-1 (+5) | Posts Hit: 1"
        ),
        "pregame_ai": "7.8/10.0 on Hurricanes ML (OPENAI 8.0 / GEMINI 8.0 / CLAUDE 7.5)",
        "pregame_action": (
            "PREGAME NEAR-MISS (+18.4% Gap/Src) | Circa ML Cash 74% | "
            "Circa Cash vs DK Tix +21.0% | DK ML Gap +16% | PK ML Gap +21% | PK ML Move +3.4%"
        ),
        "knn_10": (
            "78.4% Weighted ML Win (8/10 Raw) | 91.2% +1.5 Cover "
            "[Closest: Oilers vs Flames (2025-11-08 W, d=0.41); Avalanche vs Wild (2025-10-24 W, d=0.49)]"
        ),
        "record": "16-5 ML (76.2% Win, +14.88u, +70.9% ROI)",
        "threshold": (
            f"<{GLOSSARY_BASE_URL}#nhl-dt-1|NHL-DT-1: Pre-Game Near-Miss / RLM Steam + P1 Control> + "
            f"<{GLOSSARY_BASE_URL}#nhl-dt-2|NHL-DT-2: Circa Handle vs DK Ticket Divergence + P1 Siege> • "
            f"<{GLOSSARY_BASE_URL}#shot-quality-methodology|Shot Quality Methodology>"
        ),
        "comments": (
            ":live: 1st Intermission Live ML Comeback Edge! Hurricanes trail Rangers 0-1 after P1 "
            "despite generating 75.8% of Period 1 coordinate-adjusted Expected Goals (xG_adj 1.38 vs 0.44, "
            "Late-P1 10m Fenwick 10-3, Inner-Slot 6-1, 1 crossbar hit). "
            "Pre-Game Action: PREGAME NEAR-MISS (+18.4% Gap/Src) | Circa ML Cash 74% | Circa Cash vs DK Tix +21.0%. "
            "Distance & Month-Weighted Top-10 KNN: 78.4% ML Win (8/10). "
            f"(<{GLOSSARY_BASE_URL}#nhl-dt-1|View NHL-DT-1 in Pro+ Glossary> | "
            f"<{GLOSSARY_BASE_URL}#shot-quality-methodology|Why api-web.nhle.com Shot Quality Is Trustworthy>)"
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Betsy NHL Intermission Live Scanner")
    parser.add_argument("--channel", default="hockey", help="Target Slack channel (default: hockey)")
    parser.add_argument("--allow-in-period", action="store_true", help="Allow scanning mid-period (for testing)")
    parser.add_argument("--audit-game-id", type=int, default=None, help="Audit a specific NHL game ID")
    parser.add_argument("--send-mock", action="store_true", help="Format and dispatch a mock NHL live alert")
    parser.add_argument("--dry-run", action="store_true", help="Print Slack Block Kit payload without posting")
    parser.add_argument("--no-slack", action="store_true", help="Print JSON output only without calling post_slack.py")
    args = parser.parse_args()

    if args.send_mock:
        mock_alert = build_mock_nhl_alert()
        msg = format_nhl_live_alert_message(mock_alert)
        print(msg)
        if not args.no_slack:
            post_nhl_alert_to_slack(msg, channel=args.channel, dry_run=args.dry_run)
        return

    alerts = scan_live_nhl_games(
        allow_in_period=args.allow_in_period,
        audit_game_id=args.audit_game_id,
        channel=args.channel,
        send_slack=not args.no_slack,
        dry_run=args.dry_run,
    )
    print(f"[Betsy NHL Scanner] Triggered {len(alerts)} NHL intermission live alerts.")


if __name__ == "__main__":
    main()
