#!/usr/bin/env python3
"""
Real-time Game & Player Prop Telemetry Engine (`django/sports/live_telemetry.py`).

Provides:
1. `build_game_live_telemetry(game_row, market=None, pick=None, force_refresh=False)`:
   - Exact time remaining in the game (fed from Covers `live_clock` + real-time ESPN Scoreboard clock).
   - "On-Pace For" total & score projections (Covers `trending_to` / `trending_total` + clock-based linear & blended pace).
   - Fresh live betting lines (Spread, Total, Moneyline + juice) fetched from free public feeds:
     1) Bovada public v2 live/coupon JSON API,
     2) ESPN Scoreboard / Summary `pickcenter` / `odds` API (DraftKings / ESPN BET),
     3) `sports.data` cached live odds (`live_spread`, `live_total`, `live_moneyline`).

2. `build_prop_live_telemetry(pick, game_row=None, force_refresh=False)`:
   - Parses single or multi-leg player prop targets (`player_name`, `stat_type`, `direction`, `line_value`).
   - Pulls exact live/final player stats and live minutes/TOI played from ESPN's live `summary` boxscore.
   - Pulls player's season average minutes/TOI & stat averages from ESPN's athlete `overview` API.
   - Computes goal progress meter metrics and calibrated live Win Probability % based on:
     a) Current accumulated stat vs. prop goal,
     b) Remaining game time (`live_clock`), and
     c) Minutes played so far vs. player's season average minutes (plus blowout risk adjustment).
"""

from __future__ import annotations

import math
import re
import sys
import threading
import time
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_CACHE_LOCK = threading.Lock()
_SCOREBOARD_CACHE: Dict[str, Dict[str, Any]] = {}
_SUMMARY_CACHE: Dict[str, Dict[str, Any]] = {}
_ATHLETE_CACHE: Dict[str, Dict[str, Any]] = {}
_BOVADA_CACHE: Dict[str, Dict[str, Any]] = {}
_GAME_TELEMETRY_CACHE: Dict[str, Dict[str, Any]] = {}
_PROP_TELEMETRY_CACHE: Dict[str, Dict[str, Any]] = {}

LIVE_TTL_SECONDS = 20.0
FINAL_SUMMARY_TTL_SECONDS = 600.0
ATHLETE_TTL_SECONDS = 1800.0

ESPN_SPORT_PATHS: Dict[str, str] = {
    "NBA": "basketball/nba",
    "WNBA": "basketball/wnba",
    "CBB": "basketball/mens-college-basketball",
    "NCAAB": "basketball/mens-college-basketball",
    "NCAAM": "basketball/mens-college-basketball",
    "NHL": "hockey/nhl",
    "NFL": "football/nfl",
    "CFB": "football/college-football",
    "NCAAF": "football/college-football",
    "NCAAFB": "football/college-football",
    "MLB": "baseball/mlb",
}

BOVADA_SPORT_PATHS: Dict[str, str] = {
    "NFL": "football/nfl",
    "CFB": "football/college-football",
    "NCAAF": "football/college-football",
    "NBA": "basketball/nba",
    "CBB": "basketball/college-basketball",
    "NCAAB": "basketball/college-basketball",
    "WNBA": "basketball/wnba",
    "MLB": "baseball/mlb",
    "NHL": "hockey/nhl",
    "TEN": "tennis",
    "TENNIS": "tennis",
    "SOC": "soccer",
    "UFC": "ufc-mma",
}

SPORT_REGULATION_SPECS: Dict[str, Dict[str, Any]] = {
    "NBA": {"periods": 4, "period_min": 12.0, "ot_min": 5.0, "total_min": 48.0, "unit": "min"},
    "WNBA": {"periods": 4, "period_min": 10.0, "ot_min": 5.0, "total_min": 40.0, "unit": "min"},
    "CBB": {"periods": 2, "period_min": 20.0, "ot_min": 5.0, "total_min": 40.0, "unit": "min"},
    "NFL": {"periods": 4, "period_min": 15.0, "ot_min": 10.0, "total_min": 60.0, "unit": "min"},
    "CFB": {"periods": 4, "period_min": 15.0, "ot_min": 10.0, "total_min": 60.0, "unit": "min"},
    "NHL": {"periods": 3, "period_min": 20.0, "ot_min": 5.0, "total_min": 60.0, "unit": "min"},
    "SOC": {"periods": 2, "period_min": 45.0, "ot_min": 15.0, "total_min": 90.0, "unit": "min"},
    "MLB": {"periods": 9, "period_min": 1.0, "ot_min": 1.0, "total_min": 9.0, "unit": "inn"},
}

STAT_LABELS: Dict[str, str] = {
    "points": "Points",
    "rebounds": "Rebounds",
    "assists": "Assists",
    "threes": "3-Pointers Made",
    "pts_reb_ast": "Pts + Reb + Ast",
    "pts_reb": "Pts + Reb",
    "pts_ast": "Pts + Ast",
    "reb_ast": "Reb + Ast",
    "steals": "Steals",
    "blocks": "Blocks",
    "stl_blk": "Steals + Blocks",
    "turnovers": "Turnovers",
    "double_double": "Double-Double",
    "triple_double": "Triple-Double",
    "shots": "Shots on Goal",
    "goals": "Goals",
    "saves": "Goalie Saves",
    "blocked_shots": "Blocked Shots",
    "pp_points": "Power Play Pts",
    "passing_yards": "Passing Yards",
    "pass_completions": "Completions",
    "pass_attempts": "Pass Attempts",
    "pass_tds": "Pass TDs",
    "interceptions": "Interceptions",
    "rushing_yards": "Rushing Yards",
    "rush_attempts": "Rush Attempts",
    "receiving_yards": "Receiving Yards",
    "receptions": "Receptions",
    "rush_rec_yards": "Rush + Rec Yards",
    "touchdowns": "Touchdowns",
    "longest_rec": "Longest Reception",
    "longest_rush": "Longest Rush",
    "kicking_points": "Kicking Points",
    "fg_made": "FG Made",
    "pitcher_strikeouts": "Pitcher Ks",
    "batter_strikeouts": "Batter Ks",
    "strikeouts": "Strikeouts",
    "pitching_outs": "Outs Recorded",
    "hits": "Hits",
    "runs": "Runs",
    "rbis": "RBIs",
    "hits_runs_rbi": "Hits + Runs + RBIs",
    "home_runs": "Home Runs",
    "total_bases": "Total Bases",
    "stolen_bases": "Stolen Bases",
    "earned_runs": "Earned Runs",
    "hits_allowed": "Hits Allowed",
    "pitcher_walks": "Walks Allowed",
    "batter_walks": "Walks",
}

NON_REVERSIBLE_STATS = {
    "points", "rebounds", "assists", "threes", "pts_reb_ast", "pts_reb", "pts_ast", "reb_ast",
    "steals", "blocks", "stl_blk", "turnovers", "double_double", "triple_double",
    "shots", "goals", "saves", "blocked_shots", "pp_points",
    "pass_completions", "pass_attempts", "pass_tds", "interceptions",
    "rush_attempts", "receptions", "touchdowns", "fg_made", "kicking_points",
    "pitcher_strikeouts", "batter_strikeouts", "strikeouts", "pitching_outs",
    "hits", "runs", "rbis", "hits_runs_rbi", "home_runs", "total_bases",
    "stolen_bases", "earned_runs", "hits_allowed", "pitcher_walks", "batter_walks",
}

DISCRETE_POISSON_STATS = {
    "threes", "rebounds", "assists", "steals", "blocks", "stl_blk", "turnovers",
    "shots", "goals", "blocked_shots", "pp_points",
    "pass_tds", "interceptions", "receptions", "touchdowns", "fg_made",
    "pitcher_strikeouts", "batter_strikeouts", "strikeouts",
    "hits", "runs", "rbis", "hits_runs_rbi", "home_runs", "total_bases",
    "stolen_bases", "earned_runs", "hits_allowed", "pitcher_walks", "batter_walks",
}


def _safe_float(val: Any) -> Optional[float]:
    if val in (None, ""):
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    if val in (None, ""):
        return None
    if isinstance(val, str) and val.strip().upper() == "EVEN":
        return 100
    try:
        return int(round(float(val)))
    except (ValueError, TypeError):
        return None


def _fmt_num(val: Optional[float]) -> str:
    if val is None:
        return "-"
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:.1f}".rstrip("0").rstrip(".")


def _fmt_spread(val: Optional[float]) -> str:
    if val is None:
        return "-"
    if abs(val) < 1e-6:
        return "PK"
    s = _fmt_num(abs(val))
    return f"+{s}" if val > 0 else f"-{s}"


def _fmt_am(val: Optional[int]) -> str:
    if val is None:
        return ""
    return f"+{val}" if val > 0 else str(val)


def _fmt_mmss(minutes_val: float) -> str:
    total_sec = max(0, int(round(minutes_val * 60.0)))
    mm = total_sec // 60
    ss = total_sec % 60
    return f"{mm}:{ss:02d}"


def _normalize_sport(sport: Any) -> str:
    s = str(sport or "").strip().upper()
    aliases = {
        "NCAAB": "CBB",
        "NCAAM": "CBB",
        "NCAAF": "CFB",
        "NCAAFB": "CFB",
        "BASKETBALL": "NBA",
        "HOCKEY": "NHL",
        "BASEBALL": "MLB",
        "TENNIS": "TEN",
        "ATP": "TEN",
        "WTA": "TEN",
        "SOCCER": "SOC",
        "MMA": "UFC",
    }
    return aliases.get(s, s)


def _strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _clean_team(name: str) -> str:
    s = _strip_accents(str(name or "")).lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\b(st)\b", "state", s)
    return re.sub(r"\s+", " ", s).strip()


def _clean_person(name: str) -> str:
    s = _strip_accents(str(name or "")).lower()
    s = re.sub(r"\b(jr|sr|ii|iii|iv)\b\.?", "", s)
    s = re.sub(r"[^a-z0-9\s]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _team_match_score(a: str, b: str) -> int:
    ca, cb = _clean_team(a), _clean_team(b)
    if not ca or not cb:
        return 0
    if ca == cb:
        return 100
    # Common city/abbrev aliases
    alias_groups = [
        {"la lakers", "los angeles lakers", "lakers", "lal"},
        {"la clippers", "los angeles clippers", "clippers", "lac"},
        {"ny knicks", "new york knicks", "knicks", "nyk"},
        {"brooklyn nets", "nets", "bkn", "bk"},
        {"golden state warriors", "warriors", "gsw"},
        {"oklahoma city thunder", "thunder", "okc"},
        {"new orleans pelicans", "pelicans", "nop", "no"},
        {"phoenix suns", "suns", "phx", "pho"},
        {"san antonio spurs", "spurs", "sas"},
        {"ny rangers", "new york rangers", "rangers"},
        {"ny islanders", "new york islanders", "islanders"},
        {"nj devils", "new jersey devils", "devils"},
        {"tb lightning", "tampa bay lightning", "lightning", "tampa bay"},
        {"vegas golden knights", "golden knights", "vegas", "vgk"},
        {"st louis blues", "state louis blues", "blues", "st louis"},
        {"utah hockey club", "utah mammoth", "utah"},
        {"ny yankees", "new york yankees", "yankees", "nyy"},
        {"ny mets", "new york mets", "mets", "nym"},
        {"la dodgers", "los angeles dodgers", "dodgers", "lad"},
        {"la angels", "los angeles angels", "angels", "laa"},
        {"chi cubs", "chicago cubs", "cubs", "chc"},
        {"chi white sox", "chicago white sox", "white sox", "chw", "cws"},
        {"sf giants", "san francisco giants", "giants", "sf", "sfo"},
        {"sd padres", "san diego padres", "padres", "sd"},
        {"tb rays", "tampa bay rays", "rays", "tb"},
        {"kc royals", "kansas city royals", "royals", "kc"},
        {"stl cardinals", "st louis cardinals", "state louis cardinals", "cardinals", "stl"},
        {"pit pirates", "pittsburgh pirates", "pirates", "pit"},
        {"cin reds", "cincinnati reds", "reds", "cin"},
        {"tor blue jays", "toronto blue jays", "blue jays", "tor"},
    ]
    for grp in alias_groups:
        if ca in grp and cb in grp:
            return 96
    try:
        from thefuzz import fuzz
        # Guard against LA Lakers matching LA Clippers or NY Knicks matching NY Nets
        conflict_pairs = [
            ("lakers", "clippers"),
            ("knicks", "nets"),
            ("rangers", "islanders"),
            ("yankees", "mets"),
            ("dodgers", "angels"),
            ("cubs", "white sox"),
            ("giants", "jets"),
            ("rams", "chargers"),
        ]
        for x, y in conflict_pairs:
            if (x in ca and y in cb) or (y in ca and x in cb):
                return 20
        if ca in cb or cb in ca:
            if len(min(ca, cb, key=len)) >= 4:
                return 90
        return int(fuzz.token_set_ratio(ca, cb))
    except Exception:
        ta, tb = set(ca.split()), set(cb.split())
        if ta and tb and (ta <= tb or tb <= ta):
            return 88
        return 0


def _coerce_game_date_str(raw_dt: Any) -> Optional[str]:
    if raw_dt is None:
        return None
    if isinstance(raw_dt, datetime):
        return raw_dt.strftime("%Y%m%d")
    if isinstance(raw_dt, date):
        return raw_dt.strftime("%Y%m%d")
    s = str(raw_dt).strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(1)}{m.group(2)}{m.group(3)}"
    return None


def _parse_clock_mmss_str(clock_str: str) -> Optional[float]:
    m = re.search(r"(\d{1,2}):(\d{2})(?:\.(\d+))?", clock_str or "")
    if m:
        mins = int(m.group(1))
        secs = int(m.group(2))
        return mins + secs / 60.0
    m_sec = re.match(r"^\s*(\d+(?:\.\d+)?)\s*s?\s*$", clock_str or "")
    if m_sec:
        val = float(m_sec.group(1))
        if val <= 60.0:
            return val / 60.0
    return None


