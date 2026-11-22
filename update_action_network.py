#!/usr/bin/env python3
"""
update_action_network.py

Free Action Network v2 Scoreboard JSON pipeline (`https://api.actionnetwork.com/web/v2/scoreboard/...`)
that requires zero subscription, API key, or headless browser:

1. **Seeds new pre-game matches** for **Soccer (`SOC`)**, **Tennis (`TEN`)**, and **UFC (`UFC`)**
   (plus optional `--seed-major` fallback for `NFL, CFB, NBA, CBB, NHL, MLB, WNBA`) with verified
   Eastern kickoff times (`start_time_confirmed = TRUE`), canonical team names, and pre-game lines/juice.
2. **Records Action Network Tickets % & Cash (Money) %** across **all sports** (`NFL`, `CFB`, `NBA`,
   `CBB`, `NHL`, `MLB`, `WNBA`, `SOC`, `TEN`, `UFC`) into the legacy Action Network columns:
   - Spread: `tickets_a`, `cash_a`, `gap_a` (`AWAY %`, `gap_a = tickets_a - cash_a`, matching 2020 schema)
   - Moneyline: `tickets_a_ml`, `cash_a_ml` (`AWAY %`, 2-way normalized excluding Draw for 3-way Soccer ML)
   - Total: `tickets_a_t`, `cash_a_t` (`OVER %`)
3. **Strictly freezes splits at `T-0` (kickoff, `grace_minutes=0`)**:
   - Action Network mixes live betting handle into `bet_info` once a game starts.
   - Splits are ONLY written when Action Network `game["status"] == "scheduled"` AND current Eastern time
     is strictly before scheduled kickoff (`now_et < game_dt`) AND SQL `kickoff_cutoff` (`grace_minutes=0`)
     confirms the game has not started. Once a game kicks off, its pre-game `T-0` snapshot is locked permanently.
"""

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

import psycopg2
import requests

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))


def _load_dotenv() -> None:
    for fname in (".env.local", ".env", "env.txt"):
        p = REPO_DIR / fname
        if not p.is_file():
            continue
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k:
                    os.environ.setdefault(k, v)
        except Exception:
            pass


_load_dotenv()

from dk_splits_db import ensure_action_columns  # noqa: E402
from kickoff_cutoff import freeze_split_col_sql, is_kicked_off_py  # noqa: E402
from update_covers import (  # noqa: E402
    CoversTeamResolver,
    find_existing_game_in_db,
    norm_alnum_team,
)

NY_TZ = ZoneInfo("America/New_York")
UTC_TZ = ZoneInfo("UTC")

DB_DSN = os.environ.get(
    "SPORTS_DB_DSN",
    "dbname='sports' user='postgres' host='localhost' port='5432'",
)

BOOK_IDS_PARAM = "15,30,76,75,123,68,69,71"
LINE_BOOK_PRIORITY = ("68", "15", "75", "69", "30", "76", "123", "71")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://www.actionnetwork.com",
    "Referer": "https://www.actionnetwork.com/",
}

# League scoreboard endpoints per canonical Betsy sport code
SPORT_SCOREBOARD_SPECS: Dict[str, List[Tuple[str, Dict[str, str]]]] = {
    "NFL": [("nfl", {})],
    "CFB": [("ncaaf", {"division": "FBS"}), ("ncaaf", {"division": "FCS"})],
    "NBA": [("nba", {})],
    "CBB": [("ncaab", {"division": "D1"})],
    "NHL": [("nhl", {})],
    "MLB": [("mlb", {})],
    "WNBA": [("wnba", {})],
    "SOC": [
        ("soccer", {}),
        ("epl", {}),
        ("mls", {}),
        ("laliga", {}),
        ("seriea", {}),
        ("bundesliga", {}),
        ("ligue1", {}),
        ("champions", {}),
        ("europa", {}),
    ],
    "TEN": [
        ("tennis", {}),
        ("atp", {}),
        ("wta", {}),
    ],
    "UFC": [
        ("ufc", {}),
    ],
}

DEFAULT_SPORTS_ORDER = ("SOC", "TEN", "UFC", "NFL", "CFB", "NBA", "CBB", "NHL", "MLB", "WNBA")
DEFAULT_SEED_SPORTS = {"SOC", "TEN", "UFC"}

SOC_COMMON_ALIAS_MAP: Dict[str, str] = {
    "MANCHESTER UNITED": "Man Utd",
    "MANCHESTER UTD": "Man Utd",
    "MANCHESTER CITY": "Man City",
    "TOTTENHAM HOTSPUR": "Tottenham",
    "NEWCASTLE UNITED": "Newcastle",
    "WEST HAM UNITED": "West Ham",
    "WOLVERHAMPTON WANDERERS": "Wolves",
    "WOLVERHAMPTON": "Wolves",
    "NOTTINGHAM FOREST": "Nottm Forest",
    "BRIGHTON & HOVE ALBION": "Brighton",
    "BRIGHTON AND HOVE ALBION": "Brighton",
    "LEICESTER CITY": "Leicester",
    "IPSWICH TOWN": "Ipswich",
    "LEEDS UNITED": "Leeds",
    "PARIS SAINT GERMAIN": "PSG",
    "PARIS SAINT-GERMAIN": "PSG",
    "PARIS SG": "PSG",
    "BAYERN MUNICH": "Bayern Munich",
    "BAYER LEVERKUSEN": "Leverkusen",
    "BORUSSIA DORTMUND": "Dortmund",
    "BORUSSIA MONCHENGLADBACH": "Monchengladbach",
    "EINTRACHT FRANKFURT": "Eintracht Frankfurt",
    "RB LEIPZIG": "RB Leipzig",
    "INTER MILAN": "Inter",
    "INTERNAZIONALE": "Inter",
    "HELLAS VERONA": "Verona",
    "SPORTING CP": "Sporting Lisbon",
    "ATLETICO MADRID": "Atletico Madrid",
    "ATHLETIC BILBAO": "Athletic Bilbao",
    "RAYO VALLECANO": "Vallecano",
    "DEPORTIVO ALAVES": "Alaves",
    "REAL VALLADOLID": "Valladolid",
}


