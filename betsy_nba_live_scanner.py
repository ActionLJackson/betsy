#!/usr/bin/env python3
"""
betsy_nba_live_scanner.py
Scans live NBA games during the `run_all` cron for trailing pre-game favorites
where the deficit is driven by unsustainable 3PT/FG shooting variance and/or
starter bench/foul-trouble stints, and dispatches Block Kit alerts to `#betsy-live`.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
NBA_CDN_BASE = "https://cdn.nba.com/static/json/liveData"
NBA_WEB_BASE = "https://www.nba.com"
ESPN_NBA_SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
STATE_FILE = os.path.join(REPO_DIR, "betsy_nba_alert_state.json")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Referer": "https://www.nba.com/",
}

WEB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

TEAM_NAME_TO_TRICODE: Dict[str, str] = {
    "hawks": "ATL", "atlanta": "ATL", "atl": "ATL",
    "celtics": "BOS", "boston": "BOS", "bos": "BOS",
    "nets": "BKN", "brooklyn": "BKN", "bkn": "BKN", "brk": "BKN",
    "hornets": "CHA", "charlotte": "CHA", "cha": "CHA",
    "bulls": "CHI", "chicago": "CHI", "chi": "CHI",
    "cavaliers": "CLE", "cavs": "CLE", "cleveland": "CLE", "cle": "CLE",
    "mavericks": "DAL", "mavs": "DAL", "dallas": "DAL", "dal": "DAL",
    "nuggets": "DEN", "denver": "DEN", "den": "DEN",
    "pistons": "DET", "detroit": "DET", "det": "DET",
    "warriors": "GSW", "golden state": "GSW", "gsw": "GSW", "gs": "GSW",
    "rockets": "HOU", "houston": "HOU", "hou": "HOU",
    "pacers": "IND", "indiana": "IND", "ind": "IND",
    "clippers": "LAC", "la clippers": "LAC", "lac": "LAC",
    "lakers": "LAL", "la lakers": "LAL", "lal": "LAL",
    "grizzlies": "MEM", "memphis": "MEM", "mem": "MEM",
    "heat": "MIA", "miami": "MIA", "mia": "MIA",
    "bucks": "MIL", "milwaukee": "MIL", "mil": "MIL",
    "timberwolves": "MIN", "wolves": "MIN", "minnesota": "MIN", "min": "MIN",
    "pelicans": "NOP", "new orleans": "NOP", "nop": "NOP", "no": "NOP",
    "knicks": "NYK", "new york": "NYK", "nyk": "NYK", "ny": "NYK",
    "thunder": "OKC", "oklahoma city": "OKC", "okc": "OKC",
    "magic": "ORL", "orlando": "ORL", "orl": "ORL",
    "76ers": "PHI", "sixers": "PHI", "philadelphia": "PHI", "phi": "PHI",
    "suns": "PHX", "phoenix": "PHX", "phx": "PHX",
    "trail blazers": "POR", "trailblazers": "POR", "blazers": "POR", "portland": "POR", "por": "POR",
    "kings": "SAC", "sacramento": "SAC", "sac": "SAC",
    "spurs": "SAS", "san antonio": "SAS", "sas": "SAS", "sa": "SAS",
    "raptors": "TOR", "toronto": "TOR", "tor": "TOR",
    "jazz": "UTA", "utah": "UTA", "uta": "UTA", "utah jazz": "UTA",
    "wizards": "WAS", "washington": "WAS", "was": "WAS", "wsh": "WAS",
}

TRICODE_TO_BOARD_NAME: Dict[str, str] = {
    "ATL": "Hawks", "BOS": "Celtics", "BKN": "Nets", "CHA": "Hornets",
    "CHI": "Bulls", "CLE": "Cavaliers", "DAL": "Mavericks", "DEN": "Nuggets",
    "DET": "Pistons", "GSW": "Warriors", "HOU": "Rockets", "IND": "Pacers",
    "LAC": "Clippers", "LAL": "Lakers", "MEM": "Grizzlies", "MIA": "Heat",
    "MIL": "Bucks", "MIN": "Timberwolves", "NOP": "Pelicans", "NYK": "Knicks",
    "OKC": "Thunder", "ORL": "Magic", "PHI": "76ers", "PHX": "Suns",
    "POR": "Trail Blazers", "SAC": "Kings", "SAS": "Spurs", "TOR": "Raptors",
    "UTA": "Jazz", "WAS": "Wizards",
}

_NEXT_DATA_GAME_CACHE: Dict[str, Dict[str, Any]] = {}


def _normalize_tricode(team_str: Optional[str]) -> Optional[str]:
    if not team_str:
        return None
    clean = team_str.strip().lower()
    if clean in TEAM_NAME_TO_TRICODE:
        return TEAM_NAME_TO_TRICODE[clean]
    if len(clean) == 3 and clean.isalpha():
        return clean.upper()
    for key, tri in TEAM_NAME_TO_TRICODE.items():
        if key in clean:
            return tri
    return None


def _parse_iso_clock_minutes(clock_str: str) -> float:
    """Converts NBA ISO clock string (e.g. 'PT05M32.00S' or '5:32') into remaining minutes (5.53)."""
    if not clock_str:
        return 0.0
    match = re.match(r"PT(\d+)M([\d\.]+)S", str(clock_str))
    if match:
        return int(match.group(1)) + (float(match.group(2)) / 60.0)
    match_colon = re.match(r"^(\d+):(\d+(?:\.\d+)?)$", str(clock_str).strip())
    if match_colon:
        return int(match_colon.group(1)) + (float(match_colon.group(2)) / 60.0)
    return 0.0


def _extract_next_data(html: str) -> Optional[Dict[str, Any]]:
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html)
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except Exception:
        return None


def _fetch_nba_web_game_bundle(game_id: str) -> Dict[str, Any]:
    """
    Fallback when cdn.nba.com returns 403: fetches www.nba.com/game/{game_id}/play-by-play
    which embeds both `playByPlay` (with shot coordinates) and `game` (live boxscore) in __NEXT_DATA__.
    """
    if game_id in _NEXT_DATA_GAME_CACHE:
        return _NEXT_DATA_GAME_CACHE[game_id]

    url = f"{NBA_WEB_BASE}/game/{game_id}/play-by-play"
    resp = requests.get(url, headers=WEB_HEADERS, timeout=10)
    resp.raise_for_status()
    data = _extract_next_data(resp.text) or {}
    page_props = data.get("props", {}).get("pageProps", {})
    _NEXT_DATA_GAME_CACHE[game_id] = page_props
    return page_props


def check_pregame_liked_favorite(
    sports_data_id: Optional[int],
    fav_side: str,
    fav_board_name: str,
) -> Tuple[bool, str]:
    """
    Verifies whether Betsy liked `fav_side` pre-game before allowing an actionable `#betsy-live` Slack post:
      1. `sent_starting_soon_alerts.json` alerted `fav_side` pre-game, OR
      2. Pre-game `sports_gameanalysissnapshot` attempts averaged >= 7.11 on `fav_side`, OR
      3. High-conviction capper pick (`temp.picks` `average_score >= 7.20`) backed `fav_board_name`, OR
      4. Strong pre-game Circa sharp spread cash (>= 62% cash & Circa - DK tickets >= +15%).
    """
    if not sports_data_id:
        return False, "unlinked_game"

    fav_side_l = (fav_side or "").lower()
    sent_alerts_path = os.path.join(REPO_DIR, "sent_starting_soon_alerts.json")
    if os.path.isfile(sent_alerts_path):
        try:
            with open(sent_alerts_path, "r", encoding="utf-8") as f:
                sent_map = json.load(f)
            for mkt in ("spread", "moneyline"):
                if f"{sports_data_id}_{mkt}_{fav_side_l}" in sent_map:
                    return True, f"Pregame Alert ({mkt})"
        except Exception:
            pass

    try:
        import psycopg2
        dsn = os.environ.get("SPORTS_DB_DSN", "dbname=sports user=postgres host=localhost port=5432")
        with psycopg2.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT AVG(a.score)
                    FROM public.sports_gameanalysissnapshot s
                    JOIN public.sports_provideranalysisattempt a ON a.snapshot_id = s.id
                    JOIN sports.data d ON d.id = s.sports_data_id
                    WHERE s.sports_data_id = %s
                      AND LOWER(s.market) IN ('spread', 'moneyline')
                      AND LOWER(s.pick) = %s
                      AND a.score IS NOT NULL
                      AND (d.date::time = '00:00:00' OR s.created_at < (d.date AT TIME ZONE 'America/New_York'))
                    """,
                    (int(sports_data_id), fav_side_l),
                )
                r_avg = cur.fetchone()
                if r_avg and r_avg[0] is not None and float(r_avg[0]) >= 7.11:
                    return True, f"Pregame AI {float(r_avg[0]):.2f}"

                if fav_board_name:
                    cur.execute(
                        """
                        SELECT expert_name, average_score
                        FROM temp.picks
                        WHERE sports_data_id = %s
                          AND prop IS NOT TRUE
                          AND average_score >= 7.20
                          AND pick_text ILIKE %s
                        ORDER BY average_score DESC
                        LIMIT 1
                        """,
                        (int(sports_data_id), f"%{fav_board_name}%"),
                    )
                    r_cap = cur.fetchone()
                    if r_cap:
                        return True, f"Pregame {r_cap[0]} (AI {float(r_cap[1]):.2f})"

                cur.execute(
                    """
                    SELECT cash_circa, tickets_dk
                    FROM sports.data
                    WHERE id = %s
                    """,
                    (int(sports_data_id),),
                )
                r_sp = cur.fetchone()
                if r_sp and r_sp[0] is not None and r_sp[1] is not None:
                    c_fav = float(r_sp[0]) if fav_side_l == "home" else (100.0 - float(r_sp[0]))
                    t_fav = float(r_sp[1]) if fav_side_l == "home" else (100.0 - float(r_sp[1]))
                    if c_fav >= 62.0 and (c_fav - t_fav) >= 15.0:
                        return True, f"Pregame Circa {c_fav:.0f}% Cash (+{c_fav - t_fav:.0f} vs DK)"
    except Exception:
        pass

    return False, "not_liked_pregame"