def parse_game_time_remaining(
    sport: str,
    live_clock: Optional[str] = None,
    status: Optional[str] = None,
    period: Optional[int] = None,
    display_clock: Optional[str] = None,
    is_final: bool = False,
) -> Dict[str, Any]:
    """
    Computes exact elapsed & remaining game time from Covers `live_clock` and/or ESPN `(period, display_clock)`.
    """
    sp = _normalize_sport(sport)
    spec = SPORT_REGULATION_SPECS.get(sp, {"periods": 4, "period_min": 12.0, "ot_min": 5.0, "total_min": 48.0, "unit": "min"})
    total_reg = float(spec["total_min"])
    n_periods = int(spec["periods"])
    p_len = float(spec["period_min"])
    ot_len = float(spec["ot_min"])
    unit = spec["unit"]

    st_low = str(status or "").strip().lower()
    clk = str(live_clock or "").strip()

    if is_final or st_low in ("finished", "closed", "final", "post", "complete", "completed") or clk.lower().startswith("final"):
        return {
            "state": "final",
            "clock_display": "Final",
            "time_left_display": "0:00 left (Final)" if unit == "min" else "Final (0 inn left)",
            "minutes_elapsed": total_reg,
            "minutes_remaining": 0.0,
            "total_reg_minutes": total_reg,
            "pct_elapsed": 100.0,
            "pct_remaining": 0.0,
            "is_halftime": False,
            "is_overtime": "ot" in clk.lower(),
            "unit": unit,
        }

    is_in_prog = st_low in ("inprogress", "in_progress", "halftime", "live", "in") or bool(clk)
    if not is_in_prog and not period:
        full_lbl = f"{int(total_reg)}:00 left (Pre-Game)" if unit == "min" else "9.0 inn left (Pre-Game)"
        return {
            "state": "pre",
            "clock_display": "Pre-Game",
            "time_left_display": full_lbl,
            "minutes_elapsed": 0.0,
            "minutes_remaining": total_reg,
            "total_reg_minutes": total_reg,
            "pct_elapsed": 0.0,
            "pct_remaining": 100.0,
            "is_halftime": False,
            "is_overtime": False,
            "unit": unit,
        }

    # Baseball inning handling
    if sp == "MLB":
        inn_num = period or 1
        is_bottom = False
        is_mid_end = False
        low_c = (clk or str(display_clock or "")).lower()
        m_inn = re.search(r"(\d+)", low_c)
        if m_inn:
            inn_num = int(m_inn.group(1))
        if "bot" in low_c:
            is_bottom = True
        elif "mid" in low_c:
            is_bottom = True
            is_mid_end = True
        elif "end" in low_c:
            is_mid_end = True
            inn_num += 1
        elapsed_inn = max(0.0, (inn_num - 1) + (0.5 if is_bottom else 0.25 if not is_mid_end else 0.0))
        rem_inn = max(0.5 if inn_num >= 9 else 0.0, 9.0 - elapsed_inn)
        pct_el = min(98.0, round(elapsed_inn / 9.0 * 100.0, 1))
        disp = clk or (f"Inning {period}" if period else "In Progress")
        return {
            "state": "live",
            "clock_display": disp,
            "time_left_display": f"~{rem_inn:.1f} inn left",
            "minutes_elapsed": round(elapsed_inn, 2),
            "minutes_remaining": round(rem_inn, 2),
            "total_reg_minutes": 9.0,
            "pct_elapsed": pct_el,
            "pct_remaining": round(100.0 - pct_el, 1),
            "is_halftime": False,
            "is_overtime": inn_num > 9,
            "unit": "inn",
        }

    # Soccer minute handling
    if sp == "SOC":
        low_c = (clk or str(display_clock or "")).lower()
        if "ht" in low_c or "half" in low_c:
            return {
                "state": "live",
                "clock_display": "Halftime",
                "time_left_display": "45:00 left in reg",
                "minutes_elapsed": 45.0,
                "minutes_remaining": 45.0,
                "total_reg_minutes": 90.0,
                "pct_elapsed": 50.0,
                "pct_remaining": 50.0,
                "is_halftime": True,
                "is_overtime": False,
                "unit": "min",
            }
        m_min = re.search(r"(\d{1,3})", low_c)
        el_m = float(m_min.group(1)) if m_min else 45.0
        rem_m = max(1.0, 90.0 - el_m)
        pct_el = min(98.0, round(el_m / 90.0 * 100.0, 1))
        return {
            "state": "live",
            "clock_display": clk or f"{int(el_m)}'",
            "time_left_display": f"~{int(round(rem_m))} min left",
            "minutes_elapsed": round(el_m, 2),
            "minutes_remaining": round(rem_m, 2),
            "total_reg_minutes": 90.0,
            "pct_elapsed": pct_el,
            "pct_remaining": round(100.0 - pct_el, 1),
            "is_halftime": False,
            "is_overtime": el_m > 90,
            "unit": "min",
        }

    # Timed period sports: NBA, WNBA, CBB, NHL, NFL, CFB
    low_c = clk.lower()
    if st_low == "halftime" or "halftime" in low_c or low_c in ("ht", "half"):
        half_el = total_reg / 2.0
        return {
            "state": "live",
            "clock_display": "Halftime",
            "time_left_display": f"{_fmt_mmss(half_el)} left in reg (Halftime)",
            "minutes_elapsed": half_el,
            "minutes_remaining": half_el,
            "total_reg_minutes": total_reg,
            "pct_elapsed": 50.0,
            "pct_remaining": 50.0,
            "is_halftime": True,
            "is_overtime": False,
            "unit": "min",
        }

    # Prefer structured ESPN (period, display_clock) if present, else parse Covers `live_clock`
    p_num: Optional[int] = period if (period and period > 0) else None
    p_rem_min: Optional[float] = _parse_clock_mmss_str(display_clock) if display_clock else None
    is_ot = False

    if p_num is None or p_rem_min is None:
        # Parse Covers live_clock e.g. '2nd • 02:26', '4th • 08:21', 'OT • 03:10', '2OT • 01:15', 'End of 1st', '1st Int'
        if re.search(r"\b(\d*)ot\b", low_c):
            is_ot = True
            m_ot = re.search(r"\b(\d+)ot\b", low_c)
            ot_idx = int(m_ot.group(1)) if m_ot else 1
            p_num = n_periods + ot_idx
        else:
            m_p = re.search(r"\b([1-4])(?:st|nd|rd|th)\b", low_c)
            if m_p:
                p_num = int(m_p.group(1))
        if "end" in low_c or "int" in low_c:
            p_rem_min = 0.0
        else:
            parsed_mmss = _parse_clock_mmss_str(clk)
            if parsed_mmss is not None:
                p_rem_min = parsed_mmss

    if p_num is not None and p_num > n_periods:
        is_ot = True

    if p_num is None:
        p_num = 1
    if p_rem_min is None:
        p_rem_min = p_len / 2.0

    if is_ot:
        ot_num = max(1, p_num - n_periods)
        p_rem_clamped = max(0.0, min(ot_len, p_rem_min))
        elapsed = total_reg + (ot_num - 1) * ot_len + (ot_len - p_rem_clamped)
        rem_total = p_rem_clamped
        ot_lbl = "OT" if ot_num == 1 else f"{ot_num}OT"
        c_disp = clk or f"{ot_lbl} • {_fmt_mmss(p_rem_clamped)}"
        t_left_disp = f"{_fmt_mmss(rem_total)} left in {ot_lbl}"
        pct_el = 96.0
    else:
        p_clamped = max(1, min(n_periods, p_num))
        p_rem_clamped = max(0.0, min(p_len, p_rem_min))
        elapsed = (p_clamped - 1) * p_len + (p_len - p_rem_clamped)
        rem_total = max(0.0, (n_periods - p_clamped) * p_len + p_rem_clamped)
        pct_el = max(0.0, min(99.5, round((elapsed / total_reg) * 100.0, 1)))
        ord_map = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th"}
        p_lbl = f"{ord_map.get(p_clamped, str(p_clamped))} Half" if sp == "CBB" else ord_map.get(p_clamped, f"P{p_clamped}")
        c_disp = clk if clk else f"{p_lbl} • {_fmt_mmss(p_rem_clamped)}"
        if sp == "NHL" and ("int" in low_c or (p_rem_clamped == 0.0 and p_clamped < 3)):
            t_left_disp = f"{_fmt_mmss(rem_total)} left in reg (Intermission)"
        elif sp in ("NBA", "WNBA", "NFL", "CFB") and p_clamped == 2 and p_rem_clamped == 0.0:
            c_disp = "Halftime"
            t_left_disp = f"{_fmt_mmss(rem_total)} left in reg (Halftime)"
        else:
            t_left_disp = f"{_fmt_mmss(rem_total)} left in reg"

    return {
        "state": "live",
        "clock_display": c_disp,
        "time_left_display": t_left_disp,
        "minutes_elapsed": round(elapsed, 2),
        "minutes_remaining": round(rem_total, 2),
        "total_reg_minutes": total_reg,
        "pct_elapsed": pct_el,
        "pct_remaining": round(max(0.0, 100.0 - pct_el), 1),
        "is_halftime": c_disp.lower() == "halftime",
        "is_overtime": is_ot,
        "unit": "min",
    }


def _fetch_espn_scoreboard(sport: str, yyyymmdd: Optional[str] = None, force_refresh: bool = False) -> List[Dict[str, Any]]:
    sp = _normalize_sport(sport)
    espn_path = ESPN_SPORT_PATHS.get(sp)
    if not espn_path:
        return []
    cache_key = f"{espn_path}:{yyyymmdd or 'today'}"
    now = time.time()
    with _CACHE_LOCK:
        cached = _SCOREBOARD_CACHE.get(cache_key)
        if not force_refresh and cached and (now - cached["ts"]) <= LIVE_TTL_SECONDS:
            return cached["events"]

    params: Dict[str, Any] = {"limit": 200}
    if sp == "CBB":
        params["groups"] = "50"
    elif sp == "CFB":
        params["groups"] = "80"
    if yyyymmdd:
        params["dates"] = yyyymmdd

    events: List[Dict[str, Any]] = []
    try:
        resp = requests.get(
            f"https://site.api.espn.com/apis/site/v2/sports/{espn_path}/scoreboard",
            params=params,
            timeout=4.5,
        )
        if resp.status_code == 200:
            events = resp.json().get("events") or []
    except Exception:
        events = []

    with _CACHE_LOCK:
        _SCOREBOARD_CACHE[cache_key] = {"ts": now, "events": events}
    return events


def _match_espn_event(
    sport: str,
    home_team: str,
    away_team: str,
    game_date: Any = None,
    force_refresh: bool = False,
) -> Optional[Dict[str, Any]]:
    yyyymmdd = _coerce_game_date_str(game_date)
    # Try date-specific scoreboard first if not today, else default scoreboard first
    today_str = datetime.now().strftime("%Y%m%d")
    date_keys = [None, yyyymmdd] if (not yyyymmdd or yyyymmdd == today_str) else [yyyymmdd, None]
    seen_keys = set()

    best_ev = None
    best_score = 0
    best_inverted = False

    for dk in date_keys:
        if dk in seen_keys:
            continue
        seen_keys.add(dk)
        events = _fetch_espn_scoreboard(sport, yyyymmdd=dk, force_refresh=force_refresh)
        for ev in events:
            comp = (ev.get("competitions") or [{}])[0]
            competitors = comp.get("competitors") or []
            ev_home, ev_away = None, None
            for c in competitors:
                if c.get("homeAway") == "home":
                    ev_home = c
                elif c.get("homeAway") == "away":
                    ev_away = c
            if not ev_home or not ev_away:
                continue

            def _cand_names(c_obj: Dict[str, Any]) -> List[str]:
                tm = c_obj.get("team") or {}
                return [
                    x for x in (
                        tm.get("displayName"),
                        tm.get("shortDisplayName"),
                        tm.get("name"),
                        tm.get("location"),
                        tm.get("abbreviation"),
                    )
                    if x
                ]

            h_scores = [_team_match_score(home_team, cn) for cn in _cand_names(ev_home)] or [0]
            a_scores = [_team_match_score(away_team, cn) for cn in _cand_names(ev_away)] or [0]
            h_sc, a_sc = max(h_scores), max(a_scores)
            if h_sc >= 72 and a_sc >= 72 and (h_sc + a_sc) > best_score:
                best_score = h_sc + a_sc
                best_ev = ev
                best_inverted = False

            h_inv = max([_team_match_score(home_team, cn) for cn in _cand_names(ev_away)] or [0])
            a_inv = max([_team_match_score(away_team, cn) for cn in _cand_names(ev_home)] or [0])
            if h_inv >= 78 and a_inv >= 78 and (h_inv + a_inv) > best_score:
                best_score = h_inv + a_inv
                best_ev = ev
                best_inverted = True

        if best_ev is not None and best_score >= 165:
            break

    if not best_ev:
        return None
    return {"event": best_ev, "inverted": best_inverted}


def _fetch_espn_summary(sport: str, event_id: str, is_final: bool = False, force_refresh: bool = False) -> Dict[str, Any]:
    sp = _normalize_sport(sport)
    espn_path = ESPN_SPORT_PATHS.get(sp)
    if not espn_path or not event_id:
        return {}
    cache_key = f"{espn_path}:{event_id}"
    now = time.time()
    ttl = FINAL_SUMMARY_TTL_SECONDS if is_final else LIVE_TTL_SECONDS
    with _CACHE_LOCK:
        cached = _SUMMARY_CACHE.get(cache_key)
        if not force_refresh and cached and (now - cached["ts"]) <= ttl:
            return cached["data"]

    data: Dict[str, Any] = {}
    try:
        resp = requests.get(
            f"https://site.api.espn.com/apis/site/v2/sports/{espn_path}/summary",
            params={"event": str(event_id)},
            timeout=5.0,
        )
        if resp.status_code == 200:
            data = resp.json() or {}
    except Exception:
        data = {}

    if data:
        with _CACHE_LOCK:
            _SUMMARY_CACHE[cache_key] = {"ts": now, "data": data}
    return data