def strip_soccer_club_affixes(name: str) -> str:
    """Strips generic club prefixes/suffixes (FC, CF, SC, AFC) for fuzzy matching while keeping core identity."""
    if not name:
        return ""
    s = str(name).strip()
    if s.upper() in SOC_COMMON_ALIAS_MAP:
        return SOC_COMMON_ALIAS_MAP[s.upper()]
    # Strip trailing FC / CF / SC / AFC (but don't strip 'United' or 'City' when needed for Man Utd / Man City)
    s2 = re.sub(r"\b(?:F\.?C\.?|C\.?F\.?|S\.?C\.?|A\.?F\.?C\.?)\b", "", s, flags=re.IGNORECASE)
    s2 = re.sub(r"\s{2,}", " ", s2).strip(" -.")
    if s2.upper() in SOC_COMMON_ALIAS_MAP:
        return SOC_COMMON_ALIAS_MAP[s2.upper()]
    return s2 or s


def parse_action_utc_start(start_str: Optional[str]) -> Tuple[Optional[dt.datetime], bool]:
    """Converts Action Network ISO8601 UTC `start_time` into naive `America/New_York` datetime."""
    if not start_str:
        return None, False
    try:
        s = str(start_str).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt_aware = dt.datetime.fromisoformat(s)
        if dt_aware.tzinfo is None:
            dt_aware = dt_aware.replace(tzinfo=UTC_TZ)
        dt_ny = dt_aware.astimezone(NY_TZ).replace(tzinfo=None)
        return dt_ny, (dt_ny.time() != dt.time(0, 0))
    except Exception:
        return None, False


def _safe_pct(outcome: Dict[str, Any], kind: str) -> Optional[int]:
    """Extracts integer percent from `outcome['bet_info'][kind]['percent']` (`kind` in `'tickets'`, `'money'`)."""
    bi = outcome.get("bet_info")
    if not isinstance(bi, dict):
        return None
    sub = bi.get(kind)
    if not isinstance(sub, dict):
        return None
    val = sub.get("percent")
    if val is None:
        return None
    try:
        iv = int(round(float(val)))
        return iv if 0 <= iv <= 100 else None
    except (ValueError, TypeError):
        return None