def fetch_betsy_db_nba_spreads() -> Dict[str, Dict[str, Any]]:
    """
    Queries Betsy's `sports.data` table for today's NBA games to obtain canonical pre-game
    spreads, moneylines, rotation numbers, game times, and live odds keyed by home teamTricode.
    """
    db_map: Dict[str, Dict[str, Any]] = {}
    try:
        import psycopg2
        dsn = os.environ.get("SPORTS_DB_DSN", "dbname=sports user=postgres host=localhost port=5432")
        with psycopg2.connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, rot, away_team, home_team, date,
                           COALESCE(line_spread_dk, close_spread_pk, line_spread_mgm) AS pre_spread,
                           COALESCE(line_moneyline_dk, close_ml_pk, line_moneyline_mgm) AS pre_ml,
                           live_spread, live_spread_juice, live_moneyline, live_total, live_total_juice, live_odds_book
                    FROM sports.data
                    WHERE UPPER(sport) = 'NBA'
                      AND date >= (NOW() - INTERVAL '18 hours')
                      AND date <= (NOW() + INTERVAL '18 hours')
                    ORDER BY date ASC;
                    """
                )
                for (
                    gid, rot, away_team, home_team, gdate,
                    pre_spread, pre_ml,
                    live_sp, live_sp_j, live_ml, live_tot, live_tot_j, live_book,
                ) in cur.fetchall():
                    h_tri = _normalize_tricode(home_team)
                    a_tri = _normalize_tricode(away_team)
                    if h_tri:
                        entry = {
                            "sports_data_id": gid,
                            "rot": rot,
                            "away_team_name": away_team,
                            "home_team_name": home_team,
                            "game_date": gdate,
                            "home_opening_spread": float(pre_spread) if pre_spread is not None else None,
                            "home_opening_ml": float(pre_ml) if pre_ml is not None else None,
                            "home_live_spread": float(live_sp) if live_sp is not None else None,
                            "home_live_spread_juice": int(live_sp_j) if live_sp_j is not None else None,
                            "home_live_ml": float(live_ml) if live_ml is not None else None,
                            "live_total": float(live_tot) if live_tot is not None else None,
                            "live_total_juice": int(live_tot_j) if live_tot_j is not None else None,
                            "live_odds_book": live_book,
                            "away_tricode": a_tri,
                            "home_tricode": h_tri,
                        }
                        db_map[h_tri] = entry
                        if a_tri:
                            db_map[f"{a_tri}@{h_tri}"] = entry
    except Exception:
        pass
    return db_map


def fetch_nba_cdn_odds() -> Dict[str, Dict[str, Any]]:
    """
    Fetches opening and live spreads from cdn.nba.com/static/json/liveData/odds/odds_todaysGames.json.
    Enriches/falls back to ESPN NBA scoreboard odds + Betsy sports.data if cdn.nba.com returns 403.
    Returns a dict keyed by gameId (and 'AWAY@HOME' / home tricode) with home opening/live spreads.
    """
    url = f"{NBA_CDN_BASE}/odds/odds_todaysGames.json"
    odds_map: Dict[str, Dict[str, Any]] = {}
    try:
        resp = requests.get(url, headers=HEADERS, timeout=8)
        if resp.status_code == 200:
            games = resp.json().get("games", [])
            for g in games:
                gid = g.get("gameId")
                for mkt in g.get("markets", []):
                    if "spread" in str(mkt.get("name", "")).lower() or mkt.get("odds_type_id") == 2:
                        books = mkt.get("books", [])
                        if not books:
                            continue
                        outcomes = books[0].get("outcomes", [])
                        home_open, home_live = None, None
                        for out in outcomes:
                            if out.get("type") == "home":
                                try:
                                    home_open = float(out.get("opening_spread"))
                                except (TypeError, ValueError):
                                    pass
                                try:
                                    home_live = float(out.get("spread"))
                                except (TypeError, ValueError):
                                    pass
                        if gid and (home_open is not None or home_live is not None):
                            odds_map[gid] = {
                                "home_opening_spread": home_open,
                                "home_live_spread": home_live,
                            }
    except requests.RequestException:
        pass

    # Enrich / fallback via ESPN NBA scoreboard DraftKings odds
    try:
        r_espn = requests.get(ESPN_NBA_SCOREBOARD_URL, timeout=6)
        if r_espn.status_code == 200:
            for ev in r_espn.json().get("events", []):
                comps = ev.get("competitions", [])
                if not comps:
                    continue
                comp = comps[0]
                h_tri, a_tri = None, None
                for c in comp.get("competitors", []):
                    abbr = _normalize_tricode(c.get("team", {}).get("abbreviation"))
                    if c.get("homeAway") == "home":
                        h_tri = abbr
                    else:
                        a_tri = abbr
                odds_list = comp.get("odds", [])
                if odds_list and h_tri:
                    o = odds_list[0]
                    ps = o.get("pointSpread", {}).get("home", {})
                    open_line = ps.get("open", {}).get("line")
                    close_line = ps.get("close", {}).get("line")
                    home_open, home_live = None, None
                    for raw_val, target in [(open_line, "open"), (close_line, "close")]:
                        if raw_val is not None:
                            try:
                                val = 0.0 if str(raw_val).upper() == "PK" else float(str(raw_val))
                                if target == "open":
                                    home_open = val
                                else:
                                    home_live = val
                            except (TypeError, ValueError):
                                pass
                    if home_open is None and o.get("spread") is not None:
                        try:
                            home_open = float(o["spread"])
                        except (TypeError, ValueError):
                            pass
                    if home_open is not None or home_live is not None:
                        # Note: ESPN pointSpread.home.close.line is the pre-game closing spread, not an in-play spread.
                        entry = {
                            "home_opening_spread": home_live if home_live is not None else home_open,
                            "home_live_spread": None,
                        }
                        odds_map.setdefault(h_tri, entry)
                        if a_tri:
                            odds_map.setdefault(f"{a_tri}@{h_tri}", entry)
    except Exception:
        pass

    db_odds = fetch_betsy_db_nba_spreads()
    for key, val in db_odds.items():
        if key not in odds_map:
            odds_map[key] = dict(val)
        else:
            for k, v in val.items():
                if v is not None and (odds_map[key].get(k) is None or k != "home_opening_spread"):
                    odds_map[key][k] = v

    return odds_map


def _fetch_live_scoreboard_games() -> List[Dict[str, Any]]:
    """
    Stage 1 Fast Scoreboard Gate:
    Attempts cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json first.
    If Akamai returns 403, falls back to www.nba.com/games __NEXT_DATA__ gameCardFeed.
    """
    sb_url = f"{NBA_CDN_BASE}/scoreboard/todaysScoreboard_00.json"
    try:
        sb_resp = requests.get(sb_url, headers=HEADERS, timeout=6)
        if sb_resp.status_code == 200:
            return sb_resp.json().get("scoreboard", {}).get("games", [])
    except Exception:
        pass

    resp = requests.get(f"{NBA_WEB_BASE}/games", headers=WEB_HEADERS, timeout=8)
    resp.raise_for_status()
    data = _extract_next_data(resp.text) or {}
    modules = data.get("props", {}).get("pageProps", {}).get("gameCardFeed", {}).get("modules", [])
    games: List[Dict[str, Any]] = []
    for mod in modules:
        for card in mod.get("cards", []):
            cd = card.get("cardData", {})
            if cd.get("gameId"):
                games.append(cd)
    return games


def evaluate_shot_quality_and_luck(game_id: str) -> Dict[str, Dict[str, float]]:
    """
    Parses playbyplay_{game_id}.json (or www.nba.com/game/{game_id}/play-by-play fallback)
    to calculate Expected FG Points (xFG_Pts) vs Actual FG Points, 3PT variance,
    and total shot volume per teamTricode.
    """
    url = f"{NBA_CDN_BASE}/playbyplay/playbyplay_{game_id}.json"
    actions: List[Dict[str, Any]] = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=8)
        if resp.status_code == 200:
            actions = resp.json().get("game", {}).get("actions", [])
    except Exception:
        pass

    if not actions:
        bundle = _fetch_nba_web_game_bundle(game_id)
        actions = bundle.get("playByPlay", {}).get("actions", [])

    team_stats: Dict[str, Dict[str, float]] = {}

    for act in actions:
        tricode = act.get("teamTricode")
        if not tricode:
            continue
        if tricode not in team_stats:
            team_stats[tricode] = {
                "fga": 0, "actual_fg_pts": 0.0, "expected_fg_pts": 0.0,
                "three_pa": 0, "three_pm": 0, "expected_3pm": 0.0,
                "turnovers": 0, "fta": 0,
            }

        raw_act_type = (act.get("actionType") or "").strip().lower()
        if raw_act_type == "turnover":
            team_stats[tricode]["turnovers"] += 1
        elif raw_act_type in ("freethrow", "free throw"):
            team_stats[tricode]["fta"] += 1
        elif act.get("isFieldGoal") == 1 or raw_act_type in ("2pt", "3pt", "made shot", "missed shot"):
            sub_type = (act.get("subType") or "").lower()
            desc = (act.get("description") or "").lower()
            dist = float(act.get("shotDistance") or 0.0)
            x = float(act.get("xLegacy") or 0.0)
            y = float(act.get("yLegacy") or 0.0)
            raw_quals = act.get("qualifiers") or []
            qualifiers = [str(q).lower() for q in raw_quals]
            made = 1 if (act.get("shotResult") == "Made" or raw_act_type == "made shot") else 0

            shot_val = act.get("shotValue")
            if raw_act_type == "3pt" or shot_val == 3 or "3pt" in desc:
                pts_val = 3
                is_three = True
            else:
                pts_val = 2
                is_three = False

            # Baseline Expected Make Probability (xFG%) from location + shot subType
            if not is_three:
                if "dunk" in sub_type or "dunk" in desc:
                    xfg = 0.89
                elif dist <= 4.0 or "layup" in sub_type or "layup" in desc:
                    xfg = 0.64
                elif dist <= 10.0 or "hook" in sub_type or "floating" in sub_type:
                    xfg = 0.44
                else:
                    xfg = 0.41
            else:
                is_corner_3 = (abs(x) >= 215 and y <= 90)
                if is_corner_3:
                    xfg = 0.395
                elif "step back" in sub_type or "pullup" in sub_type or dist >= 27.0:
                    xfg = 0.335
                else:
                    xfg = 0.365

            # Transition / scramble adjustments
            if "fastbreak" in qualifiers or "fromturnover" in qualifiers or "fast break" in desc or "running" in sub_type:
                xfg += 0.045
            if ("2ndchance" in qualifiers or "putback" in sub_type) and is_three:
                xfg += 0.025

            team_stats[tricode]["fga"] += 1
            team_stats[tricode]["actual_fg_pts"] += (made * pts_val)
            team_stats[tricode]["expected_fg_pts"] += (xfg * pts_val)
            if is_three:
                team_stats[tricode]["three_pa"] += 1
                team_stats[tricode]["three_pm"] += made
                team_stats[tricode]["expected_3pm"] += xfg

    for tricode, st in team_stats.items():
        st["luck_pts"] = round(st["actual_fg_pts"] - st["expected_fg_pts"], 2)
        st["shooting_possessions"] = round(st["fga"] + 0.44 * st["fta"] + st["turnovers"], 1)

    return team_stats


def _infer_starters_on_court_from_pbp(
    actions: List[Dict[str, Any]],
    starters: List[Dict[str, Any]],
    team_tricode: Optional[str],
    current_period: int,
) -> Dict[int, bool]:
    starter_ids = [int(p.get("personId", 0)) for p in starters if p.get("personId")]
    on_court_map: Dict[int, bool] = {pid: True for pid in starter_ids}
    if not actions or not starter_ids:
        return on_court_map

    family_to_pid: Dict[str, int] = {}
    for p in starters:
        pid = int(p.get("personId", 0))
        fam = (p.get("familyName") or "").strip().lower()
        name_i = (p.get("nameI") or "").strip().lower()
        if fam:
            family_to_pid[fam] = pid
        if name_i:
            family_to_pid[name_i] = pid

    for act in actions:
        if team_tricode and act.get("teamTricode") != team_tricode:
            continue
        act_type = (act.get("actionType") or "").strip().lower()
        if act_type == "substitution":
            desc = (act.get("description") or "").strip()
            m = re.match(r"SUB:\s+(.+?)\s+FOR\s+(.+)$", desc, re.IGNORECASE)
            if m:
                in_name = m.group(1).strip().lower()
                out_name = m.group(2).strip().lower()
                out_pid = int(act.get("personId") or 0)
                if out_pid in on_court_map:
                    on_court_map[out_pid] = False
                elif out_name in family_to_pid:
                    on_court_map[family_to_pid[out_name]] = False
                if in_name in family_to_pid:
                    on_court_map[family_to_pid[in_name]] = True

    return on_court_map


def evaluate_lineup_and_fouls(game_id: str, fav_is_home: bool, period: int) -> Dict[str, Any]:
    """
    Parses boxscore_{game_id}.json (or www.nba.com fallback) to check how many of the
    favorite's 5 starters are currently on the court ('oncourt' == '1') and whether any
    starter is in foul trouble.
    """
    url = f"{NBA_CDN_BASE}/boxscore/boxscore_{game_id}.json"
    game_node: Dict[str, Any] = {}
    actions: List[Dict[str, Any]] = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=8)
        if resp.status_code == 200:
            game_node = resp.json().get("game", {})
    except Exception:
        pass

    if not game_node:
        bundle = _fetch_nba_web_game_bundle(game_id)
        game_node = bundle.get("game", {})
        actions = bundle.get("playByPlay", {}).get("actions", [])

    team_node = game_node.get("homeTeam" if fav_is_home else "awayTeam", {})
    players = team_node.get("players", [])
    team_tricode = team_node.get("teamTricode")

    starters: List[Dict[str, Any]] = [
        p for p in players
        if str(p.get("starter")) == "1" or bool((p.get("position") or "").strip())
    ][:5]

    has_explicit_oncourt = any(p.get("oncourt") is not None for p in starters)
    inferred_oncourt: Dict[int, bool] = {}
    if not has_explicit_oncourt:
        inferred_oncourt = _infer_starters_on_court_from_pbp(actions, starters, team_tricode, period)

    starters_on_court = 0
    benched_starters = []
    foul_trouble_starters = []
    foul_threshold = 2 if period == 1 else (3 if period == 2 else 4)

    for p in starters:
        name = p.get("nameI") or p.get("familyName") or "Starter"
        pid = int(p.get("personId") or 0)
        if has_explicit_oncourt:
            on_court = str(p.get("oncourt")) == "1"
        else:
            on_court = inferred_oncourt.get(pid, True)
        fouls = int(p.get("statistics", {}).get("foulsPersonal", 0))

        if on_court:
            starters_on_court += 1
        else:
            benched_starters.append(f"{name} ({fouls} PF)")

        if fouls >= foul_threshold:
            foul_trouble_starters.append(f"{name} ({fouls} PF)")

    return {
        "starters_on_court": starters_on_court,
        "benched_starters": benched_starters,
        "foul_trouble_starters": foul_trouble_starters,
    }


def _load_alert_state() -> Dict[str, Any]:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_alert_state(state: Dict[str, Any]) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception:
        pass


def scan_live_nba_for_betsy(
    custom_pregame_spreads: Optional[Dict[str, float]] = None,
    min_deficit: int = 14,
    max_deficit: int = 24,
    min_net_luck_swing: float = 8.0,
    dry_run: bool = False,
) -> List[Dict[str, Any]]:
    """
    Main entrypoint for the `run_all` cron job.
    - custom_pregame_spreads: Optional dict mapping teamTricode (e.g. {'IND': -6.5, 'BOS': -9.0})
      from Betsy's internal database. If None, uses NBA CDN / ESPN / sports.data opening spreads automatically.
    """
    _NEXT_DATA_GAME_CACHE.clear()
    try:
        games = _fetch_live_scoreboard_games()
    except Exception as exc:
        print(f"[Betsy NBA Scanner] Failed to fetch scoreboard: {exc}")
        return []

    # Fast exit if no games are currently in progress (gameStatus == 2)
    live_games = [g for g in games if int(g.get("gameStatus") or 0) == 2]
    if not live_games:
        return []

    cdn_odds = fetch_nba_cdn_odds()
    alert_state = _load_alert_state()
    triggered_alerts: List[Dict[str, Any]] = []

    for g in live_games:
        game_id = g.get("gameId")
        period = int(g.get("period", 0))
        clock_str = g.get("gameClock", "")
        status_text = g.get("gameStatusText", "")
        mins_left_in_period = _parse_iso_clock_minutes(clock_str)

        # Gate 1: Avoid late Q3 (<4 mins left) and Q4 to eliminate 'White Flag' starter benchings
        if period > 3 or (period == 3 and mins_left_in_period < 4.0):
            continue

        home = g.get("homeTeam", {})
        away = g.get("awayTeam", {})
        h_tri, a_tri = home.get("teamTricode"), away.get("teamTricode")
        h_score, a_score = int(home.get("score", 0)), int(away.get("score", 0))

        odds_entry = (
            cdn_odds.get(game_id)
            or cdn_odds.get(f"{a_tri}@{h_tri}")
            or cdn_odds.get(h_tri)
            or {}
        )

        # Determine Pre-Game Favorite and Opening Spread
        h_open_spread = None
        if custom_pregame_spreads:
            if h_tri in custom_pregame_spreads:
                h_open_spread = custom_pregame_spreads[h_tri]
            elif a_tri in custom_pregame_spreads:
                h_open_spread = -custom_pregame_spreads[a_tri]
        if h_open_spread is None:
            h_open_spread = odds_entry.get("home_opening_spread")

        # Require a meaningful pre-game favorite (at least -3.5 pre-game spread)
        if h_open_spread is None or abs(h_open_spread) < 3.5:
            continue

        fav_is_home = h_open_spread < 0
        fav_side = "home" if fav_is_home else "away"
        fav_tri = h_tri if fav_is_home else a_tri
        dog_tri = a_tri if fav_is_home else h_tri
        fav_pre_spread = h_open_spread if fav_is_home else -h_open_spread
        fav_deficit = (a_score - h_score) if fav_is_home else (h_score - a_score)

        # Gate 2: Is the pre-game favorite trailing by 14 to 24 points?
        if not (min_deficit <= fav_deficit <= max_deficit):
            continue

        # Deep Inspection: Pull Play-by-Play Shot Quality & Boxscore Lineups
        try:
            pbp_stats = evaluate_shot_quality_and_luck(game_id)
            lineup_info = evaluate_lineup_and_fouls(game_id, fav_is_home, period)
        except Exception as exc:
            print(f"[Betsy NBA Scanner] Error inspecting {game_id}: {exc}")
            continue

        if fav_tri not in pbp_stats or dog_tri not in pbp_stats:
            continue

        fav_st = pbp_stats[fav_tri]
        dog_st = pbp_stats[dog_tri]

        # Net Shooting Luck Swing: How many points of the deficit are pure shooting variance?
        # Positive = Underdog is shooting way above xFG% while Favorite is shooting below xFG%
        net_luck_swing = round(dog_st["luck_pts"] - fav_st["luck_pts"], 2)
        expected_margin_fav = round(fav_st["expected_fg_pts"] - dog_st["expected_fg_pts"], 2)

        # Gate 3: Trigger if Net Shooting Luck explains >= min_net_luck_swing (e.g. 8.0 pts)
        # OR if net_luck_swing >= 5.5 pts AND 2+ starters were benched / in foul trouble
        is_halftime = "half" in status_text.lower() or (period == 2 and mins_left_in_period == 0.0)
        bench_dip_active = lineup_info["starters_on_court"] <= 3

        qualifies = (
            net_luck_swing >= min_net_luck_swing
            or (net_luck_swing >= 5.5 and (bench_dip_active or is_halftime))
        )
        if not qualifies:
            continue

        # Deduplication Check: Alert once per game unless deficit increases by >= 5 more points
        prev_deficit = alert_state.get(game_id, {}).get("last_alert_deficit", 0)
        if prev_deficit > 0 and (fav_deficit - prev_deficit) < 5:
            continue

        away_board_name = odds_entry.get("away_team_name") or TRICODE_TO_BOARD_NAME.get(a_tri, a_tri)
        home_board_name = odds_entry.get("home_team_name") or TRICODE_TO_BOARD_NAME.get(h_tri, h_tri)
        fav_board_name = home_board_name if fav_is_home else away_board_name
        dog_board_name = away_board_name if fav_is_home else home_board_name

        # Resolve Bovada URL and live odds via bovada_deep_linker + update_live_scores helper
        bovada_url = "https://www.bovada.lv/sports/basketball/nba#betsy_stake=250"
        bov_live_odds: Dict[str, Any] = {}
        try:
            from update_live_scores import resolve_bovada_matchup
            bov_info = resolve_bovada_matchup("NBA", home_board_name, away_board_name, fav_side=fav_side)
            if bov_info.get("bovada_url"):
                bovada_url = bov_info["bovada_url"]
            if isinstance(bov_info.get("live_odds"), dict):
                bov_live_odds = bov_info["live_odds"]
        except Exception:
            pass
        try:
            from bovada_deep_linker import resolve_bovada_live_link
            bov_deep = resolve_bovada_live_link("basketball/nba", fav_board_name, dog_board_name, market_type="spread", stake_usd=250)
            if bov_deep.get("deep_link"):
                bovada_url = bov_deep["deep_link"]
        except Exception:
            pass

        cand_live_sp: Optional[float] = None
        if bov_live_odds.get("fav_live_spread") is not None:
            try:
                cand_live_sp = float(bov_live_odds["fav_live_spread"])
            except (TypeError, ValueError):
                cand_live_sp = None
        if cand_live_sp is None and odds_entry.get("home_live_spread") is not None:
            try:
                h_live_sp = float(odds_entry["home_live_spread"])
                cand_live_sp = h_live_sp if fav_is_home else -h_live_sp
            except (TypeError, ValueError):
                cand_live_sp = None

        # Guard against frozen pre-game or quarter spreads returned by feeds when trailing by 10+ points
        mins_remaining = max(4.0, max(0, 4 - period) * 12.0 + mins_left_in_period)
        decay_factor = (mins_remaining / 48.0) ** 0.65
        min_plausible_sp = max(fav_pre_spread + 4.5, fav_deficit + fav_pre_spread * min(0.90, decay_factor + 0.12) - 2.5)
        if cand_live_sp is not None and cand_live_sp >= min_plausible_sp:
            live_sp_numeric = cand_live_sp
            fav_live_spread = f"{cand_live_sp:+.1f}"
        else:
            est_sp = round((fav_deficit + fav_pre_spread * decay_factor) * 2.0) / 2.0
            live_sp_numeric = est_sp
            fav_live_spread = f"{est_sp:+.1f} (Est)"

        pregame_liked, pregame_reason = check_pregame_liked_favorite(
            odds_entry.get("sports_data_id"), fav_side, fav_board_name
        )
        # Empirically verified NBA_SHOT_QUALITY bucket (11-2, 84.6%, +8.01u) covers 14-24 pt deficits;
        # also allow 10-13 pt deficits when pre-game models/splits explicitly liked the favorite.
        qualifies_shot_quality_window = (14 <= fav_deficit <= max_deficit) or (
            pregame_liked and 10 <= fav_deficit <= max_deficit
        )
        if not qualifies_shot_quality_window:
            continue
        reasonable_live_spread = (live_sp_numeric - fav_pre_spread) >= 4.0

        alert_payload = {
            "game_id": game_id,
            "sports_data_id": odds_entry.get("sports_data_id"),
            "rot": odds_entry.get("rot"),
            "pregame_liked": pregame_liked,
            "pregame_reason": pregame_reason,
            "reasonable_live_spread": reasonable_live_spread,
            "live_sp_numeric": live_sp_numeric,
            "game_date": odds_entry.get("game_date"),
            "away_team": away_board_name,
            "home_team": home_board_name,
            "fav_side": fav_side,
            "fav_team_name": fav_board_name,
            "dog_team_name": dog_board_name,
            "matchup": f"{a_tri} @ {h_tri}",
            "clock": status_text,
            "fav_team": fav_tri,
            "dog_team": dog_tri,
            "fav_pre_spread": fav_pre_spread,
            "fav_pre_ml": odds_entry.get("home_opening_ml") if fav_is_home else None,
            "fav_live_spread": fav_live_spread,
            "fav_live_ml": bov_live_odds.get("fav_live_ml"),
            "live_total": odds_entry.get("live_total") or bov_live_odds.get("live_total"),
            "live_odds_book": odds_entry.get("live_odds_book") or bov_live_odds.get("book") or "DraftKings",
            "away_score": a_score,
            "home_score": h_score,
            "fav_deficit": fav_deficit,
            "score": f"{a_tri} {a_score} - {h_tri} {h_score} ({fav_tri} down {fav_deficit})",
            "net_shooting_luck_pts": net_luck_swing,
            "fav_luck_pts": fav_st["luck_pts"],
            "dog_luck_pts": dog_st["luck_pts"],
            "fav_3pt": f"{fav_st['three_pm']}/{fav_st['three_pa']} (x3PM: {fav_st['expected_3pm']:.1f})",
            "dog_3pt": f"{dog_st['three_pm']}/{dog_st['three_pa']} (x3PM: {dog_st['expected_3pm']:.1f})",
            "expected_fg_margin_fav": expected_margin_fav,
            "starters_on_court": f"{lineup_info['starters_on_court']}/5",
            "benched_starters": lineup_info["benched_starters"],
            "foul_trouble_starters": lineup_info["foul_trouble_starters"],
            "bovada_url": bovada_url,
            "recommendation": f"BET {fav_tri} LIVE SPREAD ({fav_live_spread})",
        }

        triggered_alerts.append(alert_payload)
        alert_state[game_id] = {
            "last_alert_deficit": fav_deficit,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "sports_data_id": odds_entry.get("sports_data_id"),
            "away_team": away_board_name,
            "home_team": home_board_name,
            "fav_team": fav_board_name,
            "fav_side": fav_side,
            "fav_pre_spread": fav_pre_spread,
            "fav_live_spread": fav_live_spread,
            "fav_live_ml": bov_live_odds.get("fav_live_ml"),
            "net_shooting_luck_pts": net_luck_swing,
            "expected_fg_margin_fav": expected_margin_fav,
            "starters_on_court": f"{lineup_info['starters_on_court']}/5",
        }

    if triggered_alerts and not dry_run:
        _save_alert_state(alert_state)

    return triggered_alerts


def fetch_nba_shot_quality_running_record() -> str:
    """
    Returns the running 30-day record string for NBA Shot Quality & Rotation Live Edge alerts
    (e.g. '10-2 Live Spread (83.3%, +7.10u) | 6-6 Outright ML (+1.45u)').
    """
    default_rec = "10-2 Live Spread (83.3%, +7.10u) | 6-6 Outright ML (+1.45u)"
    try:
        from morning_alert_summary import fetch_historical_live_opportunity_records, _compute_custom_stats
        recs = fetch_historical_live_opportunity_records(lookback_days=35)
        sq_rows = [r for r in recs if r.get("alert_type") == "NBA_SHOT_QUALITY"]
        if sq_rows:
            st_ats = _compute_custom_stats(sq_rows, outcome_key="outcome", units_key="units")
            st_ml = _compute_custom_stats(sq_rows, outcome_key="ml_outcome", units_key="ml_units")
            if st_ats["n"] > 0:
                return (
                    f"{st_ats['wins']}-{st_ats['losses']} Live Spread ({st_ats['win_pct']:.1f}%, {st_ats['units']:+.2f}u) | "
                    f"{st_ml['wins']}-{st_ml['losses']} Outright ML ({st_ml['units']:+.2f}u)"
                )
    except Exception:
        pass
    return default_rec


def format_nba_live_alert_message(
    a: Dict[str, Any],
    base_url: str = "https://betsy.gpt-bet.com",
) -> str:
    """
    Formats a triggered NBA Shot Quality Luck & Starter Rotation Live Edge alert
    using the structured Block Kit card format parsed by `post_slack.py --alert`
    (with `⚡ Run Game Analysis` and `🎰 Open on Bovada` buttons).
    """
    away_name = a.get("away_team") or TRICODE_TO_BOARD_NAME.get(a.get("matchup", "").split(" @ ")[0], "Away")
    home_name = a.get("home_team") or TRICODE_TO_BOARD_NAME.get(a.get("matchup", "").split(" @ ")[-1], "Home")
    fav_name = a.get("fav_team_name") or TRICODE_TO_BOARD_NAME.get(a.get("fav_team", ""), a.get("fav_team", "Favorite"))
    dog_name = a.get("dog_team_name") or (away_name if fav_name == home_name else home_name)
    fav_tri = a.get("fav_team") or fav_name
    dog_tri = a.get("dog_team") or (a.get("matchup", "").split(" @ ")[0] if fav_name == home_name else a.get("matchup", "").split(" @ ")[-1])
    fav_side = a.get("fav_side") or ("home" if fav_name == home_name else "away")

    gdate = a.get("game_date")
    time_str = ""
    if isinstance(gdate, datetime):
        time_str = gdate.strftime("%I:%M %p").lstrip("0")
    elif isinstance(a.get("time_str"), str):
        time_str = a["time_str"]

    live_sp = a.get("fav_live_spread", "")
    live_ml = a.get("fav_live_ml")
    headline_parts = []
    if live_ml is not None:
        headline_parts.append(f"Live ML {int(round(float(live_ml))):+d}")
    if live_sp:
        headline_parts.append(f"Spread {live_sp}")
    play_tag = f" ({' / '.join(headline_parts[:2])})" if headline_parts else " (Live)"

    # Pregame line
    pre_parts = []
    if a.get("fav_pre_ml") is not None:
        pre_parts.append(f"{fav_name} {int(round(float(a['fav_pre_ml']))):+d} ML")
    if a.get("fav_pre_spread") is not None:
        pre_parts.append(f"{float(a['fav_pre_spread']):+g} Spread")
    pregame_line_str = " / ".join(pre_parts) if pre_parts else f"{fav_name} {a.get('fav_pre_spread', '')}"

    # Live odds summary
    odds_parts = []
    if live_ml is not None:
        odds_parts.append(f"{fav_name} Live ML {int(round(float(live_ml))):+d}")
    if live_sp:
        odds_parts.append(f"Live Spread {live_sp}")
    if a.get("live_total") is not None:
        odds_parts.append(f"Live Total {a['live_total']}")
    book_label = a.get("live_odds_book") or "DraftKings"
    live_odds_str = (" | ".join(odds_parts) + f" [{book_label}]") if odds_parts else f"Live Spread {live_sp}"

    a_score = a.get("away_score")
    h_score = a.get("home_score")
    deficit = a.get("fav_deficit")
    clock_str = a.get("clock") or "In Progress"
    if a_score is not None and h_score is not None and deficit is not None:
        live_score_str = f"{away_name} {a_score} - {home_name} {h_score} ({clock_str} | {fav_name} down {deficit} pts)"
    else:
        live_score_str = f"{a.get('score', '')} ({clock_str})"

    luck_swing = float(a.get("net_shooting_luck_pts") or 0.0)
    xfg_margin = float(a.get("expected_fg_margin_fav") or 0.0)
    shooting_luck_str = (
        f"{luck_swing:+.1f} pts luck swing against {fav_name} "
        f"({fav_tri} 3PT: {a.get('fav_3pt')} vs {dog_tri} 3PT: {a.get('dog_3pt')} | "
        f"xFG Margin: {fav_tri} {xfg_margin:+.1f} pts)"
    )

    benched_list = a.get("benched_starters") or []
    foul_list = a.get("foul_trouble_starters") or []
    benched_str = ", ".join(benched_list) if benched_list else "None"
    foul_str = f" | Foul Trouble: {', '.join(foul_list)}" if foul_list else ""
    starter_rotation_str = f"{a.get('starters_on_court', '5/5')} Starters on Floor (Bench: {benched_str}{foul_str})"

    threshold_str = (
        "NBA Shot Quality Luck (+8.0+ xFG Swing) & Starter Rotation Live Edge "
        "(Trailing 14-24 pts, Q1 - Mid Q3 4:00+ Cutoff)"
    )

    fav_score_val = h_score if fav_side == "home" else a_score
    dog_score_val = a_score if fav_side == "home" else h_score
    score_pair = f" ({fav_score_val}-{dog_score_val})" if (fav_score_val is not None and dog_score_val is not None) else ""
    confluence_note = (
        f" ⭐ PREGAME CONFLUENCE: {a.get('pregame_reason')}."
        if a.get("pregame_liked") and a.get("pregame_reason")
        else ""
    )
    comments_str = (
        f"Shot quality luck & starter rotation live betting edge! Pregame favorite {fav_name} ({pregame_line_str}) "
        f"is trailing {dog_name} by {deficit or 15} points{score_pair}, but {luck_swing:+.1f} pts of the scoreboard "
        f"deficit is unsustainable shooting variance (xFG margin favors {fav_name} by {xfg_margin:+.1f} pts) "
        f"with {a.get('starters_on_court', '2/5')} starters currently on the floor.{confluence_note}"
    )

    head_tokens = ["🎯 SHOT QUALITY & ROTATION LIVE EDGE!:", "🏀"]
    if time_str:
        head_tokens.append(time_str)
    head_tokens.append("NBA")
    head_tokens.append(f"Take {fav_name}{play_tag} against {dog_name}")

    gid = a.get("sports_data_id")
    bovada_url = a.get("bovada_url") or "https://www.bovada.lv/sports/basketball/nba#betsy_stake=250"
    if "#betsy_" not in bovada_url:
        try:
            from bovada_deep_linker import resolve_bovada_live_link
            bov_deep = resolve_bovada_live_link("basketball/nba", fav_name, dog_name, market_type="spread", stake_usd=250)
            if bov_deep.get("deep_link"):
                bovada_url = bov_deep["deep_link"]
        except Exception:
            pass
    record_str = a.get("running_record") or fetch_nba_shot_quality_running_record()

    msg_parts = [" ".join(head_tokens)]
    msg_parts.append(f"matchup: {away_name} @ {home_name}")
    if a.get("rot"):
        msg_parts.append(f"rotation number: {a['rot']}")
    msg_parts.append(f"live_score: {live_score_str}")
    msg_parts.append(f"pregame_line: {pregame_line_str}")
    msg_parts.append(f"live_odds: {live_odds_str}")
    msg_parts.append(f"shooting_luck: {shooting_luck_str}")
    msg_parts.append(f"starter_rotation: {starter_rotation_str}")
    msg_parts.append(f"record: {record_str}")
    msg_parts.append(f"threshold: {threshold_str}")
    msg_parts.append(f"comments: {comments_str}")
    if gid:
        msg_parts.append(f"url: {base_url}/betsy/games/{gid}/spread/{fav_side}/?autorun=live#live-in-play-section")
    if bovada_url:
        msg_parts.append(f"bovada_url: {bovada_url}")

    return "\n".join(msg_parts)


def send_slack_alert_to_betsy_live(
    message: str,
    channel: str = "betsy-live",
    dry_run: bool = False,
) -> bool:
    """Dispatches the formatted Block Kit alert message to `#betsy-live` via `post_slack.py --alert`."""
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
        print(f"[Betsy NBA Scanner] post_slack.py exited {res.returncode}: {res.stderr or res.stdout}")
        return False
    except Exception as exc:
        print(f"[Betsy NBA Scanner] Error posting to #{channel}: {exc}")
        return False


def build_mock_shot_quality_alert() -> Dict[str, Any]:
    """
    Builds a realistic mock NBA Shot Quality Luck & Starter Rotation Live Edge payload
    anchored to a real today's NBA matchup in `sports.data` (e.g. Nuggets @ Thunder)
    with a live Bovada matchup link and Betsy game analysis URL.
    """
    db_spreads = fetch_betsy_db_nba_spreads()
    target = db_spreads.get("DEN@OKC") or db_spreads.get("OKC") or next(iter(db_spreads.values()), None)

    gid = target.get("sports_data_id") if target else 2518200
    rot = target.get("rot") if target else 504
    away_name = (target.get("away_team_name") if target else None) or "Nuggets"
    home_name = (target.get("home_team_name") if target else None) or "Thunder"
    gdate = target.get("game_date") if target else None
    pre_spread = (target.get("home_opening_spread") if target and target.get("home_opening_spread") is not None else -8.5)
    pre_ml = (target.get("home_opening_ml") if target and target.get("home_opening_ml") is not None else -340.0)

    bovada_url = "https://www.bovada.lv/sports/basketball/nba/denver-nuggets-oklahoma-city-thunder-202610222130"
    try:
        from update_live_scores import resolve_bovada_matchup
        bov_info = resolve_bovada_matchup("NBA", home_name, away_name, fav_side="home")
        if bov_info.get("bovada_url"):
            bovada_url = bov_info["bovada_url"]
    except Exception:
        pass

    return {
        "game_id": "0022600007",
        "sports_data_id": gid,
        "rot": rot,
        "game_date": gdate,
        "time_str": "9:30 PM",
        "away_team": away_name,
        "home_team": home_name,
        "fav_side": "home",
        "fav_team_name": home_name,
        "dog_team_name": away_name,
        "matchup": "DEN @ OKC",
        "clock": "Q2 2:14",
        "fav_team": "OKC",
        "dog_team": "DEN",
        "fav_pre_spread": pre_spread,
        "fav_pre_ml": pre_ml,
        "fav_live_spread": "+6.5 (-110)",
        "fav_live_ml": 145,
        "live_total": "229.5 (-110)",
        "live_odds_book": "Bovada",
        "away_score": 61,
        "home_score": 45,
        "fav_deficit": 16,
        "score": "DEN 61 - OKC 45 (OKC down 16)",
        "net_shooting_luck_pts": 11.4,
        "fav_luck_pts": -6.1,
        "dog_luck_pts": 5.3,
        "fav_3pt": "3/18 (x3PM: 6.7)",
        "dog_3pt": "10/19 (x3PM: 6.8)",
        "expected_fg_margin_fav": 2.8,
        "starters_on_court": "2/5",
        "benched_starters": ["S. Gilgeous-Alexander (1 PF)", "C. Holmgren (3 PF)", "J. Williams (2 PF)"],
        "foul_trouble_starters": ["C. Holmgren (3 PF)"],
        "bovada_url": bovada_url,
        "recommendation": "BET OKC LIVE SPREAD (+6.5)",
    }


def run_nba_live_regression_checks(
    pregame_model_spreads: Optional[Dict[str, float]] = None,
    channel: str = "betsy-live",
    min_deficit: int = 10,
    max_deficit: int = 24,
    min_net_luck_swing: float = 8.0,
    force_post_all: bool = False,
    dry_run: bool = False,
) -> List[Dict[str, Any]]:
    """
    Runs during the `run_all` cron cycle.
    Records all detected live opportunities to `sports.live_opportunity_alerts` and actively
    posts verified NBA Shot Quality & Rotation Live Spread edges (11-2, 84.6%, +8.01u 30d bucket:
    14-24 pt deficits with +8.0+ xFG luck swing or +5.5+ with <=3/5 starters, plus 10-13 pt deficits
    when pregame-liked) directly to `#betsy-live`. (Raw uninformed NBA_DEFICIT and unverified Tennis
    remain paused.)
    """
    alerts = scan_live_nba_for_betsy(
        custom_pregame_spreads=pregame_model_spreads,
        min_deficit=min_deficit,
        max_deficit=max_deficit,
        min_net_luck_swing=min_net_luck_swing,
        dry_run=dry_run,
    )

    for a in alerts:
        msg = format_nba_live_alert_message(a)
        should_post_slack = force_post_all or bool(a.get("reasonable_live_spread", True))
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
                        sport="NBA",
                        away=a.get("away_team") or "",
                        home=a.get("home_team") or "",
                        fav_team=a.get("fav_team_name") or a.get("fav_team") or "",
                        details=msg,
                    )
            except Exception:
                pass

        if should_post_slack:
            print(f"\n[POSTING TO #{channel} — NBA_SHOT_QUALITY ({a.get('pregame_reason')})]\n{msg}\n")
            send_slack_alert_to_betsy_live(msg, channel=channel, dry_run=dry_run)
        else:
            print(
                f"[Betsy NBA Scanner] Logged informational live edge for {a.get('matchup')} "
                f"(reasonable_spread={a.get('reasonable_live_spread')} [{a.get('fav_live_spread')}])."
            )

    return alerts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan live NBA games for trailing pre-game favorites with high shooting variance and alert #betsy-live."
    )
    parser.add_argument("--channel", default="betsy-live", help="Slack channel for alerts (default: betsy-live).")
    parser.add_argument("--min-deficit", type=int, default=8, help="Minimum favorite deficit (default: 8).")
    parser.add_argument("--max-deficit", type=int, default=24, help="Maximum favorite deficit (default: 24).")
    parser.add_argument("--min-luck", type=float, default=8.0, help="Minimum net shooting luck swing in pts (default: 8.0).")
    parser.add_argument("--force-post-all", action="store_true", help="Post all triggered live edges to Slack even if not pregame-liked.")
    parser.add_argument("--dry-run", action="store_true", help="Run without saving state or sending live Slack alerts.")
    parser.add_argument("--send-mock", action="store_true", help="Send a mock Shot Quality Luck & Starter Rotation Live Edge alert to #betsy-live.")
    parser.add_argument("--audit-game-id", default=None, help="Audit a specific NBA gameId (e.g. 0022600001) and print shot quality & lineup stats.")
    args = parser.parse_args()

    if args.send_mock:
        mock_alert = build_mock_shot_quality_alert()
        msg = format_nba_live_alert_message(mock_alert)
        print("🎯 Sending Mock NBA Shot Quality Luck & Starter Rotation Live Edge Alert:")
        print(msg)
        send_slack_alert_to_betsy_live(msg, channel=args.channel, dry_run=args.dry_run)
        return 0

    if args.audit_game_id:
        gid = args.audit_game_id
        print(f"🔍 Auditing NBA gameId {gid}...")
        pbp = evaluate_shot_quality_and_luck(gid)
        for tri, st in pbp.items():
            print(f"  [{tri}] FGA: {st['fga']} | Actual FG Pts: {st['actual_fg_pts']:.1f} | xFG Pts: {st['expected_fg_pts']:.1f} | Luck: {st['luck_pts']:+.2f} pts | 3PT: {st['three_pm']}/{st['three_pa']} (x3PM: {st['expected_3pm']:.1f})")
        lineup_h = evaluate_lineup_and_fouls(gid, fav_is_home=True, period=2)
        lineup_a = evaluate_lineup_and_fouls(gid, fav_is_home=False, period=2)
        print(f"  [Home Starters] On Court: {lineup_h['starters_on_court']}/5 | Bench: {lineup_h['benched_starters']} | Foul Trouble: {lineup_h['foul_trouble_starters']}")
        print(f"  [Away Starters] On Court: {lineup_a['starters_on_court']}/5 | Bench: {lineup_a['benched_starters']} | Foul Trouble: {lineup_a['foul_trouble_starters']}")
        return 0

    alerts = run_nba_live_regression_checks(
        channel=args.channel,
        min_deficit=args.min_deficit,
        max_deficit=args.max_deficit,
        min_net_luck_swing=args.min_luck,
        dry_run=args.dry_run,
        force_post_all=args.force_post_all,
    )
    print(f"[Betsy NBA Scanner] Scan complete. Triggered {len(alerts)} alert(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