def _fetch_espn_athlete_overview(sport: str, athlete_id: str) -> Dict[str, Any]:
    sp = _normalize_sport(sport)
    espn_path = ESPN_SPORT_PATHS.get(sp)
    if not espn_path or not athlete_id:
        return {}
    cache_key = f"{espn_path}:{athlete_id}"
    now = time.time()
    with _CACHE_LOCK:
        cached = _ATHLETE_CACHE.get(cache_key)
        if cached and (now - cached["ts"]) <= ATHLETE_TTL_SECONDS:
            return cached["data"]

    data: Dict[str, Any] = {}
    try:
        resp = requests.get(
            f"https://site.web.api.espn.com/apis/common/v3/sports/{espn_path}/athletes/{athlete_id}/overview",
            timeout=4.0,
        )
        if resp.status_code == 200:
            data = resp.json() or {}
    except Exception:
        data = {}

    with _CACHE_LOCK:
        _ATHLETE_CACHE[cache_key] = {"ts": now, "data": data}
    return data


def _fetch_bovada_live_odds(sport: str, home_team: str, away_team: str, force_refresh: bool = False) -> Optional[Dict[str, Any]]:
    """
    Fetches fresh live or pregame spread, total, and moneyline from Bovada's free public JSON API.
    """
    sp = _normalize_sport(sport)
    bov_path = BOVADA_SPORT_PATHS.get(sp)
    if not bov_path or not home_team or not away_team:
        return None

    now = time.time()
    groups: List[Dict[str, Any]] = []
    with _CACHE_LOCK:
        cached = _BOVADA_CACHE.get(bov_path)
        if not force_refresh and cached and (now - cached["ts"]) <= LIVE_TTL_SECONDS:
            groups = cached["groups"]

    if not groups:
        try:
            resp = requests.get(
                f"https://www.bovada.lv/services/sports/event/v2/events/A/description/{bov_path}",
                params={"marketFilterId": "def", "lang": "en"},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=4.5,
            )
            if resp.status_code == 200 and resp.text.strip().startswith("["):
                groups = resp.json() or []
                with _CACHE_LOCK:
                    _BOVADA_CACHE[bov_path] = {"ts": now, "groups": groups}
        except Exception:
            groups = []

    if not groups:
        return None

    best_ev = None
    best_score = 0
    for grp in groups:
        for ev in grp.get("events") or []:
            ev_h, ev_a = "", ""
            for c in ev.get("competitors") or []:
                if c.get("home") is True:
                    ev_h = c.get("name") or ""
                elif c.get("home") is False:
                    ev_a = c.get("name") or ""
            if (not ev_h or not ev_a) and ev.get("description"):
                desc = ev["description"]
                for sep in (" @ ", " vs ", " v "):
                    if sep in desc:
                        p1, p2 = desc.split(sep, 1)
                        if sep == " @ ":
                            ev_a, ev_h = p1.strip(), p2.strip()
                        else:
                            ev_h, ev_a = p1.strip(), p2.strip()
                        break
            if not ev_h or not ev_a:
                continue

            h_dir = _team_match_score(home_team, ev_h)
            a_dir = _team_match_score(away_team, ev_a)
            if h_dir >= 70 and a_dir >= 70 and (h_dir + a_dir) > best_score:
                best_score = h_dir + a_dir
                best_ev = ev

            h_inv = _team_match_score(home_team, ev_a)
            a_inv = _team_match_score(away_team, ev_h)
            if h_inv >= 76 and a_inv >= 76 and (h_inv + a_inv) > best_score:
                best_score = h_inv + a_inv
                best_ev = ev

    if not best_ev:
        return None

    is_live_ev = bool(best_ev.get("live"))
    home_sp, home_sp_j = None, None
    away_sp, away_sp_j = None, None
    home_ml, away_ml = None, None
    tot_line, over_j, under_j = None, None, None
    half_sp, half_sp_j, half_lbl = None, None, ""

    for dg in best_ev.get("displayGroups") or []:
        for m in dg.get("markets") or []:
            m_desc = (m.get("description") or "").strip().lower()
            p_desc = ((m.get("period") or {}).get("description") or "").strip().lower()
            outcomes = m.get("outcomes") or []
            is_full = (
                any(k in p_desc for k in ("live match", "match", "live game", "game", "full time", "regulation"))
                and not any(k in p_desc for k in ("set", "half", "quarter", "period", "inning"))
            )
            is_2h = "2nd half" in p_desc or "second half" in p_desc

            if m_desc in ("point spread", "game spread", "spread", "puck line", "run line"):
                if is_full and home_sp is None:
                    for o in outcomes:
                        o_desc = o.get("description") or ""
                        pr = o.get("price") or {}
                        hcap = _safe_float(pr.get("handicap"))
                        am = _safe_int(pr.get("american"))
                        if hcap is None:
                            continue
                        if _team_match_score(home_team, o_desc) >= _team_match_score(away_team, o_desc):
                            home_sp, home_sp_j = hcap, am
                        else:
                            away_sp, away_sp_j = hcap, am
                elif is_2h and half_sp is None:
                    for o in outcomes:
                        o_desc = o.get("description") or ""
                        pr = o.get("price") or {}
                        hcap = _safe_float(pr.get("handicap"))
                        am = _safe_int(pr.get("american"))
                        if hcap is not None and _team_match_score(home_team, o_desc) >= 68:
                            half_sp, half_sp_j, half_lbl = hcap, am, "2H"

            elif m_desc == "moneyline" and is_full and home_ml is None:
                for o in outcomes:
                    o_desc = o.get("description") or ""
                    am = _safe_int((o.get("price") or {}).get("american"))
                    if am is None:
                        continue
                    if _team_match_score(home_team, o_desc) >= _team_match_score(away_team, o_desc):
                        home_ml = am
                    else:
                        away_ml = am

            elif m_desc == "total" and is_full and tot_line is None:
                for o in outcomes:
                    o_low = (o.get("description") or "").strip().lower()
                    pr = o.get("price") or {}
                    hcap = _safe_float(pr.get("handicap"))
                    am = _safe_int(pr.get("american"))
                    if o_low.startswith("over") and hcap is not None:
                        tot_line, over_j = hcap, am
                    elif o_low.startswith("under"):
                        if tot_line is None and hcap is not None:
                            tot_line = hcap
                        under_j = am

    if away_sp is None and home_sp is not None:
        away_sp = -home_sp
    elif home_sp is None and away_sp is not None:
        home_sp = -away_sp

    if all(v is None for v in (home_sp, home_ml, tot_line, half_sp)):
        return None

    link = (best_ev.get("link") or "").strip()
    bov_url = f"https://www.bovada.lv/sports{link}" if link and not link.startswith("http") else (link or "")

    return {
        "available": True,
        "is_live_line": is_live_ev,
        "source_label": "Bovada Live" if is_live_ev else "Bovada Current",
        "book": "Bovada",
        "home_spread": home_sp,
        "home_spread_juice": home_sp_j,
        "away_spread": away_sp,
        "away_spread_juice": away_sp_j,
        "half_spread": half_sp,
        "half_spread_juice": half_sp_j,
        "half_label": half_lbl,
        "total": tot_line,
        "over_juice": over_j,
        "under_juice": under_j,
        "home_ml": home_ml,
        "away_ml": away_ml,
        "url": bov_url,
    }


def _extract_espn_odds(ev: Dict[str, Any], inverted: bool = False) -> Optional[Dict[str, Any]]:
    comp = (ev.get("competitions") or [{}])[0]
    odds_list = comp.get("odds") or []
    if not odds_list:
        return None
    od = odds_list[0] or {}
    prov_name = ((od.get("provider") or {}).get("name") or "DraftKings").strip()
    state = ((ev.get("status") or {}).get("type") or {}).get("state") or "pre"
    is_live = state == "in"

    home_key = "away" if inverted else "home"
    away_key = "home" if inverted else "away"

    ps = od.get("pointSpread") or {}
    h_ps_raw = (((ps.get(home_key) or {}).get("close")) or {})
    a_ps_raw = (((ps.get(away_key) or {}).get("close")) or {})
    home_sp = _safe_float(str(h_ps_raw.get("line") or "").replace("PK", "0"))
    home_sp_j = _safe_int(h_ps_raw.get("odds"))
    away_sp = _safe_float(str(a_ps_raw.get("line") or "").replace("PK", "0"))
    away_sp_j = _safe_int(a_ps_raw.get("odds"))

    if home_sp is None and od.get("spread") is not None:
        sp_raw = _safe_float(od.get("spread"))
        if sp_raw is not None:
            # ESPN top-level `spread` is signed from home perspective unless away is favorite in some feeds
            home_fav = ((od.get("homeTeamOdds") or {}).get("favorite"))
            away_fav = ((od.get("awayTeamOdds") or {}).get("favorite"))
            if home_fav is True:
                home_sp = -abs(sp_raw)
            elif away_fav is True:
                home_sp = abs(sp_raw)
            else:
                home_sp = sp_raw
            if inverted:
                home_sp = -home_sp
            away_sp = -home_sp

    tot_obj = od.get("total") or {}
    o_close = (((tot_obj.get("over") or {}).get("close")) or {})
    u_close = (((tot_obj.get("under") or {}).get("close")) or {})
    tot_line = _safe_float(str(o_close.get("line") or "").lstrip("oOuU")) or _safe_float(od.get("overUnder"))
    over_j = _safe_int(o_close.get("odds")) or _safe_int(od.get("overOdds"))
    under_j = _safe_int(u_close.get("odds")) or _safe_int(od.get("underOdds"))

    ml_obj = od.get("moneyline") or {}
    h_ml_close = (((ml_obj.get(home_key) or {}).get("close")) or {})
    a_ml_close = (((ml_obj.get(away_key) or {}).get("close")) or {})
    home_ml = _safe_int(h_ml_close.get("odds")) or _safe_int((od.get("homeTeamOdds" if not inverted else "awayTeamOdds") or {}).get("moneyLine"))
    away_ml = _safe_int(a_ml_close.get("odds")) or _safe_int((od.get("awayTeamOdds" if not inverted else "homeTeamOdds") or {}).get("moneyLine"))

    if all(v is None for v in (home_sp, tot_line, home_ml)):
        return None

    return {
        "available": True,
        "is_live_line": is_live,
        "source_label": f"{prov_name} Live (ESPN)" if is_live else f"{prov_name} (ESPN)",
        "book": prov_name,
        "home_spread": home_sp,
        "home_spread_juice": home_sp_j,
        "away_spread": away_sp if away_sp is not None else (-home_sp if home_sp is not None else None),
        "away_spread_juice": away_sp_j,
        "half_spread": None,
        "half_spread_juice": None,
        "half_label": "",
        "total": tot_line,
        "over_juice": over_j,
        "under_juice": under_j,
        "home_ml": home_ml,
        "away_ml": away_ml,
        "url": "",
    }


def _format_live_odds_display(
    odds: Optional[Dict[str, Any]],
    home_team: str,
    away_team: str,
    pregame_spread: Optional[float] = None,
    pregame_total: Optional[float] = None,
    market: Optional[str] = None,
    pick: Optional[str] = None,
) -> Dict[str, Any]:
    if not odds or not odds.get("available"):
        return {
            "available": False,
            "is_live_line": False,
            "source_label": "Unavailable",
            "spread_display": "-",
            "total_display": "-",
            "ml_display": "-",
            "selected_live_display": "",
            "spread_delta_label": "",
            "total_delta_label": "",
        }

    h_sp = odds.get("home_spread")
    h_sp_j = odds.get("home_spread_juice")
    a_sp = odds.get("away_spread")
    a_sp_j = odds.get("away_spread_juice")
    tot = odds.get("total")
    o_j = odds.get("over_juice")
    u_j = odds.get("under_juice")
    h_ml = odds.get("home_ml")
    a_ml = odds.get("away_ml")

    if h_sp is not None:
        hj = f" ({_fmt_am(h_sp_j)})" if h_sp_j is not None else ""
        aj = f" ({_fmt_am(a_sp_j)})" if a_sp_j is not None else ""
        sp_disp = f"{away_team} {_fmt_spread(a_sp)}{aj} / {home_team} {_fmt_spread(h_sp)}{hj}"
    elif odds.get("half_spread") is not None:
        hj = f" ({_fmt_am(odds.get('half_spread_juice'))})" if odds.get("half_spread_juice") is not None else ""
        sp_disp = f"{odds.get('half_label') or '2H'}: {home_team} {_fmt_spread(odds['half_spread'])}{hj}"
    else:
        sp_disp = "-"

    if tot is not None:
        if o_j is not None and u_j is not None:
            tot_disp = f"O/U {_fmt_num(tot)} (o{_fmt_am(o_j)} / u{_fmt_am(u_j)})"
        elif o_j is not None:
            tot_disp = f"O/U {_fmt_num(tot)} ({_fmt_am(o_j)})"
        else:
            tot_disp = f"O/U {_fmt_num(tot)}"
    else:
        tot_disp = "-"

    if h_ml is not None or a_ml is not None:
        ml_disp = f"{away_team} {_fmt_am(a_ml) or '-'} / {home_team} {_fmt_am(h_ml) or '-'}"
    else:
        ml_disp = "-"

    sp_delta = ""
    if h_sp is not None and pregame_spread is not None:
        diff_sp = round(h_sp - pregame_spread, 1)
        if abs(diff_sp) >= 0.5:
            sp_delta = f"Pregame {home_team} {_fmt_spread(pregame_spread)} → Live {_fmt_spread(h_sp)}"

    tot_delta = ""
    if tot is not None and pregame_total is not None:
        diff_tot = round(tot - pregame_total, 1)
        if abs(diff_tot) >= 0.5:
            sign = "+" if diff_tot > 0 else ""
            tot_delta = f"Pregame {_fmt_num(pregame_total)} → Live {_fmt_num(tot)} ({sign}{diff_tot:g})"

    sel_disp = ""
    mkt = (market or "").lower()
    pk = (pick or "").lower()
    if mkt == "spread":
        if pk == "home" and h_sp is not None:
            sel_disp = f"{home_team} {_fmt_spread(h_sp)}" + (f" ({_fmt_am(h_sp_j)})" if h_sp_j is not None else "")
        elif pk == "away" and a_sp is not None:
            sel_disp = f"{away_team} {_fmt_spread(a_sp)}" + (f" ({_fmt_am(a_sp_j)})" if a_sp_j is not None else "")
    elif mkt == "total" and tot is not None:
        if pk == "over":
            sel_disp = f"Over {_fmt_num(tot)}" + (f" ({_fmt_am(o_j)})" if o_j is not None else "")
        elif pk == "under":
            sel_disp = f"Under {_fmt_num(tot)}" + (f" ({_fmt_am(u_j)})" if u_j is not None else "")
    elif mkt == "moneyline":
        if pk == "home" and h_ml is not None:
            sel_disp = f"{home_team} ML {_fmt_am(h_ml)}"
        elif pk == "away" and a_ml is not None:
            sel_disp = f"{away_team} ML {_fmt_am(a_ml)}"

    return {
        **odds,
        "spread_display": sp_disp,
        "total_display": tot_disp,
        "ml_display": ml_disp,
        "selected_live_display": sel_disp,
        "spread_delta_label": sp_delta,
        "total_delta_label": tot_delta,
    }