def _safe_float(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None


def _safe_int(v: Any) -> Optional[int]:
    if v is None:
        return None
    try:
        return int(round(float(v)))
    except (ValueError, TypeError):
        return None


def _pick_best_split_pair(
    outcomes: List[Dict[str, Any]],
    side_a: str,
    side_b: str,
    side_c: Optional[str] = None,
) -> Tuple[Optional[int], Optional[int]]:
    """
    Selects the best pre-game (`is_live=False`, `is_alt_market=False`, `period='event'`) outcome pair
    from Action Network's outcome array, avoiding `is_live=True` `0%/0%` entries that often appear first.
    Returns `(side_a_tickets_pct, side_a_cash_pct)` normalized 2-way (`side_a` vs `side_b`).
    Allows `tickets` % to be returned even when `money` % is `0/0` (or vice versa).
    """
    if not outcomes:
        return None, None

    pre_outs = [
        o for o in outcomes
        if isinstance(o, dict)
        and not o.get("is_live")
        and not o.get("is_alt_market")
        and str(o.get("period") or "event").lower() == "event"
    ]
    if not pre_outs:
        return None, None

    a_list = [o for o in pre_outs if str(o.get("side") or "").lower() == side_a]
    b_list = [o for o in pre_outs if str(o.get("side") or "").lower() == side_b]
    c_list = [o for o in pre_outs if side_c and str(o.get("side") or "").lower() == side_c]
    if not a_list or not b_list:
        return None, None

    best_score = -1
    best_pair: Optional[Tuple[Optional[int], Optional[int]]] = None

    for ao in a_list:
        a_val = _safe_float(ao.get("value"))
        a_t = _safe_pct(ao, "tickets")
        a_c = _safe_pct(ao, "money")
        for bo in b_list:
            b_val = _safe_float(bo.get("value"))
            # For spread/total, match complementary/identical absolute line values when multiple lines exist
            if a_val is not None and b_val is not None and abs(abs(a_val) - abs(b_val)) > 0.01:
                continue
            b_t = _safe_pct(bo, "tickets")
            b_c = _safe_pct(bo, "money")
            d_t = _safe_pct(c_list[0], "tickets") if c_list else 0
            d_c = _safe_pct(c_list[0], "money") if c_list else 0

            tot_t = (a_t or 0) + (b_t or 0) + (d_t or 0)
            tot_c = (a_c or 0) + (b_c or 0) + (d_c or 0)

            res_t: Optional[int] = None
            res_c: Optional[int] = None
            if a_t is not None and b_t is not None and tot_t >= 90 and (a_t + b_t) > 0:
                res_t = int(round(100.0 * a_t / (a_t + b_t)))
            if a_c is not None and b_c is not None and tot_c >= 90 and (a_c + b_c) > 0:
                res_c = int(round(100.0 * a_c / (a_c + b_c)))

            if res_t is None and res_c is None:
                continue

            score = (100 if res_t is not None else 0) + (100 if res_c is not None else 0) + tot_t + tot_c
            if score > best_score:
                best_score = score
                best_pair = (res_t, res_c)

    return best_pair if best_pair is not None else (None, None)


def extract_action_splits_and_lines(game: Dict[str, Any], sport: str) -> Dict[str, Any]:
    """
    Extracts pre-game Action Network splits (from consensus book `15`, fallback `30`)
    and pre-game lines/juice (preferring DK `68`, then `15`, `75`, `69`, `30`).

    Orientation returned BEFORE DB row inversion check:
      - `tickets_a`, `cash_a`: Away % (Spread)
      - `gap_a`: `tickets_a - cash_a`
      - `tickets_a_ml`, `cash_a_ml`: Away % (Moneyline; 2-way normalized excluding Draw for 3-way Soccer ML)
      - `tickets_a_t`, `cash_a_t`: Over % (Total)
      - `num_bets`: Total tracked bets on the game (`game['num_bets']`)
      - `home_spread`, `away_spread`, `home_spread_juice`, `away_spread_juice`
      - `total_line`, `over_juice`
      - `home_ml`, `away_ml`
    """
    out: Dict[str, Any] = {
        "tickets_a": None,
        "cash_a": None,
        "gap_a": None,
        "tickets_a_ml": None,
        "cash_a_ml": None,
        "tickets_a_t": None,
        "cash_a_t": None,
        "num_bets": _safe_int(game.get("num_bets")),
        "home_spread": None,
        "away_spread": None,
        "home_spread_juice": None,
        "away_spread_juice": None,
        "total_line": None,
        "over_juice": None,
        "home_ml": None,
        "away_ml": None,
    }
    markets = game.get("markets")
    if not isinstance(markets, dict) or not markets:
        return out

    # 1. Extract public tickets % and cash (money) % from book 15 (fallback 30)
    for b_id in ("15", "30"):
        ev_cand = (markets.get(b_id) or {}).get("event")
        if not isinstance(ev_cand, dict) or not ev_cand:
            continue

        if out["tickets_a"] is None and out["cash_a"] is None:
            a_t, a_c = _pick_best_split_pair(ev_cand.get("spread") or [], "away", "home")
            out["tickets_a"] = a_t
            out["cash_a"] = a_c
            if a_t is not None and a_c is not None:
                out["gap_a"] = a_t - a_c

        if out["tickets_a_ml"] is None and out["cash_a_ml"] is None:
            ml_t, ml_c = _pick_best_split_pair(ev_cand.get("moneyline") or [], "away", "home", side_c="draw")
            out["tickets_a_ml"] = ml_t
            out["cash_a_ml"] = ml_c

        if out["tickets_a_t"] is None and out["cash_a_t"] is None:
            o_t, o_c = _pick_best_split_pair(ev_cand.get("total") or [], "over", "under")
            out["tickets_a_t"] = o_t
            out["cash_a_t"] = o_c

    # 2. Extract pre-game (`is_live=False`) lines & juice from preferred book order (DK 68 -> Consensus 15 -> MGM 75 -> FD 69)
    for b_id in LINE_BOOK_PRIORITY:
        ev = (markets.get(b_id) or {}).get("event")
        if not isinstance(ev, dict):
            continue
        if out["home_spread"] is None and ev.get("spread"):
            pre_sp = [o for o in ev["spread"] if not o.get("is_live") and not o.get("is_alt_market")]
            h_sp = next((o for o in pre_sp if str(o.get("side")).lower() == "home" and _safe_float(o.get("value")) is not None), None)
            a_sp = next((o for o in pre_sp if str(o.get("side")).lower() == "away" and _safe_float(o.get("value")) is not None), None)
            if h_sp:
                out["home_spread"] = _safe_float(h_sp.get("value"))
                out["home_spread_juice"] = _safe_int(h_sp.get("odds"))
                if a_sp:
                    out["away_spread"] = _safe_float(a_sp.get("value"))
                    out["away_spread_juice"] = _safe_int(a_sp.get("odds"))
        if out["total_line"] is None and ev.get("total"):
            pre_tot = [o for o in ev["total"] if not o.get("is_live") and not o.get("is_alt_market")]
            ov = next((o for o in pre_tot if str(o.get("side")).lower() == "over" and _safe_float(o.get("value")) is not None), None)
            if ov:
                out["total_line"] = _safe_float(ov.get("value"))
                out["over_juice"] = _safe_int(ov.get("odds"))
        if out["home_ml"] is None and ev.get("moneyline"):
            pre_ml = [o for o in ev["moneyline"] if not o.get("is_live") and not o.get("is_alt_market")]
            h_m = next((o for o in pre_ml if str(o.get("side")).lower() == "home" and _safe_float(o.get("odds")) is not None), None)
            a_m = next((o for o in pre_ml if str(o.get("side")).lower() == "away" and _safe_float(o.get("odds")) is not None), None)
            if h_m:
                out["home_ml"] = _safe_float(h_m.get("odds"))
                if a_m:
                    out["away_ml"] = _safe_float(a_m.get("odds"))

    return out


def resolve_action_team_name(
    sport: str,
    team_obj: Dict[str, Any],
    resolver: CoversTeamResolver,
) -> Tuple[str, str]:
    """
    Returns `(canonical_team_name, raw_full_name)` for an Action Network `teams[]` entry.
    """
    full_name = str(team_obj.get("full_name") or team_obj.get("display_name") or "").strip()
    display_name = str(team_obj.get("display_name") or full_name).strip()
    short_name = str(team_obj.get("short_name") or "").strip()
    location = str(team_obj.get("location") or "").strip()
    abbr = str(team_obj.get("abbr") or "").strip()

    sp = sport.upper()
    if sp == "SOC":
        # Check recent board teams & translations first
        u_map = resolver.recent_board_teams.get("SOC", {})
        n_map = resolver.norm_board_teams.get("SOC", {})
        stripped_full = strip_soccer_club_affixes(full_name)
        stripped_disp = strip_soccer_club_affixes(display_name)
        cands = [
            SOC_COMMON_ALIAS_MAP.get(full_name.upper(), ""),
            SOC_COMMON_ALIAS_MAP.get(stripped_full.upper(), ""),
            stripped_full,
            full_name,
            stripped_disp,
            display_name,
            short_name,
        ]
        for c in cands:
            if c and c.upper() in u_map:
                return u_map[c.upper()], full_name
        for c in resolver.expand_aliases("SOC", *[x for x in cands if x]):
            if c.upper() in u_map:
                return u_map[c.upper()], full_name
        for c in cands:
            nk = norm_alnum_team(c)
            if nk and nk in n_map:
                return n_map[nk], full_name
        return (stripped_full or display_name or full_name), full_name

    if sp in ("TEN", "UFC"):
        u_map = resolver.recent_board_teams.get(sp, {})
        for c in (full_name, display_name):
            if c and c.upper() in u_map:
                return u_map[c.upper()], full_name
        return (full_name or display_name), full_name

    # Major US sports: delegate to CoversTeamResolver so names align with Covers/DK/Pikkit
    slug_guess = re.sub(r"[^a-z0-9]+", "-", full_name.lower()).strip("-")
    header_guess = location if (sp in ("NFL", "NBA", "WNBA", "NHL", "MLB") and location) else display_name
    resolved = resolver.resolve(
        sp,
        header_guess or full_name,
        nickname=short_name,
        shortname=abbr,
        slug=slug_guess,
    )
    return (resolved or full_name), full_name


def find_existing_action_game(
    cur,
    resolver: CoversTeamResolver,
    sport: str,
    game_date: dt.date,
    away_team: str,
    home_team: str,
    action_id: str,
    raw_away: str = "",
    raw_home: str = "",
) -> Tuple[Optional[Dict[str, Any]], bool, str]:
    """
    Finds an existing game in `sports.data` (or `sports.tennis` for archived `TEN` matches).
    Returns `(row_dict, is_inverted, table_name)` where `table_name` is `'sports.data'` or `'sports.tennis'`.
    """
    sp = sport.upper()

    # 1. Fast exact `action_id` lookup in sports.data
    if action_id:
        cur.execute(
            """
            SELECT id, sport, date, away_team, home_team, status, is_final, start_time_confirmed
            FROM sports.data
            WHERE action_id = %s
            ORDER BY id ASC
            LIMIT 1
            """,
            (action_id,),
        )
        r = cur.fetchone()
        if r:
            inv = (
                norm_alnum_team(r[3]) == norm_alnum_team(home_team)
                and norm_alnum_team(r[4]) == norm_alnum_team(away_team)
            )
            return {
                "id": r[0],
                "sport": r[1],
                "date": r[2],
                "away_team": r[3],
                "home_team": r[4],
                "status": r[5],
                "is_final": r[6],
                "start_time_confirmed": r[7],
            }, inv, "sports.data"

        if sp == "TEN":
            cur.execute(
                """
                SELECT id, sport, date, away_team, home_team, status, is_final, start_time_confirmed
                FROM sports.tennis
                WHERE action_id = %s
                ORDER BY id ASC
                LIMIT 1
                """,
                (action_id,),
            )
            rt = cur.fetchone()
            if rt:
                inv = (
                    norm_alnum_team(rt[3]) == norm_alnum_team(home_team)
                    and norm_alnum_team(rt[4]) == norm_alnum_team(away_team)
                )
                return {
                    "id": rt[0],
                    "sport": rt[1],
                    "date": rt[2],
                    "away_team": rt[3],
                    "home_team": rt[4],
                    "status": rt[5],
                    "is_final": rt[6],
                    "start_time_confirmed": rt[7],
                }, inv, "sports.tennis"

    # 2. Match against `sports.data` using shared Covers/Betsy alias resolver (deterministic, no slow AI subprocess)
    ex, is_inv = find_existing_game_in_db(
        cur,
        resolver,
        sport=sp,
        game_date=game_date,
        away_team=away_team,
        home_team=home_team,
        covers_id=None,
        raw_away=raw_away,
        raw_home=raw_home,
        allow_agy_name_match=False,
    )
    if ex:
        return ex, is_inv, "sports.data"

    # 3. Extra Soccer stripped-club-affix check (e.g., "Venezia FC" vs "Venezia", " Sporting CP" vs "Sporting Lisbon")
    if sp == "SOC":
        a_strip = norm_alnum_team(strip_soccer_club_affixes(raw_away or away_team))
        h_strip = norm_alnum_team(strip_soccer_club_affixes(raw_home or home_team))
        if a_strip and h_strip:
            cur.execute(
                """
                SELECT id, sport, date, away_team, home_team, status, is_final, start_time_confirmed
                FROM sports.data
                WHERE LEFT(UPPER(sport), 3) = 'SOC'
                  AND date::date BETWEEN %s::date - 1 AND %s::date + 1
                ORDER BY CASE WHEN date::date = %s::date THEN 0 ELSE 1 END, id ASC
                """,
                (game_date, game_date, game_date),
            )
            for r in cur.fetchall():
                dba = norm_alnum_team(strip_soccer_club_affixes(r[3] or ""))
                dbh = norm_alnum_team(strip_soccer_club_affixes(r[4] or ""))
                if dba == a_strip and dbh == h_strip:
                    return {
                        "id": r[0], "sport": r[1], "date": r[2], "away_team": r[3], "home_team": r[4],
                        "status": r[5], "is_final": r[6], "start_time_confirmed": r[7],
                    }, False, "sports.data"
                if dba == h_strip and dbh == a_strip:
                    return {
                        "id": r[0], "sport": r[1], "date": r[2], "away_team": r[3], "home_team": r[4],
                        "status": r[5], "is_final": r[6], "start_time_confirmed": r[7],
                    }, True, "sports.data"

    # 4. For Tennis, check `sports.tennis` archive so we update archived unlinked matches in place
    if sp == "TEN":
        a_norm = norm_alnum_team(away_team)
        h_norm = norm_alnum_team(home_team)
        cur.execute(
            """
            SELECT id, sport, date, away_team, home_team, status, is_final, start_time_confirmed
            FROM sports.tennis
            WHERE date::date BETWEEN %s::date - 1 AND %s::date + 1
            ORDER BY CASE WHEN date::date = %s::date THEN 0 ELSE 1 END, id ASC
            """,
            (game_date, game_date, game_date),
        )
        for rt in cur.fetchall():
            ta = norm_alnum_team(rt[3] or "")
            th = norm_alnum_team(rt[4] or "")
            if ta == a_norm and th == h_norm:
                return {
                    "id": rt[0], "sport": rt[1], "date": rt[2], "away_team": rt[3], "home_team": rt[4],
                    "status": rt[5], "is_final": rt[6], "start_time_confirmed": rt[7],
                }, False, "sports.tennis"
            if ta == h_norm and th == a_norm:
                return {
                    "id": rt[0], "sport": rt[1], "date": rt[2], "away_team": rt[3], "home_team": rt[4],
                    "status": rt[5], "is_final": rt[6], "start_time_confirmed": rt[7],
                }, True, "sports.tennis"

    return None, False, "sports.data"


def record_action_translation(cur, sport: str, raw_name: str, translated_name: str) -> None:
    rc = (raw_name or "").strip()
    tc = (translated_name or "").strip()
    if not rc or not tc or rc.upper() == tc.upper():
        return
    try:
        cur.execute(
            """
            INSERT INTO sports.team_translations (sport, raw_name, translated_name, source)
            VALUES (%s, %s, %s, 'action')
            ON CONFLICT (sport, raw_name) DO NOTHING
            """,
            (sport.upper(), rc, tc),
        )
    except Exception:
        pass


def _build_update_sql(table_name: str) -> str:
    pre_cond = "%s IS TRUE"
    return f"""
        UPDATE {table_name} AS target
        SET action_id = COALESCE(%s, target.action_id),
            date = CASE WHEN %s THEN %s ELSE target.date END,
            start_time_confirmed = CASE WHEN %s THEN TRUE ELSE target.start_time_confirmed END,
            tickets_a = {freeze_split_col_sql("tickets_a", "%s", alias="target", pregame_cond=pre_cond, grace_minutes=0)},
            cash_a = {freeze_split_col_sql("cash_a", "%s", alias="target", pregame_cond=pre_cond, grace_minutes=0)},
            gap_a = {freeze_split_col_sql("gap_a", "%s", alias="target", pregame_cond=pre_cond, grace_minutes=0)},
            tickets_a_ml = {freeze_split_col_sql("tickets_a_ml", "%s", alias="target", pregame_cond=pre_cond, grace_minutes=0)},
            cash_a_ml = {freeze_split_col_sql("cash_a_ml", "%s", alias="target", pregame_cond=pre_cond, grace_minutes=0)},
            tickets_a_t = {freeze_split_col_sql("tickets_a_t", "%s", alias="target", pregame_cond=pre_cond, grace_minutes=0)},
            cash_a_t = {freeze_split_col_sql("cash_a_t", "%s", alias="target", pregame_cond=pre_cond, grace_minutes=0)},
            close_spread_pk = COALESCE(target.close_spread_pk, %s),
            close_total_pk = COALESCE(target.close_total_pk, %s),
            close_ml_pk = COALESCE(target.close_ml_pk, %s),
            line_spread_dk = COALESCE(target.line_spread_dk, %s),
            line_total_dk = COALESCE(target.line_total_dk, %s),
            line_moneyline_dk = COALESCE(target.line_moneyline_dk, %s),
            juice_spread = COALESCE(target.juice_spread, %s),
            juice_total = COALESCE(target.juice_total, %s),
            juice_moneyline = COALESCE(target.juice_moneyline, %s),
            modified_at = CURRENT_TIMESTAMP
        WHERE target.id = %s
    """


UPDATE_DATA_SQL = _build_update_sql("sports.data")
UPDATE_TENNIS_SQL = _build_update_sql("sports.tennis")

INSERT_ACTION_SEED_SQL = f"""
    INSERT INTO sports.data (
        sport, date, start_time_confirmed, away_team, home_team,
        status, is_final, action_id,
        tickets_a, cash_a, gap_a,
        tickets_a_ml, cash_a_ml,
        tickets_a_t, cash_a_t,
        close_spread_pk, close_total_pk, close_ml_pk,
        line_spread_dk, line_total_dk, line_moneyline_dk,
        juice_spread, juice_total, juice_moneyline
    )
    VALUES (
        %s, %s, %s, %s, %s,
        'upcoming', FALSE, %s,
        %s, %s, %s,
        %s, %s,
        %s, %s,
        %s, %s, %s,
        %s, %s, %s,
        %s, %s, %s
    )
    ON CONFLICT (home_team, away_team, date) DO UPDATE SET
        action_id = COALESCE(EXCLUDED.action_id, sports.data.action_id),
        start_time_confirmed = COALESCE(sports.data.start_time_confirmed, FALSE) OR EXCLUDED.start_time_confirmed,
        tickets_a = {freeze_split_col_sql("tickets_a", "EXCLUDED.tickets_a", alias="sports.data", grace_minutes=0)},
        cash_a = {freeze_split_col_sql("cash_a", "EXCLUDED.cash_a", alias="sports.data", grace_minutes=0)},
        gap_a = {freeze_split_col_sql("gap_a", "EXCLUDED.gap_a", alias="sports.data", grace_minutes=0)},
        tickets_a_ml = {freeze_split_col_sql("tickets_a_ml", "EXCLUDED.tickets_a_ml", alias="sports.data", grace_minutes=0)},
        cash_a_ml = {freeze_split_col_sql("cash_a_ml", "EXCLUDED.cash_a_ml", alias="sports.data", grace_minutes=0)},
        tickets_a_t = {freeze_split_col_sql("tickets_a_t", "EXCLUDED.tickets_a_t", alias="sports.data", grace_minutes=0)},
        cash_a_t = {freeze_split_col_sql("cash_a_t", "EXCLUDED.cash_a_t", alias="sports.data", grace_minutes=0)},
        close_spread_pk = COALESCE(sports.data.close_spread_pk, EXCLUDED.close_spread_pk),
        close_total_pk = COALESCE(sports.data.close_total_pk, EXCLUDED.close_total_pk),
        close_ml_pk = COALESCE(sports.data.close_ml_pk, EXCLUDED.close_ml_pk),
        line_spread_dk = COALESCE(sports.data.line_spread_dk, EXCLUDED.line_spread_dk),
        line_total_dk = COALESCE(sports.data.line_total_dk, EXCLUDED.line_total_dk),
        line_moneyline_dk = COALESCE(sports.data.line_moneyline_dk, EXCLUDED.line_moneyline_dk),
        modified_at = CURRENT_TIMESTAMP
    RETURNING id
"""


def fetch_action_scoreboard(
    session: requests.Session,
    league_slug: str,
    target_date: Optional[dt.date] = None,
    extra_params: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    params: Dict[str, str] = {"bookIds": BOOK_IDS_PARAM}
    if target_date is not None:
        params["date"] = target_date.strftime("%Y%m%d")
    if extra_params:
        params.update(extra_params)

    for ep_prefix in ("scoreboard/publicbetting", "scoreboard"):
        url = f"https://api.actionnetwork.com/web/v2/{ep_prefix}/{league_slug}"
        try:
            resp = session.get(url, params=params, headers=HEADERS, timeout=15)
            if resp.status_code != 200:
                continue
            payload = resp.json()
            games = payload.get("games") if isinstance(payload, dict) else None
            if isinstance(games, list):
                return games
        except Exception as exc:
            print(f"[update_action_network] Warning fetching {ep_prefix}/{league_slug} ({target_date}): {exc}")
    return []


def dates_for_sport(sport: str, base_date: dt.date, days: int) -> List[Optional[dt.date]]:
    """
    Builds the list of scoreboard dates to query for a sport.
    Note: `None` fetches Action Network's default active/upcoming slate (great for NFL/NCAAF/UFC weeks),
    supplemented with explicit `YYYYMMDD` dates across `days`.
    """
    sp = sport.upper()
    out: List[Optional[dt.date]] = [None]
    for offset in range(max(1, days)):
        d = base_date + dt.timedelta(days=offset)
        if d not in out:
            out.append(d)
    if sp == "UFC":
        # Also scan the next 2 Saturdays so upcoming UFC fight cards seed cleanly
        for offset in range(1, 15):
            d = base_date + dt.timedelta(days=offset)
            if d.weekday() == 5 and d not in out:
                out.append(d)
    return out


def run_action_network_pipeline(
    target_date: Optional[str] = None,
    days: int = 2,
    sports_filter: Optional[List[str]] = None,
    seed_new_games: bool = True,
    seed_major: bool = False,
    dsn: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, int]:
    conn = psycopg2.connect(dsn or DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    if not dry_run:
        # Only run DDL if not in recovery
        cur.execute("SELECT pg_is_in_recovery();")
        if not bool((cur.fetchone() or [False])[0]):
            ensure_action_columns(cur)

    resolver = CoversTeamResolver(cur)
    session = requests.Session()

    now_ny = dt.datetime.now(NY_TZ)
    now_naive_et = now_ny.replace(tzinfo=None)
    base_date = dt.date.fromisoformat(target_date) if target_date else now_ny.date()

    if sports_filter:
        sports_list = []
        for s in sports_filter:
            su = s.strip().upper()
            if su == "NCAAF":
                su = "CFB"
            elif su in ("NCAAB", "NCAAM"):
                su = "CBB"
            elif su == "SOCCER":
                su = "SOC"
            elif su == "TENNIS":
                su = "TEN"
            if su in SPORT_SCOREBOARD_SPECS and su not in sports_list:
                sports_list.append(su)
    else:
        sports_list = list(DEFAULT_SPORTS_ORDER)

    allowed_seed_sports: Set[str] = set(DEFAULT_SEED_SPORTS) if seed_new_games else set()
    if seed_new_games and seed_major:
        allowed_seed_sports.update(SPORT_SCOREBOARD_SPECS.keys())

    lake_dir = REPO_DIR / "data_lake" / "action_network"
    lake_dir.mkdir(parents=True, exist_ok=True)
    lake_file = lake_dir / f"action_snapshots_{now_ny.strftime('%Y-%m-%d')}.jsonl"

    stats = {
        "fetched_unique": 0,
        "seeded": 0,
        "splits_updated": 0,
        "frozen_skipped_live": 0,
        "unmatched_skipped": 0,
    }

    for sp in sports_list:
        seen_game_ids: Set[str] = set()
        sp_games: List[Tuple[str, Dict[str, Any]]] = []

        for slug, extra_q in SPORT_SCOREBOARD_SPECS[sp]:
            for q_date in dates_for_sport(sp, base_date, days):
                raw_games = fetch_action_scoreboard(session, slug, target_date=q_date, extra_params=extra_q)
                for g in raw_games:
                    gid_str = str(g.get("id") or "").strip()
                    if not gid_str or gid_str in seen_game_ids:
                        continue
                    seen_game_ids.add(gid_str)
                    sp_games.append((slug, g))

        stats["fetched_unique"] += len(sp_games)

        for slug, g in sp_games:
            action_id = str(g.get("id") or "").strip()
            teams = g.get("teams") or []
            away_id = g.get("away_team_id")
            home_id = g.get("home_team_id")
            t_by_id = {t.get("id"): t for t in teams if isinstance(t, dict) and t.get("id") is not None}
            away_obj = t_by_id.get(away_id)
            home_obj = t_by_id.get(home_id)
            if not away_obj or not home_obj:
                continue

            game_dt, time_confirmed = parse_action_utc_start(g.get("start_time"))
            if game_dt is None:
                continue

            # Ignore stale completed games from >1 day ago or far-future games beyond window (+16d)
            if game_dt.date() < (base_date - dt.timedelta(days=1)):
                continue
            if game_dt.date() > (base_date + dt.timedelta(days=max(days + 2, 16))):
                continue

            away_team, raw_away = resolve_action_team_name(sp, away_obj, resolver)
            home_team, raw_home = resolve_action_team_name(sp, home_obj, resolver)
            if not away_team or not home_team:
                continue

            an_status = str(g.get("status") or "").strip().lower()
            an_is_pregame = an_status in ("scheduled", "created", "open", "pregame", "notstarted", "not_started")
            # Strict T-0 check: current Eastern time MUST be strictly before kickoff!
            time_is_pregame = bool(time_confirmed and game_dt > now_naive_et)

            parsed_mkt = extract_action_splits_and_lines(g, sp)

            existing, is_inverted, target_table = find_existing_action_game(
                cur,
                resolver,
                sport=sp,
                game_date=game_dt.date(),
                away_team=away_team,
                home_team=home_team,
                action_id=action_id,
                raw_away=raw_away,
                raw_home=raw_home,
            )

            # Orient splits & lines to DB row (flipping Away <-> Home if DB row is inverted)
            tix_sp = parsed_mkt["tickets_a"]
            cash_sp = parsed_mkt["cash_a"]
            if is_inverted:
                if tix_sp is not None:
                    tix_sp = 100 - tix_sp
                if cash_sp is not None:
                    cash_sp = 100 - cash_sp
            gap_sp = (tix_sp - cash_sp) if (tix_sp is not None and cash_sp is not None) else None

            tix_ml = parsed_mkt["tickets_a_ml"]
            cash_ml = parsed_mkt["cash_a_ml"]
            if is_inverted:
                if tix_ml is not None:
                    tix_ml = 100 - tix_ml
                if cash_ml is not None:
                    cash_ml = 100 - cash_ml

            tix_tot = parsed_mkt["tickets_a_t"]
            cash_tot = parsed_mkt["cash_a_t"]

            eff_home_sp = parsed_mkt["away_spread"] if is_inverted else parsed_mkt["home_spread"]
            eff_sp_juice = parsed_mkt["away_spread_juice"] if is_inverted else parsed_mkt["home_spread_juice"]
            eff_tot_line = parsed_mkt["total_line"]
            eff_tot_juice = parsed_mkt["over_juice"]
            eff_home_ml = parsed_mkt["away_ml"] if is_inverted else parsed_mkt["home_ml"]
            eff_ml_juice = int(round(eff_home_ml)) if eff_home_ml is not None else None

            has_any_splits = any(
                v is not None for v in (tix_sp, cash_sp, tix_ml, cash_ml, tix_tot, cash_tot)
            )

            if existing:
                gid = existing["id"]
                existing_dt = existing["date"]
                needs_time_update = bool(
                    time_confirmed
                    and (
                        existing_dt is None
                        or existing_dt.time() == dt.time(0, 0)
                        or not existing.get("start_time_confirmed")
                    )
                )
                eff_dt = game_dt if needs_time_update else existing_dt
                db_kicked_off = is_kicked_off_py(
                    eff_dt,
                    status=existing.get("status"),
                    is_final=bool(existing.get("is_final")),
                    now_et=now_naive_et,
                    grace_minutes=0,
                )

                # STRICT T-0 FREEZE: NEVER overwrite or backfill Action splits once kicked off or in-progress!
                allow_pregame_splits = bool(an_is_pregame and time_is_pregame and not db_kicked_off)

                if not allow_pregame_splits:
                    stats["frozen_skipped_live"] += 1
                    # Still link action_id or resolve 00:00:00 placeholder if needed, passing NULLs for splits
                    if not dry_run and (needs_time_update or action_id):
                        upd_sql = UPDATE_TENNIS_SQL if target_table == "sports.tennis" else UPDATE_DATA_SQL
                        cur.execute(
                            upd_sql,
                            (
                                action_id,
                                needs_time_update,
                                game_dt,
                                needs_time_update,
                                False, None,
                                False, None,
                                False, None,
                                False, None,
                                False, None,
                                False, None,
                                False, None,
                                None, None, None,
                                None, None, None,
                                None, None, None,
                                gid,
                            ),
                        )
                    continue

                if dry_run:
                    if has_any_splits or needs_time_update:
                        mins_left = int(round((eff_dt - now_naive_et).total_seconds() / 60.0))
                        print(
                            f"  [DRY-RUN T-{mins_left}m] {sp} #{gid} ({target_table}): "
                            f"{existing['away_team']} @ {existing['home_team']} | "
                            f"SP={tix_sp}/{cash_sp}% (gap={gap_sp}), ML={tix_ml}/{cash_ml}%, TOT={tix_tot}/{cash_tot}%"
                        )
                        stats["splits_updated"] += 1
                    continue

                upd_sql = UPDATE_TENNIS_SQL if target_table == "sports.tennis" else UPDATE_DATA_SQL
                cur.execute(
                    upd_sql,
                    (
                        action_id,
                        needs_time_update,
                        game_dt,
                        needs_time_update,
                        allow_pregame_splits, tix_sp,
                        allow_pregame_splits, cash_sp,
                        allow_pregame_splits, gap_sp,
                        allow_pregame_splits, tix_ml,
                        allow_pregame_splits, cash_ml,
                        allow_pregame_splits, tix_tot,
                        allow_pregame_splits, cash_tot,
                        eff_home_sp, eff_tot_line, eff_home_ml,
                        eff_home_sp, eff_tot_line, eff_home_ml,
                        eff_sp_juice, eff_tot_juice, eff_ml_juice,
                        gid,
                    ),
                )
                if not is_inverted:
                    record_action_translation(cur, sp, raw_away, existing["away_team"])
                    record_action_translation(cur, sp, raw_home, existing["home_team"])
                if has_any_splits:
                    stats["splits_updated"] += 1
                    try:
                        mins_to_ko = round((eff_dt - now_naive_et).total_seconds() / 60.0, 1)
                        snap = {
                            "ts": now_ny.isoformat(),
                            "minutes_to_kickoff": mins_to_ko,
                            "game_id": gid,
                            "action_id": action_id,
                            "sport": sp,
                            "league": slug,
                            "game_date": str(eff_dt),
                            "away_team": existing["away_team"],
                            "home_team": existing["home_team"],
                            "num_bets": parsed_mkt.get("num_bets"),
                            "tickets_a": tix_sp,
                            "cash_a": cash_sp,
                            "gap_a": gap_sp,
                            "tickets_a_ml": tix_ml,
                            "cash_a_ml": cash_ml,
                            "tickets_a_t": tix_tot,
                            "cash_a_t": cash_tot,
                            "home_spread": eff_home_sp,
                            "total_line": eff_tot_line,
                            "home_ml": eff_home_ml,
                        }
                        with open(lake_file, "a", encoding="utf-8") as lf:
                            lf.write(json.dumps(snap) + "\n")
                    except Exception:
                        pass

            elif sp in allowed_seed_sports and an_is_pregame and time_is_pregame:
                # Seed new pre-game SOC / TEN / UFC match!
                if dry_run:
                    print(
                        f"  [DRY-RUN SEED] {sp} ({slug}): {away_team} @ {home_team} "
                        f"({game_dt.strftime('%Y-%m-%d %I:%M %p')} ET, action_id={action_id}) | "
                        f"SP={tix_sp}/{cash_sp}%, ML={tix_ml}/{cash_ml}%, TOT={tix_tot}/{cash_tot}%"
                    )
                    stats["seeded"] += 1
                    continue

                cur.execute(
                    INSERT_ACTION_SEED_SQL,
                    (
                        sp,
                        game_dt,
                        bool(time_confirmed),
                        away_team,
                        home_team,
                        action_id,
                        tix_sp,
                        cash_sp,
                        gap_sp,
                        tix_ml,
                        cash_ml,
                        tix_tot,
                        cash_tot,
                        eff_home_sp,
                        eff_tot_line,
                        eff_home_ml,
                        eff_home_sp,
                        eff_tot_line,
                        eff_home_ml,
                        eff_sp_juice,
                        eff_tot_juice,
                        eff_ml_juice,
                    ),
                )
                ins_row = cur.fetchone()
                new_gid = ins_row[0] if ins_row else None
                record_action_translation(cur, sp, raw_away, away_team)
                record_action_translation(cur, sp, raw_home, home_team)
                resolver._load_state()
                stats["seeded"] += 1
                if has_any_splits:
                    stats["splits_updated"] += 1
                print(
                    f"  🌱 [Action Seed] {sp} ({slug}) #{new_gid}: {away_team} @ {home_team} "
                    f"({game_dt.strftime('%Y-%m-%d %I:%M %p')} ET, action_id={action_id})"
                )
            else:
                stats["unmatched_skipped"] += 1

    print(
        f"\n✅ [update_action_network] Done: fetched={stats['fetched_unique']}, "
        f"seeded={stats['seeded']}, pregame_splits_updated={stats['splits_updated']}, "
        f"frozen_at_T0={stats['frozen_skipped_live']}, unmatched_skipped={stats['unmatched_skipped']}"
    )
    cur.close()
    conn.close()
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Seed Soccer/Tennis/UFC games and record T-0 frozen pre-game splits (tickets_a / cash_a) from Action Network."
    )
    parser.add_argument("--date", type=str, default=None, help="Base date YYYY-MM-DD (default: today ET).")
    parser.add_argument("--days", type=int, default=2, help="Number of days ahead to scan (default: 2).")
    parser.add_argument("--sport", type=str, default=None, help="Comma-separated sports filter (e.g. SOC,TEN,NBA,CFB).")
    parser.add_argument("--no-seed", action="store_true", help="Update existing games only; do not INSERT new SOC/TEN/UFC games.")
    parser.add_argument("--seed-major", action="store_true", help="Also allow seeding major US sports if missing from Covers.")
    parser.add_argument("--dsn", type=str, default=None, help="Optional PostgreSQL DSN override.")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without writing to PostgreSQL.")
    args = parser.parse_args()

    sports_filter = [s.strip() for s in args.sport.split(",") if s.strip()] if args.sport else None
    run_action_network_pipeline(
        target_date=args.date,
        days=args.days,
        sports_filter=sports_filter,
        seed_new_games=not args.no_seed,
        seed_major=args.seed_major,
        dsn=args.dsn,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