def fetch_fresh_game_row_from_db(sports_data_id: int) -> Dict[str, Any]:
    """Loads the latest Covers + score + live_odds fields directly from `sports.data`."""
    if not sports_data_id or sports_data_id <= 0:
        return {}
    cols = [
        "id", "sport", "home_team", "away_team", "date", "status", "is_final", "is_overtime",
        "away_score", "home_score", "away_reg_score", "home_reg_score",
        "live_clock", "trending_total", "trending_to", "covers_cover_by", "covers_matchup_url",
        "live_spread", "live_spread_juice", "live_total", "live_total_juice",
        "live_moneyline", "live_odds_book", "live_odds_updated_at",
        "line_spread_dk", "line_total_dk", "line_moneyline_dk",
        "close", "close_t", "close_ml", "total",
    ]
    try:
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute(f"SELECT {', '.join(cols)} FROM sports.data WHERE id = %s;", (int(sports_data_id),))
            row = cur.fetchone()
            if row:
                names = [d[0] for d in cur.description]
                return dict(zip(names, row))
    except Exception:
        pass
    return {}


def build_game_live_telemetry(
    game_row: Optional[Dict[str, Any]] = None,
    sports_data_id: Optional[int] = None,
    market: Optional[str] = None,
    pick: Optional[str] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Master builder for the Game Analysis Page live clock, time-left, "on-pace for", and fresh live line strip.
    """
    gid = int(sports_data_id or (game_row or {}).get("id") or 0)
    cache_key = f"{gid}:{market or ''}:{pick or ''}"
    now = time.time()
    with _CACHE_LOCK:
        cached = _GAME_TELEMETRY_CACHE.get(cache_key)
        if not force_refresh and cached and (now - cached["ts"]) <= LIVE_TTL_SECONDS:
            return cached["payload"]

    db_row = fetch_fresh_game_row_from_db(gid) if gid > 0 else {}
    merged = {**(game_row or {}), **db_row}

    sport = _normalize_sport(merged.get("sport") or merged.get("sport_prefix") or "")
    home_team = str(merged.get("home_team") or "Home")
    away_team = str(merged.get("away_team") or "Away")
    game_dt = merged.get("date") or merged.get("match_datetime")

    db_is_final = bool(merged.get("is_final")) or str(merged.get("status") or "").lower() in ("finished", "closed", "final")
    away_score = _safe_float(merged.get("away_score") if merged.get("away_score") is not None else merged.get("raw_away_score"))
    home_score = _safe_float(merged.get("home_score") if merged.get("home_score") is not None else merged.get("raw_home_score"))
    covers_clock = merged.get("live_clock")
    trending_total = _safe_float(merged.get("trending_total"))
    trending_to = str(merged.get("trending_to") or "").strip()
    covers_cover_by = str(merged.get("covers_cover_by") or "").strip()

    pregame_spread = _safe_float(merged.get("line_spread_dk") if merged.get("line_spread_dk") is not None else merged.get("close"))
    pregame_total = _safe_float(
        merged.get("line_total_dk")
        if merged.get("line_total_dk") is not None
        else (merged.get("close_t") if merged.get("close_t") is not None else merged.get("total"))
    )

    # 1. Match ESPN live scoreboard for exact real-time clock, scores & DraftKings/ESPN odds
    espn_match = _match_espn_event(sport, home_team, away_team, game_date=game_dt, force_refresh=force_refresh)
    espn_ev = espn_match["event"] if espn_match else None
    espn_inv = bool(espn_match["inverted"]) if espn_match else False

    espn_period = None
    espn_display_clock = None
    espn_state = None
    espn_event_id = None

    if espn_ev:
        espn_event_id = str(espn_ev.get("id") or "")
        st_obj = espn_ev.get("status") or {}
        st_type = st_obj.get("type") or {}
        espn_state = st_type.get("state")
        espn_period = _safe_int(st_obj.get("period"))
        espn_display_clock = st_obj.get("displayClock")
        if espn_state == "post":
            db_is_final = True
        comp = (espn_ev.get("competitions") or [{}])[0]
        for c in comp.get("competitors") or []:
            ha = c.get("homeAway")
            sc = _safe_float(c.get("score"))
            if sc is not None and espn_state in ("in", "post"):
                if (ha == "home" and not espn_inv) or (ha == "away" and espn_inv):
                    home_score = sc
                elif (ha == "away" and not espn_inv) or (ha == "home" and espn_inv):
                    away_score = sc

    effective_status = "finished" if db_is_final else ("inprogress" if espn_state == "in" else merged.get("status"))
    time_info = parse_game_time_remaining(
        sport=sport,
        live_clock=covers_clock,
        status=effective_status,
        period=espn_period if espn_state == "in" else None,
        display_clock=espn_display_clock if espn_state == "in" else None,
        is_final=db_is_final,
    )

    # Keep Covers clock visible when available alongside exact ESPN clock
    if covers_clock and espn_state == "in" and espn_display_clock:
        # e.g. ESPN gives real-time second clock, Covers gives feed clock
        ord_map = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th"}
        if time_info.get("is_halftime"):
            time_info["clock_display"] = "Halftime"
        elif espn_period:
            p_lbl = f"{ord_map.get(espn_period, str(espn_period))} Half" if sport == "CBB" else (
                "OT" if espn_period > SPORT_REGULATION_SPECS.get(sport, {}).get("periods", 4) else ord_map.get(espn_period, f"P{espn_period}")
            )
            time_info["clock_display"] = f"{p_lbl} • {espn_display_clock}"

    # 2. Compute "On-Pace For" total & score projections
    cur_total = round((away_score or 0.0) + (home_score or 0.0), 1) if (away_score is not None and home_score is not None) else None
    frac_elapsed = (time_info["pct_elapsed"] / 100.0) if time_info["pct_elapsed"] else 0.0
    frac_rem = max(0.0, 1.0 - frac_elapsed)

    linear_pace_total: Optional[float] = None
    blended_pace_total: Optional[float] = None
    away_pace_score: Optional[int] = None
    home_pace_score: Optional[int] = None

    if time_info["state"] == "live" and cur_total is not None and sport not in ("TEN", "UFC"):
        if frac_elapsed >= 0.10:
            linear_pace_total = round(cur_total / frac_elapsed, 1)
            away_pace_score = int(round((away_score or 0.0) / frac_elapsed))
            home_pace_score = int(round((home_score or 0.0) / frac_elapsed))
        if pregame_total is not None and frac_elapsed > 0.0:
            # Regressed pace: current points + remaining expected points blended with live scoring rate
            regressed_rem = pregame_total * frac_rem
            if linear_pace_total is not None:
                live_w = min(0.65, frac_elapsed * 0.85)
                blended_pace_total = round((1.0 - live_w) * (cur_total + regressed_rem) + live_w * linear_pace_total, 1)
            else:
                blended_pace_total = round(cur_total + regressed_rem, 1)

    primary_pace_total = trending_total if trending_total is not None else (blended_pace_total if blended_pace_total is not None else linear_pace_total)
    on_pace_headline = ""
    on_pace_subtext = ""
    on_pace_class = "neutral"

    if time_info["state"] == "final" and cur_total is not None:
        diff_vs_pre = round(cur_total - pregame_total, 1) if pregame_total is not None else None
        if diff_vs_pre is not None:
            ou_tag = f"OVER +{diff_vs_pre:g}" if diff_vs_pre > 0 else (f"UNDER {diff_vs_pre:g}" if diff_vs_pre < 0 else "PUSH")
            on_pace_headline = f"Final Total: {_fmt_num(cur_total)} ({ou_tag} vs {_fmt_num(pregame_total)})"
            on_pace_class = "over" if diff_vs_pre > 0 else ("under" if diff_vs_pre < 0 else "neutral")
        else:
            on_pace_headline = f"Final Total: {_fmt_num(cur_total)}"
        if trending_to:
            on_pace_subtext = f"Covers Closing Pace: {trending_to}"
    elif time_info["state"] == "live":
        if primary_pace_total is not None:
            if pregame_total is not None:
                p_diff = round(primary_pace_total - pregame_total, 1)
                dir_lbl = "OVER Pace" if p_diff >= 1.5 else ("UNDER Pace" if p_diff <= -1.5 else "On Number")
                on_pace_class = "over" if p_diff >= 1.5 else ("under" if p_diff <= -1.5 else "neutral")
                sign = "+" if p_diff > 0 else ""
                on_pace_headline = f"On-Pace: {_fmt_num(primary_pace_total)} pts ({sign}{p_diff:g} {dir_lbl} vs {_fmt_num(pregame_total)})"
            else:
                on_pace_headline = f"On-Pace Total: {_fmt_num(primary_pace_total)}"
        elif trending_to:
            on_pace_headline = trending_to

        sub_parts = []
        if trending_to:
            sub_parts.append(f"Covers: {trending_to}")
        if away_pace_score is not None and home_pace_score is not None:
            sub_parts.append(f"Clock Pace: {away_team} {away_pace_score} – {home_team} {home_pace_score} ({_fmt_num(linear_pace_total)})")
        if covers_cover_by:
            sub_parts.append(covers_cover_by)
        on_pace_subtext = " · ".join(sub_parts)
    else:
        if pregame_total is not None:
            on_pace_headline = f"Pre-Game O/U Benchmark: {_fmt_num(pregame_total)}"
            on_pace_subtext = "Live Covers 'Trending to' & clock pace activate at tip-off"
        else:
            on_pace_headline = "Awaiting Tip-Off"

    # 3. Fetch Fresh Live Line (Bovada -> ESPN/DK -> DB live_* fallback)
    raw_odds: Optional[Dict[str, Any]] = None
    if not db_is_final:
        bov_odds = _fetch_bovada_live_odds(sport, home_team, away_team, force_refresh=force_refresh)
        espn_odds = _extract_espn_odds(espn_ev, inverted=espn_inv) if espn_ev else None

        # Prefer live in-play Bovada odds first; if pregame, merge Bovada + ESPN
        if bov_odds and (bov_odds.get("is_live_line") or not espn_odds):
            raw_odds = bov_odds
            if espn_odds:
                for k in ("home_spread", "away_spread", "total", "home_ml", "away_ml"):
                    if raw_odds.get(k) is None and espn_odds.get(k) is not None:
                        raw_odds[k] = espn_odds[k]
        elif espn_odds:
            raw_odds = espn_odds

        # Fallback to sports.data live_* columns (e.g., SharpAPI / VSiN live feed)
        if not raw_odds:
            db_lsp = _safe_float(merged.get("live_spread"))
            db_ltot = _safe_float(merged.get("live_total"))
            db_lml = _safe_int(merged.get("live_moneyline"))
            if any(v is not None for v in (db_lsp, db_ltot, db_lml)):
                bk = str(merged.get("live_odds_book") or "Live Feed").title()
                raw_odds = {
                    "available": True,
                    "is_live_line": time_info["state"] == "live",
                    "source_label": f"{bk} Live",
                    "book": bk,
                    "home_spread": db_lsp,
                    "home_spread_juice": _safe_int(merged.get("live_spread_juice")),
                    "away_spread": -db_lsp if db_lsp is not None else None,
                    "away_spread_juice": _safe_int(merged.get("live_spread_juice")),
                    "half_spread": None,
                    "half_spread_juice": None,
                    "half_label": "",
                    "total": db_ltot,
                    "over_juice": _safe_int(merged.get("live_total_juice")),
                    "under_juice": None,
                    "home_ml": db_lml,
                    "away_ml": None,
                    "url": "",
                }

    live_odds = _format_live_odds_display(
        raw_odds,
        home_team=home_team,
        away_team=away_team,
        pregame_spread=pregame_spread,
        pregame_total=pregame_total,
        market=market,
        pick=pick,
    )

    score_display = ""
    if away_score is not None and home_score is not None and (time_info["state"] in ("live", "final")):
        score_display = f"{away_team} {_fmt_num(away_score)} – {home_team} {_fmt_num(home_score)}"

    payload = {
        "sports_data_id": gid,
        "sport": sport,
        "home_team": home_team,
        "away_team": away_team,
        "state": time_info["state"],
        "is_live": time_info["state"] == "live",
        "is_final": time_info["state"] == "final",
        "away_score": away_score,
        "home_score": home_score,
        "current_total": cur_total,
        "score_display": score_display,
        "covers_live_clock": covers_clock or "",
        "clock_display": time_info["clock_display"],
        "time_left_display": time_info["time_left_display"],
        "minutes_elapsed": time_info["minutes_elapsed"],
        "minutes_remaining": time_info["minutes_remaining"],
        "total_reg_minutes": time_info["total_reg_minutes"],
        "pct_elapsed": time_info["pct_elapsed"],
        "pct_remaining": time_info["pct_remaining"],
        "time_unit": time_info["unit"],
        "trending_to": trending_to,
        "trending_total": trending_total,
        "linear_pace_total": linear_pace_total,
        "blended_pace_total": blended_pace_total,
        "primary_pace_total": primary_pace_total,
        "away_pace_score": away_pace_score,
        "home_pace_score": home_pace_score,
        "covers_cover_by": covers_cover_by,
        "on_pace_headline": on_pace_headline,
        "on_pace_subtext": on_pace_subtext,
        "on_pace_class": on_pace_class,
        "live_odds": live_odds,
        "espn_event_id": espn_event_id,
        "espn_inverted": espn_inv,
        "fetched_at": datetime.now().strftime("%I:%M:%S %p").lstrip("0"),
    }

    with _CACHE_LOCK:
        _GAME_TELEMETRY_CACHE[cache_key] = {"ts": now, "payload": payload}
    return payload


# ==============================================================================
# PLAYER PROP GOAL METER & LIVE WIN PROBABILITY ENGINE
# ==============================================================================

def _parse_single_prop_segment(
    segment: str,
    sport: str,
    home_team: str = "",
    away_team: str = "",
    fallback_player: str = "",
    fallback_stat: str = "",
    fallback_dir: str = "",
    fallback_line: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    raw = (segment or "").strip()
    if not raw and not fallback_player:
        return None

    sp = _normalize_sport(sport)
    cleaned = raw
    # Strip known "Away at Home " or "Away vs Home " prefix first if present
    if away_team and home_team:
        for pat in (
            rf"^\s*{re.escape(away_team)}\s+(?:at|@|vs\.?)\s+{re.escape(home_team)}\s+",
            rf"^\s*{re.escape(home_team)}\s+(?:at|@|vs\.?)\s+{re.escape(away_team)}\s+",
        ):
            cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE).strip()

    parsed: Dict[str, Any] = {}
    try:
        from pikkit_props_store import parse_pick_text_prop_details
        parsed = parse_pick_text_prop_details(cleaned, sport=sp) or {}
    except Exception:
        parsed = {}

    player_name = (fallback_player or parsed.get("player_name") or "").strip()
    stat_type = (fallback_stat or parsed.get("stat_type") or "other").strip().lower()
    direction = (fallback_dir or parsed.get("direction") or "").strip().upper()
    line_val = fallback_line if fallback_line is not None else _safe_float(parsed.get("line_value"))

    # Handle "Player X+ points/SOG/goals/assists/rebounds/TDs" (e.g. "Connor McDavid 2+ points (+115) [1u]")
    m_plus = re.search(
        r"^([A-Za-z.'\- ]+?)\s+(\d+)\+\s*(points?|pts|sog|shots(?: on goal)?|goals?|assists?|ast|rebounds?|reb|threes?|3pm|tds?|touchdowns?|hits?|strikeouts?|ks?|bases?)\b",
        cleaned,
        flags=re.IGNORECASE,
    )
    if m_plus and (line_val is None or not fallback_player):
        cand_player = re.sub(r"\([^)]*\)", "", m_plus.group(1)).strip(" -[]")
        thresh = int(m_plus.group(2))
        tok = m_plus.group(3).lower()
        player_name = fallback_player or cand_player
        direction = "OVER"
        line_val = float(thresh) - 0.5
        if "sog" in tok or "shot" in tok:
            stat_type = "shots"
        elif "goal" in tok:
            stat_type = "goals"
        elif "assist" in tok or tok == "ast":
            stat_type = "assists"
        elif "reb" in tok:
            stat_type = "rebounds"
        elif "three" in tok or "3pm" in tok:
            stat_type = "threes"
        elif "td" in tok or "touchdown" in tok:
            stat_type = "touchdowns"
        elif "hit" in tok:
            stat_type = "hits"
        elif "strikeout" in tok or tok in ("k", "ks"):
            stat_type = "pitcher_strikeouts" if sp == "MLB" else "strikeouts"
        elif "base" in tok:
            stat_type = "total_bases"
        else:
            stat_type = "points"

    # Handle Anytime TD / First TD
    if (line_val is None or direction == "YES") and re.search(r"\b(anytime\s+td|anytime\s+touchdown|attd|to\s+score\s+a\s+(?:td|touchdown|goal))\b", cleaned, re.I):
        m_atd = re.split(r"\b(?:anytime|attd|to\s+score)\b", cleaned, maxsplit=1, flags=re.I)
        if m_atd and not player_name:
            player_name = re.sub(r"\([^)]*\)", "", m_atd[0]).strip(" -[]")
        direction = "OVER"
        line_val = 0.5
        stat_type = "goals" if sp in ("NHL", "SOC") else "touchdowns"

    # Fallback regex if "TeamA at TeamB De'Andre Hunter UNDER 1.5 (-110) [ Assists ]" tripped generic prefix stripper
    if not player_name:
        m_ou = re.search(r"\b(OVER|UNDER|[OU])\s*\(?\s*(\d+(?:\.\d+)?)", cleaned, flags=re.IGNORECASE)
        if m_ou:
            before = re.sub(r"\([^)]*\)", "", cleaned[: m_ou.start()]).strip(" -[]*")
            before = re.sub(r"^.*?\b(?:at|vs\.?|@)\s+[A-Za-z0-9 .'\-]+?\s+", "", before, count=1, flags=re.IGNORECASE)
            words = [w for w in re.findall(r"[A-Za-z.'\-]+", before) if w]
            if len(words) >= 2:
                player_name = " ".join(words[-3:] if len(words) >= 3 and len(words[-3]) <= 3 else words[-2:])
            elif len(words) == 1:
                player_name = words[0]
            if not direction or direction == "YES":
                d_raw = m_ou.group(1).upper()
                direction = "OVER" if d_raw in ("OVER", "O") else "UNDER"
            if line_val is None:
                line_val = _safe_float(m_ou.group(2))

    if direction not in ("OVER", "UNDER"):
        direction = "OVER"

    if not player_name or line_val is None or stat_type == "other":
        return None

    return {
        "player_name": player_name,
        "stat_type": stat_type,
        "stat_label": STAT_LABELS.get(stat_type, stat_type.replace("_", " ").title()),
        "direction": direction,
        "line_value": float(line_val),
    }


def parse_prop_legs(pick: Any, sport: str, home_team: str = "", away_team: str = "") -> List[Dict[str, Any]]:
    pick_text = str(getattr(pick, "pick_text", None) or (pick.get("pick_text") if isinstance(pick, dict) else "") or "").strip()
    fb_player = str(getattr(pick, "player_name", None) or (pick.get("player_name") if isinstance(pick, dict) else "") or "").strip()
    fb_stat = str(getattr(pick, "prop_stat_type", None) or (pick.get("prop_stat_type") if isinstance(pick, dict) else "") or "").strip()
    fb_dir = str(getattr(pick, "prop_direction", None) or (pick.get("prop_direction") if isinstance(pick, dict) else "") or "").strip()
    fb_line = _safe_float(
        getattr(pick, "prop_line", None)
        if getattr(pick, "prop_line", None) is not None
        else (
            getattr(pick, "dk_prop_line", None)
            if getattr(pick, "dk_prop_line", None) is not None
            else (pick.get("prop_line") if isinstance(pick, dict) else None)
        )
    )

    # Check for multi-leg slash parlay e.g. "Sebastian Aho 1+ point/Draisaitl 1+ point/Jarvis 2+ SOG (+188) [1u]"
    if "/" in pick_text and not fb_player:
        # Strip trailing odds/units after the last leg if attached
        parts = [p.strip() for p in pick_text.split("/") if p.strip()]
        if len(parts) >= 2:
            multi_legs = []
            for p in parts:
                seg = _parse_single_prop_segment(p, sport=sport, home_team=home_team, away_team=away_team)
                if seg:
                    multi_legs.append(seg)
            if len(multi_legs) >= 2:
                return multi_legs

    single = _parse_single_prop_segment(
        pick_text,
        sport=sport,
        home_team=home_team,
        away_team=away_team,
        fallback_player=fb_player,
        fallback_stat=fb_stat,
        fallback_dir=fb_dir,
        fallback_line=fb_line,
    )
    return [single] if single else []


def _parse_toi_or_min(val: Any) -> Optional[float]:
    if val in (None, "", "--", "-"):
        return None
    s = str(val).strip()
    if ":" in s:
        parts = s.split(":")
        try:
            return int(parts[0]) + int(parts[1]) / 60.0
        except (ValueError, TypeError):
            return None
    return _safe_float(s)


def _extract_player_live_boxscore(
    summary: Dict[str, Any],
    sport: str,
    player_name: str,
) -> Optional[Dict[str, Any]]:
    """
    Finds `player_name` inside ESPN's `boxscore.players` and aggregates their stats across all stat groups.
    """
    if not summary:
        return None
    sp = _normalize_sport(sport)
    target_clean = _clean_person(player_name)
    if not target_clean:
        return None

    players_blocks = (summary.get("boxscore") or {}).get("players") or []
    best_athlete_id: Optional[str] = None
    best_display_name: Optional[str] = None
    best_team_name: str = ""
    best_starter: bool = False
    best_match_score = 0
    matched_groups: List[Tuple[str, List[str], List[str], List[str]]] = []

    # Pass 1: find best matching athlete ID across the boxscore
    for tb in players_blocks:
        t_name = ((tb.get("team") or {}).get("displayName") or (tb.get("team") or {}).get("shortDisplayName") or "").strip()
        for sg in tb.get("statistics") or []:
            for entry in sg.get("athletes") or []:
                ath = entry.get("athlete") or {}
                disp = ath.get("displayName") or ath.get("shortName") or ""
                c_disp = _clean_person(disp)
                if not c_disp:
                    continue
                score = 0
                if c_disp == target_clean:
                    score = 100
                elif len(target_clean.split()) == 1 and target_clean == (c_disp.split()[-1] if c_disp.split() else ""):
                    # Single last-name shorthand like "Draisaitl" or "Jarvis"
                    score = 92
                else:
                    try:
                        from thefuzz import fuzz
                        # Require last name similarity so "Jalen Williams" doesn't match "Jaylin Williams" loosely
                        t_tokens = target_clean.split()
                        c_tokens = c_disp.split()
                        if t_tokens and c_tokens and t_tokens[-1] == c_tokens[-1]:
                            score = max(84, int(fuzz.ratio(target_clean, c_disp)))
                        else:
                            score = int(fuzz.ratio(target_clean, c_disp))
                    except Exception:
                        score = 85 if target_clean in c_disp else 0

                if score > best_match_score and score >= 80:
                    best_match_score = score
                    best_athlete_id = str(ath.get("id") or "")
                    best_display_name = disp
                    best_team_name = t_name
                    best_starter = bool(entry.get("starter"))

    if not best_display_name:
        return None

    # Pass 2: collect all stat groups for this matched athlete (important for NFL where passing/rushing/receiving are separate groups)
    did_not_play = False
    for tb in players_blocks:
        for sg in tb.get("statistics") or []:
            grp_name = str(sg.get("name") or "").lower()
            labels = [str(x).upper() for x in (sg.get("labels") or sg.get("names") or [])]
            keys = [str(x) for x in (sg.get("keys") or [])]
            for entry in sg.get("athletes") or []:
                ath = entry.get("athlete") or {}
                aid = str(ath.get("id") or "")
                disp = ath.get("displayName") or ""
                if (best_athlete_id and aid == best_athlete_id) or (_clean_person(disp) == _clean_person(best_display_name)):
                    if entry.get("didNotPlay"):
                        did_not_play = True
                    stats_arr = [str(x) for x in (entry.get("stats") or [])]
                    if stats_arr:
                        matched_groups.append((grp_name, labels, keys, stats_arr))

    stats_map: Dict[str, float] = {}
    minutes_played: Optional[float] = None

    def _split_pair(raw_v: str, sep: str = "-") -> Tuple[float, float]:
        if sep in raw_v:
            p1, p2 = raw_v.split(sep, 1)
            return (_safe_float(p1) or 0.0, _safe_float(p2) or 0.0)
        return (_safe_float(raw_v) or 0.0, 0.0)

    if sp in ("NBA", "WNBA", "CBB"):
        for _, labels, keys, vals in matched_groups:
            lmap = dict(zip(labels, vals))
            minutes_played = _parse_toi_or_min(lmap.get("MIN"))
            pts = _safe_float(lmap.get("PTS")) or 0.0
            reb = _safe_float(lmap.get("REB")) or 0.0
            ast = _safe_float(lmap.get("AST")) or 0.0
            stl = _safe_float(lmap.get("STL")) or 0.0
            blk = _safe_float(lmap.get("BLK")) or 0.0
            tov = _safe_float(lmap.get("TO")) or 0.0
            fg3_m, _ = _split_pair(lmap.get("3PT", "0-0"), "-")
            stats_map.update({
                "points": pts,
                "rebounds": reb,
                "assists": ast,
                "steals": stl,
                "blocks": blk,
                "turnovers": tov,
                "threes": fg3_m,
                "pts_reb_ast": pts + reb + ast,
                "pts_reb": pts + reb,
                "pts_ast": pts + ast,
                "reb_ast": reb + ast,
                "stl_blk": stl + blk,
                "double_double": 1.0 if sum(1 for v in (pts, reb, ast, stl, blk) if v >= 10.0) >= 2 else 0.0,
                "triple_double": 1.0 if sum(1 for v in (pts, reb, ast, stl, blk) if v >= 10.0) >= 3 else 0.0,
            })

    elif sp == "NHL":
        for grp_name, labels, keys, vals in matched_groups:
            kmap = dict(zip(keys, vals))
            lmap = dict(zip(labels, vals))
            toi = _parse_toi_or_min(kmap.get("timeOnIce") or lmap.get("TOI"))
            if toi is not None:
                minutes_played = toi
            if "goalie" in grp_name or "saves" in kmap:
                stats_map["saves"] = _safe_float(kmap.get("saves") or lmap.get("SV")) or 0.0
            else:
                g = _safe_float(kmap.get("goals") or lmap.get("G")) or 0.0
                a = _safe_float(kmap.get("assists") or lmap.get("A")) or 0.0
                # Crucial: in ESPN NHL boxscore, key `shotsTotal` (label `S`) is Shots on Goal (`SOG` label is shootoutGoals!)
                sog = _safe_float(kmap.get("shotsTotal") or lmap.get("S")) or 0.0
                bs = _safe_float(kmap.get("blockedShots") or lmap.get("BS")) or 0.0
                stats_map.update({
                    "goals": g,
                    "assists": a,
                    "points": g + a,
                    "shots": sog,
                    "blocked_shots": bs,
                })

    elif sp in ("NFL", "CFB"):
        rush_yds = rec_yds = 0.0
        non_pass_tds = 0.0
        for grp_name, labels, _, vals in matched_groups:
            lmap = dict(zip(labels, vals))
            if grp_name == "passing":
                comp_v, att_v = _split_pair(lmap.get("C/ATT", "0/0"), "/")
                stats_map["pass_completions"] = comp_v
                stats_map["pass_attempts"] = att_v
                stats_map["passing_yards"] = _safe_float(lmap.get("YDS")) or 0.0
                stats_map["pass_tds"] = _safe_float(lmap.get("TD")) or 0.0
                stats_map["interceptions"] = _safe_float(lmap.get("INT")) or 0.0
            elif grp_name == "rushing":
                rush_yds = _safe_float(lmap.get("YDS")) or 0.0
                r_td = _safe_float(lmap.get("TD")) or 0.0
                non_pass_tds += r_td
                stats_map["rush_attempts"] = _safe_float(lmap.get("CAR")) or 0.0
                stats_map["rushing_yards"] = rush_yds
                stats_map["longest_rush"] = _safe_float(lmap.get("LONG")) or 0.0
            elif grp_name == "receiving":
                rec_yds = _safe_float(lmap.get("YDS")) or 0.0
                c_td = _safe_float(lmap.get("TD")) or 0.0
                non_pass_tds += c_td
                stats_map["receptions"] = _safe_float(lmap.get("REC")) or 0.0
                stats_map["receiving_yards"] = rec_yds
                stats_map["longest_rec"] = _safe_float(lmap.get("LONG")) or 0.0
            elif grp_name == "kicking":
                fg_m, _ = _split_pair(lmap.get("FG", "0/0"), "/")
                stats_map["fg_made"] = fg_m
                stats_map["kicking_points"] = _safe_float(lmap.get("PTS")) or 0.0
        stats_map["rush_rec_yards"] = rush_yds + rec_yds
        stats_map["touchdowns"] = non_pass_tds

    elif sp == "MLB":
        for grp_name, labels, _, vals in matched_groups:
            lmap = dict(zip(labels, vals))
            if "pitch" in grp_name or "IP" in lmap:
                ip_str = str(lmap.get("IP") or "0")
                if "." in ip_str:
                    whole_s, thirds_s = ip_str.split(".", 1)
                    outs = (int(_safe_float(whole_s) or 0) * 3) + int(_safe_float(thirds_s[:1]) or 0)
                else:
                    outs = int((_safe_float(ip_str) or 0) * 3)
                minutes_played = round(outs / 3.0, 2)  # Innings pitched
                ks = _safe_float(lmap.get("K") or lmap.get("SO")) or 0.0
                stats_map["pitching_outs"] = float(outs)
                stats_map["pitcher_strikeouts"] = ks
                stats_map["strikeouts"] = ks
                stats_map["hits_allowed"] = _safe_float(lmap.get("H")) or 0.0
                stats_map["earned_runs"] = _safe_float(lmap.get("ER")) or 0.0
                stats_map["pitcher_walks"] = _safe_float(lmap.get("BB")) or 0.0
            else:
                h = _safe_float(lmap.get("H")) or 0.0
                r = _safe_float(lmap.get("R")) or 0.0
                rbi = _safe_float(lmap.get("RBI")) or 0.0
                hr = _safe_float(lmap.get("HR")) or 0.0
                stats_map["hits"] = h
                stats_map["runs"] = r
                stats_map["rbis"] = rbi
                stats_map["hits_runs_rbi"] = h + r + rbi
                stats_map["home_runs"] = hr
                stats_map["batter_walks"] = _safe_float(lmap.get("BB")) or 0.0
                stats_map["batter_strikeouts"] = _safe_float(lmap.get("K") or lmap.get("SO")) or 0.0

    return {
        "athlete_id": best_athlete_id,
        "display_name": best_display_name,
        "team_name": best_team_name,
        "starter": best_starter,
        "did_not_play": did_not_play and not matched_groups,
        "minutes_played": round(minutes_played, 2) if minutes_played is not None else None,
        "stats": stats_map,
    }


def _extract_athlete_season_averages(sport: str, athlete_id: Optional[str], starter: bool = True) -> Dict[str, Any]:
    """
    Pulls season average minutes (`avgMinutes` / `timeOnIcePerGame`) and per-game stat averages from ESPN Athlete Overview.
    """
    sp = _normalize_sport(sport)
    default_mpg = {
        "NBA": 30.5 if starter else 19.5,
        "WNBA": 27.5 if starter else 16.5,
        "CBB": 28.5 if starter else 17.5,
        "NHL": 18.5 if starter else 14.5,
    }.get(sp)

    result: Dict[str, Any] = {
        "avg_minutes": default_mpg,
        "avg_minutes_source": "role_estimate" if default_mpg else "game_clock",
        "games_played": None,
        "stat_averages": {},
    }
    if not athlete_id:
        return result

    ov = _fetch_espn_athlete_overview(sp, athlete_id)
    st = (ov.get("statistics") or {})
    names = st.get("names") or []
    splits = st.get("splits") or []
    reg_split = next((s for s in splits if "regular" in str(s.get("displayName") or "").lower() or "202" in str(s.get("displayName") or "")), splits[0] if splits else None)
    if not reg_split or not names:
        return result

    vals = reg_split.get("stats") or []
    nmap = dict(zip(names, vals))
    gp = _safe_float(nmap.get("gamesPlayed") or nmap.get("games"))
    result["games_played"] = int(gp) if gp else None

    if sp in ("NBA", "WNBA", "CBB"):
        mpg = _parse_toi_or_min(nmap.get("avgMinutes"))
        if mpg and mpg > 0:
            result["avg_minutes"] = round(mpg, 1)
            result["avg_minutes_source"] = "season_avg"
        pts = _safe_float(nmap.get("avgPoints"))
        reb = _safe_float(nmap.get("avgRebounds"))
        ast = _safe_float(nmap.get("avgAssists"))
        stl = _safe_float(nmap.get("avgSteals"))
        blk = _safe_float(nmap.get("avgBlocks"))
        s_avg: Dict[str, float] = {}
        if pts is not None:
            s_avg["points"] = pts
        if reb is not None:
            s_avg["rebounds"] = reb
        if ast is not None:
            s_avg["assists"] = ast
        if stl is not None:
            s_avg["steals"] = stl
        if blk is not None:
            s_avg["blocks"] = blk
        if pts is not None and reb is not None and ast is not None:
            s_avg["pts_reb_ast"] = round(pts + reb + ast, 2)
        if pts is not None and reb is not None:
            s_avg["pts_reb"] = round(pts + reb, 2)
        if pts is not None and ast is not None:
            s_avg["pts_ast"] = round(pts + ast, 2)
        if reb is not None and ast is not None:
            s_avg["reb_ast"] = round(reb + ast, 2)
        if stl is not None and blk is not None:
            s_avg["stl_blk"] = round(stl + blk, 2)
        result["stat_averages"] = s_avg

    elif sp == "NHL":
        toi_g = _parse_toi_or_min(nmap.get("timeOnIcePerGame"))
        if toi_g and toi_g > 0:
            result["avg_minutes"] = round(toi_g, 1)
            result["avg_minutes_source"] = "season_avg"
        if gp and gp > 0:
            s_avg = {}
            for k_src, k_dst in (("goals", "goals"), ("assists", "assists"), ("points", "points"), ("shotsTotal", "shots")):
                tot_v = _safe_float(nmap.get(k_src))
                if tot_v is not None:
                    s_avg[k_dst] = round(tot_v / gp, 2)
            result["stat_averages"] = s_avg

    return result


def _poisson_cdf(k_max: int, lam: float) -> float:
    """Computes P(X <= k_max) for X ~ Poisson(lam)."""
    if k_max < 0:
        return 0.0
    if lam <= 1e-9:
        return 1.0
    # Use log-space summation for numerical stability across any lambda
    total = 0.0
    log_lam = math.log(lam)
    log_fact = 0.0
    for k in range(0, k_max + 1):
        if k > 0:
            log_fact += math.log(k)
        term = math.exp(k * log_lam - lam - log_fact)
        total += term
        if total >= 0.999999:
            return 1.0
    return min(1.0, max(0.0, total))


def _normal_cdf(x: float, mean: float, sd: float) -> float:
    if sd <= 1e-6:
        return 1.0 if x >= mean else 0.0
    z = (x - mean) / (sd * math.sqrt(2.0))
    return 0.5 * (1.0 + math.erf(z))


def _compute_leg_meter_and_probability(
    leg: Dict[str, Any],
    sport: str,
    game_tel: Dict[str, Any],
    box_player: Optional[Dict[str, Any]],
    season_info: Dict[str, Any],
    dk_edge_pct: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Computes exact goal meter progress, expected remaining playing time (comparing minutes played
    against player's average minutes & game clock remaining), and calibrated Win Probability %.
    """
    sp = _normalize_sport(sport)
    stat_type = leg["stat_type"]
    direction = leg["direction"]
    line_val = float(leg["line_value"])
    is_half_line = abs((line_val * 2) % 2 - 1.0) < 1e-4

    state = game_tel["state"]
    reg_min = float(game_tel["total_reg_minutes"] or 48.0)
    el_game_min = float(game_tel["minutes_elapsed"] or 0.0)
    rem_game_min = float(game_tel["minutes_remaining"] or 0.0)
    frac_game_rem = max(0.0, min(1.0, (game_tel["pct_remaining"] or 0.0) / 100.0))

    cur_val: Optional[float] = None
    if box_player and stat_type in (box_player.get("stats") or {}):
        cur_val = float(box_player["stats"][stat_type])
    elif state == "pre":
        cur_val = 0.0

    minutes_played = box_player.get("minutes_played") if box_player else (0.0 if state == "pre" else None)
    avg_minutes = season_info.get("avg_minutes")
    avg_min_source = season_info.get("avg_minutes_source") or "game_clock"
    season_stat_avg = (season_info.get("stat_averages") or {}).get(stat_type)

    # Goal threshold & meter math
    is_discrete = stat_type not in ("passing_yards", "rushing_yards", "receiving_yards", "rush_rec_yards")
    if direction == "OVER":
        goal_target = float(math.floor(line_val) + 1) if is_discrete else line_val
    else:
        # For UNDER, ceiling before busting
        goal_target = float(math.ceil(line_val) - 1) if is_discrete else line_val

    # Estimate remaining player minutes (or effective remaining game fraction)
    has_player_minutes = sp in ("NBA", "WNBA", "CBB", "NHL") and avg_minutes is not None and avg_minutes > 0
    est_rem_minutes: Optional[float] = None
    minutes_pct_of_avg: Optional[float] = None
    blowout_note = ""

    if has_player_minutes:
        mp = float(minutes_played or 0.0)
        avg_m = float(avg_minutes)
        minutes_pct_of_avg = round((mp / avg_m) * 100.0, 1)
        if state == "final":
            est_rem_minutes = 0.0
        elif state == "pre":
            est_rem_minutes = avg_m
        else:
            r_base = max(0.08, min(0.96, avg_m / reg_min))
            r_obs = mp / max(el_game_min, 4.0)
            w_obs = max(0.0, min(0.65, el_game_min / reg_min))
            r_blend = (1.0 - w_obs) * r_base + w_obs * r_obs
            rem_from_avg = max(0.0, avg_m - mp)
            if mp < avg_m:
                raw_rem = 0.55 * rem_from_avg + 0.45 * (r_blend * rem_game_min)
            else:
                raw_rem = 0.75 * r_blend * rem_game_min

            # Physical cap (basketball player <= 100% of remaining game clock; NHL skater <= 52% of remaining clock)
            phys_cap_mult = 0.52 if (sp == "NHL" and stat_type != "saves") else 1.0
            raw_rem = min(rem_game_min * phys_cap_mult, raw_rem)

            # Late blowout starter rest adjustment in NBA/WNBA/CBB
            a_sc, h_sc = game_tel.get("away_score"), game_tel.get("home_score")
            if sp in ("NBA", "WNBA", "CBB") and a_sc is not None and h_sc is not None:
                margin = abs(float(a_sc) - float(h_sc))
                if rem_game_min <= 10.0 and margin >= 22.0 and avg_m >= 25.0:
                    raw_rem *= 0.55
                    blowout_note = f"Blowout risk ({int(margin)}-pt margin)"
                elif rem_game_min <= 6.0 and margin >= 18.0 and avg_m >= 25.0:
                    raw_rem *= 0.65
                    blowout_note = f"Blowout risk ({int(margin)}-pt margin)"

            est_rem_minutes = round(max(0.0, raw_rem), 1)
    elif sp == "MLB" and stat_type in ("pitching_outs", "pitcher_strikeouts", "earned_runs", "hits_allowed", "pitcher_walks"):
        # MLB starting pitcher innings pitched vs ~5.5 avg IP
        avg_minutes = 5.5
        avg_min_source = "starter_ip"
        mp = float(minutes_played or 0.0)
        minutes_pct_of_avg = round((mp / 5.5) * 100.0, 1)
        est_rem_minutes = 0.0 if state == "final" else (5.5 if state == "pre" else round(max(0.0, min(rem_game_min, 5.5 - mp)), 1))

    # Prior expected full-game stat (blend prop line 70% + season avg 30%)
    prior_mean = (0.70 * line_val + 0.30 * float(season_stat_avg)) if season_stat_avg is not None else max(0.35, line_val)

    # Compute Win Probability %
    win_prob: Optional[float] = None
    projected_final: Optional[float] = None
    prob_status = "LIVE"

    if state == "pre":
        prob_status = "PRE-GAME"
        base_p = 52.4
        if dk_edge_pct is not None:
            base_p = max(35.0, min(72.0, 50.0 + float(dk_edge_pct) * 0.85))
        elif season_stat_avg is not None and line_val > 0:
            diff_ratio = (float(season_stat_avg) - line_val) / max(1.5, math.sqrt(line_val))
            adj = max(-10.0, min(10.0, diff_ratio * 6.0))
            base_p = 52.0 + (adj if direction == "OVER" else -adj)
        win_prob = round(base_p, 1)
        projected_final = round(prior_mean, 1)

    elif cur_val is not None and state == "final":
        prob_status = "FINAL"
        projected_final = cur_val
        if direction == "OVER":
            win_prob = 100.0 if cur_val > line_val else (50.0 if cur_val == line_val else 0.0)
        else:
            win_prob = 100.0 if cur_val < line_val else (50.0 if cur_val == line_val else 0.0)

    elif cur_val is not None and state == "live":
        # Check already-settled non-reversible thresholds first!
        if stat_type in NON_REVERSIBLE_STATS:
            if direction == "OVER" and cur_val > line_val:
                win_prob = 100.0
                prob_status = "CASHED LIVE"
            elif direction == "UNDER" and cur_val > line_val:
                win_prob = 0.0
                prob_status = "BUSTED LIVE"

        # Expected remaining stat production `lam_rem`
        if has_player_minutes and avg_minutes and est_rem_minutes is not None:
            mp = float(minutes_played or 0.0)
            avg_m = float(avg_minutes)
            k_prior = prior_mean / max(avg_m, 5.0)
            m0 = 1.5 * avg_m
            k_post = (k_prior * m0 + cur_val) / (m0 + mp)
            lam_rem = max(0.0, k_post * est_rem_minutes)
        elif sp == "MLB" and avg_min_source == "starter_ip" and est_rem_minutes is not None:
            mp = float(minutes_played or 0.0)
            k_prior = prior_mean / 5.5
            k_post = (k_prior * 8.0 + cur_val) / (8.0 + mp)
            lam_rem = max(0.0, k_post * est_rem_minutes)
        else:
            el_frac = max(0.0, 1.0 - frac_game_rem)
            # Empirical Bayes blend over team game clock fraction
            k_post_game = (prior_mean * 1.5 + cur_val) / (1.5 + el_frac)
            lam_rem = max(0.0, k_post_game * frac_game_rem)

        projected_final = round(cur_val + lam_rem, 2 if line_val <= 3.5 else 1)

        if win_prob is None:
            if stat_type in DISCRETE_POISSON_STATS:
                # Exact Poisson tail probability
                max_add_for_under = int(math.floor(line_val - cur_val - 1e-9)) if is_half_line else int(math.floor(line_val - cur_val - 1.0 + 1e-9))
                p_under = _poisson_cdf(max_add_for_under, lam_rem)
                p_push = 0.0
                if not is_half_line:
                    exact_push_add = int(round(line_val - cur_val))
                    if exact_push_add >= 0:
                        p_push = _poisson_cdf(exact_push_add, lam_rem) - _poisson_cdf(exact_push_add - 1, lam_rem)
                p_over = max(0.0, 1.0 - p_under - p_push)
                raw_p = (p_over + 0.5 * p_push) if direction == "OVER" else (p_under + 0.5 * p_push)
                win_prob = round(max(0.5, min(99.5, raw_p * 100.0)), 1)
            else:
                # Overdispersed Normal (Basketball Points/PRA, Goalie Saves, Pitching Outs, Football Yards)
                if stat_type in ("passing_yards", "rushing_yards", "receiving_yards", "rush_rec_yards"):
                    base_sd = 58.0 if stat_type == "passing_yards" else 28.0
                    sd_rem = max(4.0, base_sd * math.sqrt(max(0.03, frac_game_rem)))
                    thresh = line_val
                else:
                    disp_mult = 1.85 if stat_type == "points" else 1.65
                    sd_rem = max(0.65, math.sqrt(disp_mult * max(0.15, lam_rem)))
                    thresh = line_val

                rem_needed = thresh - cur_val
                p_under = _normal_cdf(rem_needed, lam_rem, sd_rem)
                p_over = 1.0 - p_under
                raw_p = p_over if direction == "OVER" else p_under
                win_prob = round(max(0.5, min(99.5, raw_p * 100.0)), 1)

    # Build human-friendly goal meter bar % and status text
    meter_pct = 0.0
    meter_tone = "blue"
    goal_progress_label = ""
    goal_remaining_label = ""

    if cur_val is not None:
        if direction == "OVER":
            denom = goal_target if goal_target > 0 else max(0.5, line_val)
            meter_pct = round(max(0.0, min(100.0, (cur_val / denom) * 100.0)), 1)
            needed = max(0.0, goal_target - cur_val) if is_discrete else max(0.0, round(line_val - cur_val + 0.5, 1))
            goal_progress_label = f"{_fmt_num(cur_val)} / {_fmt_num(goal_target if is_discrete else line_val)} {leg['stat_label']}"
            if cur_val > line_val:
                meter_tone = "green"
                goal_remaining_label = f"✅ Goal cleared! ({_fmt_num(cur_val)} vs O {_fmt_num(line_val)})"
            elif state == "final":
                meter_tone = "red"
                goal_remaining_label = f"❌ Missed by {_fmt_num(needed)} (Final {_fmt_num(cur_val)})"
            elif state == "pre":
                meter_tone = "blue"
                goal_remaining_label = f"Needs {_fmt_num(goal_target)} {leg['stat_label']} to cash"
            else:
                meter_tone = "green" if (win_prob or 50) >= 60 else ("amber" if (win_prob or 50) >= 38 else "red")
                goal_remaining_label = f"Needs {_fmt_num(needed)} more to reach {_fmt_num(goal_target)}"
        else:
            # UNDER meter: shows ceiling usage (`cur_val` out of `line_val`)
            denom = max(0.5, line_val)
            meter_pct = round(max(0.0, min(100.0, (cur_val / denom) * 100.0)), 1)
            max_allow = goal_target
            room = max_allow - cur_val
            goal_progress_label = f"{_fmt_num(cur_val)} / {_fmt_num(line_val)} Under Limit"
            if cur_val > line_val:
                meter_pct = 100.0
                meter_tone = "red"
                goal_remaining_label = f"❌ Over Under-limit ({_fmt_num(cur_val)} vs U {_fmt_num(line_val)})"
            elif state == "final":
                meter_tone = "green"
                goal_remaining_label = f"✅ Stayed Under! ({_fmt_num(cur_val)} vs U {_fmt_num(line_val)})"
            elif state == "pre":
                meter_tone = "green"
                goal_remaining_label = f"Max allowed: {_fmt_num(max_allow)} {leg['stat_label']} to cash"
            else:
                meter_tone = "green" if (win_prob or 50) >= 60 else ("amber" if (win_prob or 50) >= 38 else "red")
                if is_discrete:
                    goal_remaining_label = (
                        f"At max allowed ({_fmt_num(cur_val)}/{_fmt_num(max_allow)} — 0 room left)"
                        if room <= 0
                        else f"Room left: up to {_fmt_num(room)} more allowed (max {_fmt_num(max_allow)})"
                    )
                else:
                    goal_remaining_label = f"Cushion left: {_fmt_num(max(0.0, round(line_val - cur_val, 1)))} {leg['stat_label']}"

    prob_tone = "green" if (win_prob or 0) >= 62 else ("amber" if (win_prob or 0) >= 40 else "red")
    unit_lbl = "IP" if avg_min_source == "starter_ip" else ("TOI" if sp == "NHL" else "MIN")

    return {
        "player_name": (box_player or {}).get("display_name") or leg["player_name"],
        "team_name": (box_player or {}).get("team_name") or "",
        "starter": bool((box_player or {}).get("starter")),
        "stat_type": stat_type,
        "stat_label": leg["stat_label"],
        "direction": direction,
        "line_value": line_val,
        "goal_target": goal_target,
        "current_value": cur_val,
        "current_display": _fmt_num(cur_val) if cur_val is not None else "-",
        "line_display": _fmt_num(line_val),
        "projected_final": projected_final,
        "projected_final_display": _fmt_num(projected_final) if projected_final is not None else "-",
        "season_stat_avg": season_stat_avg,
        "meter_pct": meter_pct,
        "meter_tone": meter_tone,
        "goal_progress_label": goal_progress_label,
        "goal_remaining_label": goal_remaining_label,
        "win_prob": win_prob,
        "win_prob_display": f"{win_prob:.1f}%" if win_prob is not None else "-",
        "prob_tone": prob_tone,
        "prob_status": prob_status,
        "has_player_minutes": bool(has_player_minutes or avg_min_source == "starter_ip"),
        "minutes_unit": unit_lbl,
        "minutes_played": minutes_played,
        "minutes_played_display": _fmt_num(minutes_played) if minutes_played is not None else "-",
        "avg_minutes": avg_minutes,
        "avg_minutes_display": _fmt_num(avg_minutes) if avg_minutes is not None else "-",
        "avg_minutes_source": avg_min_source,
        "minutes_pct_of_avg": minutes_pct_of_avg,
        "minutes_bar_pct": min(100.0, minutes_pct_of_avg) if minutes_pct_of_avg is not None else 0.0,
        "est_rem_minutes": est_rem_minutes,
        "est_rem_minutes_display": _fmt_num(est_rem_minutes) if est_rem_minutes is not None else "-",
        "blowout_note": blowout_note,
        "boxscore_matched": box_player is not None,
    }


def build_prop_live_telemetry(
    pick: Any,
    game_row: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Master builder for `prop_analysis.html` live goal progress meter, minutes vs avg tracker,
    live game clock / on-pace / fresh live line, and live prop Win Probability %.
    """
    mid = int(getattr(pick, "mid", None) or (pick.get("mid") if isinstance(pick, dict) else 0) or 0)
    sd_id = int(getattr(pick, "sports_data_id", None) or (pick.get("sports_data_id") if isinstance(pick, dict) else 0) or (game_row or {}).get("id") or 0)
    cache_key = f"prop:{mid}:{sd_id}"
    now = time.time()
    with _CACHE_LOCK:
        cached = _PROP_TELEMETRY_CACHE.get(cache_key)
        if not force_refresh and cached and (now - cached["ts"]) <= LIVE_TTL_SECONDS:
            return cached["payload"]

    db_game = fetch_fresh_game_row_from_db(sd_id) if sd_id > 0 else {}
    merged_game = {**(game_row or {}), **db_game}

    raw_sport = (
        merged_game.get("sport")
        or getattr(pick, "sport", None)
        or (pick.get("sport") if isinstance(pick, dict) else "")
        or ""
    )
    if str(raw_sport).upper() == "JD":
        raw_sport = merged_game.get("sport") or "NHL"
    sport = _normalize_sport(raw_sport)

    home_team = str(merged_game.get("home_team") or "")
    away_team = str(merged_game.get("away_team") or "")

    game_tel = build_game_live_telemetry(
        game_row=merged_game,
        sports_data_id=sd_id,
        force_refresh=force_refresh,
    ) if (sd_id > 0 or (home_team and away_team)) else {
        "sports_data_id": sd_id,
        "sport": sport,
        "home_team": home_team,
        "away_team": away_team,
        "state": "pre",
        "is_live": False,
        "is_final": False,
        "away_score": None,
        "home_score": None,
        "score_display": "",
        "clock_display": "Unavailable",
        "time_left_display": "-",
        "minutes_elapsed": 0.0,
        "minutes_remaining": 48.0,
        "total_reg_minutes": 48.0,
        "pct_elapsed": 0.0,
        "pct_remaining": 100.0,
        "on_pace_headline": "",
        "on_pace_subtext": "",
        "live_odds": {"available": False},
        "espn_event_id": None,
        "fetched_at": datetime.now().strftime("%I:%M:%S %p").lstrip("0"),
    }

    legs = parse_prop_legs(pick, sport=sport, home_team=home_team, away_team=away_team)
    espn_event_id = game_tel.get("espn_event_id")
    summary = (
        _fetch_espn_summary(sport, espn_event_id, is_final=bool(game_tel.get("is_final")), force_refresh=force_refresh)
        if espn_event_id
        else {}
    )

    dk_edge = _safe_float(getattr(pick, "dk_edge_pct", None) if not isinstance(pick, dict) else pick.get("dk_edge_pct"))
    leg_results: List[Dict[str, Any]] = []
    for leg in legs:
        box_p = _extract_player_live_boxscore(summary, sport=sport, player_name=leg["player_name"]) if summary else None
        ath_id = (box_p or {}).get("athlete_id")
        season_info = _extract_athlete_season_averages(
            sport=sport,
            athlete_id=ath_id,
            starter=bool((box_p or {}).get("starter", True)),
        )
        leg_res = _compute_leg_meter_and_probability(
            leg=leg,
            sport=sport,
            game_tel=game_tel,
            box_player=box_p,
            season_info=season_info,
            dk_edge_pct=dk_edge if len(legs) == 1 else None,
        )
        leg_results.append(leg_res)

    primary_leg = leg_results[0] if leg_results else None
    combined_win_prob: Optional[float] = None
    if len(leg_results) == 1 and primary_leg:
        combined_win_prob = primary_leg.get("win_prob")
    elif len(leg_results) >= 2 and all(l.get("win_prob") is not None for l in leg_results):
        prod = 1.0
        for l in leg_results:
            prod *= (float(l["win_prob"]) / 100.0)
        combined_win_prob = round(prod * 100.0, 1)

    payload = {
        "supported": bool(leg_results),
        "mid": mid,
        "sports_data_id": sd_id,
        "sport": sport,
        "is_multi_leg": len(leg_results) > 1,
        "legs": leg_results,
        "primary": primary_leg,
        "combined_win_prob": combined_win_prob,
        "combined_win_prob_display": f"{combined_win_prob:.1f}%" if combined_win_prob is not None else "-",
        "combined_prob_tone": (
            "green" if (combined_win_prob or 0) >= 62 else ("amber" if (combined_win_prob or 0) >= 40 else "red")
        ),
        "game": game_tel,
        "fetched_at": datetime.now().strftime("%I:%M:%S %p").lstrip("0"),
    }

    with _CACHE_LOCK:
        _PROP_TELEMETRY_CACHE[cache_key] = {"ts": now, "payload": payload}
    return payload


def extract_live_inplay_advantage_telemetry(
    game_row: Dict[str, Any],
    game_tel: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
) -> Dict[str, Any]:
    """
    Extracts live in-game boxscore telemetry for the Live In-Play Gemini Assistant:
      1. Team Shot Quality & 3PT/FG Shooting Luck Variance (NBA/CBB/WNBA)
      2. Starter Foul Trouble, Minutes Played & Usage Shifts for Post-Tip Live Player Props
      3. NHL Intermission Score-Effects, Shot Share, and Rule Matches (NHL-DT-1..4)
    """
    if game_tel is None:
        game_tel = build_game_live_telemetry(game_row=game_row, force_refresh=force_refresh)

    sport = _normalize_sport(game_row.get("sport") or game_tel.get("sport") or "")
    home_team = str(game_row.get("home_team") or game_tel.get("home_team") or "Home")
    away_team = str(game_row.get("away_team") or game_tel.get("away_team") or "Away")
    espn_event_id = game_tel.get("espn_event_id")

    result: Dict[str, Any] = {
        "sport": sport,
        "shot_quality_summary": "",
        "foul_trouble_alerts": [],
        "nhl_intermission_triggers": [],
        "live_prop_angles": [],
        "top_players_live": [],
    }

    away_sc = _safe_float(game_tel.get("away_score") if game_tel.get("away_score") is not None else game_row.get("away_score"))
    home_sc = _safe_float(game_tel.get("home_score") if game_tel.get("home_score") is not None else game_row.get("home_score"))
    clock_str = str((game_tel.get("time") or {}).get("clock_display") or game_row.get("live_clock") or "").strip()
    pct_elapsed = _safe_float((game_tel.get("time") or {}).get("pct_elapsed")) or 0.0

    # Evaluate NHL Intermission / Score-State Rules even if ESPN boxscore isn't attached yet
    if sport == "NHL" and away_sc is not None and home_sc is not None:
        comb_goals = int(round(away_sc + home_sc))
        margin = abs(int(round(home_sc - away_sc)))
        trailing_team = away_team if away_sc < home_sc else (home_team if home_sc < away_sc else None)
        leading_team = home_team if home_sc > away_sc else (away_team if away_sc > home_sc else None)
        clk_low = clock_str.lower()
        is_p1_late_or_int1 = ("1st" in clk_low and any(x in clk_low for x in ("00:00", "end", "int", "01:", "02:", "03:", "04:", "05:"))) or ("2nd • 20:00" in clk_low)
        is_p2_late_or_int2_or_p3 = ("2nd" in clk_low and any(x in clk_low for x in ("00:00", "end", "int"))) or ("3rd" in clk_low)

        if margin == 1 and trailing_team and (is_p1_late_or_int1 or "2nd" in clk_low):
            result["nhl_intermission_triggers"].append(
                f"NHL-DT-1 Candidate (1st INT 0-1 Comeback ML, +20.3% ROI): {trailing_team} trails by 1 goal ({int(away_sc)}-{int(home_sc)} @ {clock_str}). Check pre-game sharp/KNN ML floor ([B] >= 36 or Circa ML cash >= 55%) + P1 shot/xG surge."
            )
        if margin == 2 and trailing_team and (is_p1_late_or_int1 or "2nd" in clk_low):
            result["nhl_intermission_triggers"].append(
                f"NHL-DT-2 Active Window (1st INT 0-2 Deficit Score-Effects +1.5 Puckline, 52.3% Win, +19.7% ROI): {trailing_team} trails by 2 ({int(away_sc)}-{int(home_sc)} @ {clock_str}). 2-goal P1 leaders retreat into passive P2 prevent shell—look at {trailing_team} Live +1.5/+2.5 Puckline or {trailing_team} skater SOG Overs."
            )
        if comb_goals == 1 and (is_p1_late_or_int1 or "2nd" in clk_low):
            result["nhl_intermission_triggers"].append(
                f"NHL-DT-3 Candidate (1st INT 1-0 High-Danger Siege OVER, 59.8% Win, +14.1% ROI): Score is {int(away_sc)}-{int(home_sc)} ({clock_str}), breaking the 0-0 neutral-zone trap."
            )
        if margin >= 3 and comb_goals >= 4 and is_p2_late_or_int2_or_p3:
            result["nhl_intermission_triggers"].append(
                f"NHL-DT-4 TRIGGERED (2nd INT / P3 3+ Goal Blowout Clock-Kill UNDER, 59.4% Win, +13.4% ROI across 175 plays): {leading_team} leads by {margin} ({int(away_sc)}-{int(home_sc)} @ {clock_str}, {comb_goals} goals scored). 3+ goal P3 margin eliminates OT/SO (~0.23g) & 6v5 empty-net pulls (~0.32g) as coaches roll depth lines to bleed the clock -> Live Total UNDER edge."
            )

    if not espn_event_id:
        return result

    summary = _fetch_espn_summary(sport, espn_event_id, is_final=False, force_refresh=force_refresh)
    if not summary:
        return result

    box = summary.get("boxscore") or {}
    teams_box = box.get("teams") or []
    players_box = box.get("players") or []

    def _parse_made_att(s: str) -> Tuple[int, int]:
        m = re.match(r"^\s*(\d+)\s*[-/]\s*(\d+)\s*$", str(s or ""))
        if m:
            return int(m.group(1)), int(m.group(2))
        return 0, 0

    # 1. Team-level shooting & shot quality stats
    if sport in ("NBA", "CBB", "WNBA") and teams_box:
        exp_3pt_rate = 0.36 if sport == "NBA" else 0.34
        team_sq_parts = []
        luck_by_team: List[Tuple[str, float, str]] = []
        for tb in teams_box:
            t_disp = ((tb.get("team") or {}).get("shortDisplayName") or (tb.get("team") or {}).get("displayName") or "").strip()
            s_dict = {str(st.get("name") or "").lower(): str(st.get("displayValue") or "") for st in (tb.get("statistics") or [])}
            fg_str = s_dict.get("fieldgoalsmade-fieldgoalsattempted") or s_dict.get("fg") or ""
            fg_pct = s_dict.get("fieldgoalpct") or ""
            tp_str = s_dict.get("threepointfieldgoalsmade-threepointfieldgoalsattempted") or s_dict.get("3pt") or ""
            tp_pct = s_dict.get("threepointfieldgoalpct") or ""
            ft_str = s_dict.get("freethrowsmade-freethrowsattempted") or s_dict.get("ft") or ""
            tov_str = s_dict.get("turnovers") or s_dict.get("totalturnovers") or ""
            reb_str = s_dict.get("totalrebounds") or ""
            tp_m, tp_a = _parse_made_att(tp_str)
            luck_pts = round((tp_m - (tp_a * exp_3pt_rate)) * 3.0, 1) if tp_a >= 4 else 0.0
            luck_by_team.append((t_disp, luck_pts, f"{tp_str} ({tp_pct}%)"))
            team_sq_parts.append(
                f"{t_disp}: FG {fg_str} ({fg_pct}%), 3PT {tp_str} ({tp_pct}%, 3PT Luck {luck_pts:+.1f} pts), FT {ft_str}, REB {reb_str}, TOV {tov_str}"
            )
        if len(luck_by_team) == 2:
            t1, l1, _ = luck_by_team[0]
            t2, l2, _ = luck_by_team[1]
            net_swing = round(l1 - l2, 1)
            if abs(net_swing) >= 6.0:
                hot_t = t1 if net_swing > 0 else t2
                cold_t = t2 if net_swing > 0 else t1
                team_sq_parts.append(
                    f"⚡ SHOT QUALITY VARIANCE ALERT (NBA-SQ-LIVE Rule, 87.5% ATS Win): {hot_t} has +{abs(net_swing):.1f} pts of 3PT shooting luck over {cold_t} -> regression favors {cold_t} Live Spread / Total adjustment."
                )
        result["shot_quality_summary"] = " | ".join(team_sq_parts)

    elif sport == "NHL" and teams_box:
        nhl_parts = []
        sog_by_team: List[Tuple[str, int]] = []
        for tb in teams_box:
            t_disp = ((tb.get("team") or {}).get("shortDisplayName") or (tb.get("team") or {}).get("displayName") or "").strip()
            s_dict = {str(st.get("name") or "").lower(): str(st.get("displayValue") or "") for st in (tb.get("statistics") or [])}
            sog_val = _safe_int(s_dict.get("shots") or s_dict.get("shotstotal")) or 0
            pp_str = s_dict.get("powerplaygoals-powerplayopportunities") or s_dict.get("powerplay") or ""
            pim_str = s_dict.get("penaltyminutes") or ""
            fo_pct = s_dict.get("faceoffwinpercent") or ""
            sog_by_team.append((t_disp, sog_val))
            nhl_parts.append(f"{t_disp}: {sog_val} SOG, PP {pp_str}, PIM {pim_str}, FO% {fo_pct}")
        if len(sog_by_team) == 2 and (sog_by_team[0][1] + sog_by_team[1][1]) > 0:
            tot_sog = sog_by_team[0][1] + sog_by_team[1][1]
            sh0 = round(100.0 * sog_by_team[0][1] / tot_sog, 1)
            sh1 = round(100.0 * sog_by_team[1][1] / tot_sog, 1)
            nhl_parts.append(f"Shot Share: {sog_by_team[0][0]} {sh0}% vs {sog_by_team[1][0]} {sh1}% ({tot_sog} combined SOG)")
        result["shot_quality_summary"] = " | ".join(nhl_parts)

    # 2. Player-level Starter Foul Trouble & Post-Tip Live Prop Angles
    if sport in ("NBA", "CBB", "WNBA") and players_box:
        is_first_half = pct_elapsed <= 52.0 or "1st" in clock_str.lower() or "2nd" in clock_str.lower() or "half" in clock_str.lower()
        foul_thresh = 2 if (pct_elapsed <= 26.0 and sport == "NBA") else (3 if is_first_half else 4)

        for tb in players_box:
            t_disp = ((tb.get("team") or {}).get("shortDisplayName") or (tb.get("team") or {}).get("displayName") or "").strip()
            for sg in tb.get("statistics") or []:
                labels = [str(x).upper() for x in (sg.get("labels") or sg.get("names") or [])]
                for entry in sg.get("athletes") or []:
                    if entry.get("didNotPlay"):
                        continue
                    ath = entry.get("athlete") or {}
                    p_name = ath.get("shortName") or ath.get("displayName") or ""
                    is_starter = bool(entry.get("starter"))
                    vals = [str(x) for x in (entry.get("stats") or [])]
                    if not vals:
                        continue
                    lmap = dict(zip(labels, vals))
                    mins = _parse_toi_or_min(lmap.get("MIN")) or 0.0
                    pts = int(_safe_float(lmap.get("PTS")) or 0)
                    reb = int(_safe_float(lmap.get("REB")) or 0)
                    ast = int(_safe_float(lmap.get("AST")) or 0)
                    pf = int(_safe_float(lmap.get("PF")) or 0)
                    fg_s = lmap.get("FG", "")
                    tp_s = lmap.get("3PT", "")
                    fg_m, fg_a = _parse_made_att(fg_s)

                    if is_starter and pf >= foul_thresh:
                        foul_msg = f"{p_name} ({t_disp} Starter): {pf} PF in {mins:.0f} MIN ({pts}p/{reb}r/{ast}a @ {clock_str})"
                        result["foul_trouble_alerts"].append(foul_msg)
                        result["live_prop_angles"].append(
                            f"Foul-Trouble Prop Angle: {p_name} ({t_disp}) has {pf} fouls ({mins:.0f} MIN) -> look at {p_name} Live Points/PRA UNDER (bench rotation risk + passive defense) or secondary {t_disp} teammate usage OVER."
                        )

                    if is_starter and fg_a >= 7 and (fg_m / max(1, fg_a)) <= 0.25 and mins >= 12:
                        result["live_prop_angles"].append(
                            f"Buy-Low Volume Prop Angle: {p_name} ({t_disp} Starter) has high shot volume ({fg_s} FG, {tp_s} 3PT in {mins:.0f} MIN) with {pts} PTS -> candidate for discounted Live Points OVER if game stays competitive."
                        )

                    if mins >= 10 or pts >= 8:
                        result["top_players_live"].append((pts + reb + ast, f"{p_name} ({t_disp}{'*' if is_starter else ''}): {pts}p/{reb}r/{ast}a, {fg_s} FG, {pf} PF ({mins:.0f}m)"))

        result["top_players_live"].sort(key=lambda x: x[0], reverse=True)
        result["top_players_live"] = [x[1] for x in result["top_players_live"][:8]]

    elif sport == "NHL" and players_box:
        skater_rows = []
        for tb in players_box:
            t_disp = ((tb.get("team") or {}).get("shortDisplayName") or (tb.get("team") or {}).get("displayName") or "").strip()
            for sg in tb.get("statistics") or []:
                grp_name = str(sg.get("name") or "").lower()
                labels = [str(x).upper() for x in (sg.get("labels") or sg.get("names") or [])]
                keys = [str(x) for x in (sg.get("keys") or [])]
                for entry in sg.get("athletes") or []:
                    ath = entry.get("athlete") or {}
                    p_name = ath.get("shortName") or ath.get("displayName") or ""
                    vals = [str(x) for x in (entry.get("stats") or [])]
                    if not vals or "goalie" in grp_name:
                        continue
                    kmap = dict(zip(keys, vals))
                    lmap = dict(zip(labels, vals))
                    sog = int(_safe_float(kmap.get("shotsTotal") or lmap.get("S")) or 0)
                    g = int(_safe_float(kmap.get("goals") or lmap.get("G")) or 0)
                    a = int(_safe_float(kmap.get("assists") or lmap.get("A")) or 0)
                    toi = _parse_toi_or_min(kmap.get("timeOnIce") or lmap.get("TOI")) or 0.0
                    if sog >= 2 or (g + a) >= 1 or toi >= 10.0:
                        skater_rows.append((sog * 10 + toi, f"{p_name} ({t_disp}): {sog} SOG, {g}G/{a}A ({toi:.1f} TOI)"))
        skater_rows.sort(key=lambda x: x[0], reverse=True)
        result["top_players_live"] = [x[1] for x in skater_rows[:8]]

    return result

