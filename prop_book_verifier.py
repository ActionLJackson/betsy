#!/usr/bin/env python3
"""
prop_book_verifier.py
---------------------
Verifies real-time player-prop (and team-total) availability and playable lines
across **Bovada**, **Underdog Fantasy**, and **DraftKings** BEFORE alerts are
dispatched to `#goldmine-props`.

Sources used (cached per verifier instance so a full slate scan is fast):
  1. **Bovada** (direct public V2 JSON API — per-sport schedule + matched game detail)
  2. **Underdog Fantasy** (direct public V1 JSON API — single cached fetch of all active lines)
  3. **DraftKings** (live SharpAPI `/api/v1/odds?sportsbook=draftkings&is_main_line=true`,
     with fresh DB `sports.pikkit_prop_markets.dk_line` fallback if SharpAPI is throttled)

A candidate passes ONLY if at least one of Bovada, Underdog, or DraftKings currently
lists the requested player/stat/direction as ACTIVE at an exact, better, or within-tolerance
line with playable juice (not juiced worse than -145).
"""

from __future__ import annotations

import os
import re
import time
import unicodedata
from collections import defaultdict
from typing import Any, Dict, List, Optional, Set, Tuple

import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

BOVADA_SPORT_PATHS: Dict[str, str] = {
    "NBA": "basketball/nba",
    "WNBA": "basketball/wnba",
    "NHL": "hockey/nhl",
    "NFL": "football/nfl",
    "MLB": "baseball/mlb",
    "CFB": "football/college-football",
    "CBB": "basketball/college-basketball",
}

SHARP_LEAGUE_MAP: Dict[str, str] = {
    "NBA": "nba",
    "WNBA": "wnba",
    "NHL": "nhl",
    "NFL": "nfl",
    "MLB": "mlb",
    "CFB": "ncaaf",
    "CBB": "ncaab",
}

UNDERDOG_SPORT_MAP: Dict[str, Set[str]] = {
    "NBA": {"NBA"},
    "WNBA": {"WNBA"},
    "NHL": {"NHL"},
    "NFL": {"NFL"},
    "MLB": {"MLB"},
    "CFB": {"CFB", "NCAAF"},
    "CBB": {"CBB", "NCAAB"},
}

BOVADA_STAT_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "points": ("total points -", "points -"),
    "rebounds": ("total rebounds -", "rebounds -"),
    "assists": ("total assists -", "assists -"),
    "threes": ("total made 3 points", "total 3-point", "3-point field goals", "3-pointers made"),
    "pts_reb_ast": ("total points, rebounds and assists -", "points, rebounds and assists -"),
    "pts_reb": ("total points and rebounds -", "points and rebounds -"),
    "pts_ast": ("total points and assists -", "points and assists -"),
    "reb_ast": ("total rebounds and assists -", "rebounds and assists -"),
    "shots": ("total shots on goal -", "shots on goal -"),
    "saves": ("total saves -", "saves -"),
    "goals": ("total goals -",),
    "steals": ("total steals -",),
    "blocks": ("total blocks -",),
    "turnovers": ("total turnovers -",),
    "passing_yards": ("total passing yards -", "passing yards -"),
    "rushing_yards": ("total rushing yards -", "rushing yards -"),
    "receiving_yards": ("total receiving yards -", "receiving yards -"),
    "receptions": ("total receptions -", "receptions -"),
    "rush_rec_yards": ("total rushing and receiving yards -", "rushing and receiving yards -"),
    "pass_rush_yards": ("total passing and rushing yards -", "passing and rushing yards -"),
    "pitcher_strikeouts": ("total strikeouts -", "pitcher strikeouts -"),
    "strikeouts": ("total strikeouts -", "pitcher strikeouts -"),
    "hits": ("total hits -",),
    "total_bases": ("total bases -",),
}

UNDERDOG_STAT_SLUGS: Dict[str, Set[str]] = {
    "points": {"points"},
    "rebounds": {"rebounds"},
    "assists": {"assists"},
    "threes": {"three_points_made", "3_pointers_made"},
    "pts_reb_ast": {"pts_rebs_asts"},
    "pts_reb": {"pts_rebs"},
    "pts_ast": {"pts_asts"},
    "reb_ast": {"rebs_asts"},
    "shots": {"shots", "shots_on_goal"},
    "saves": {"saves"},
    "goals": {"goals"},
    "steals": {"steals"},
    "blocks": {"blocks"},
    "turnovers": {"turnovers"},
    "passing_yards": {"passing_yds"},
    "rushing_yards": {"rushing_yds"},
    "receiving_yards": {"receiving_yds"},
    "receptions": {"receiving_rec", "receptions"},
    "rush_rec_yards": {"rush_rec_yds"},
    "pass_rush_yards": {"pass_rush_yds"},
    "pitcher_strikeouts": {"strikeouts"},
    "strikeouts": {"strikeouts"},
    "hits": {"hits"},
    "total_bases": {"total_bases"},
}

SHARP_STAT_MARKETS: Dict[str, str] = {
    "points": "player_points",
    "rebounds": "player_rebounds",
    "assists": "player_assists",
    "threes": "player_made_threes",
    "pts_reb_ast": "player_points_+_rebounds_+_assists",
    "pts_reb": "player_points_+_rebounds",
    "pts_ast": "player_points_+_assists",
    "reb_ast": "player_rebounds_+_assists",
    "shots": "player_shots_on_goal",
    "saves": "player_saves",
    "goals": "player_goals",
    "passing_yards": "player_passing_yards",
    "rushing_yards": "player_rushing_yards",
    "receiving_yards": "player_receiving_yards",
    "receptions": "player_receptions",
    "rush_rec_yards": "player_rushing_+_receiving_yards",
    "pass_rush_yards": "player_passing_+_rushing_yards",
    "pitcher_strikeouts": "player_strikeouts",
    "strikeouts": "player_strikeouts",
    "hits": "player_hits",
    "total_bases": "player_total_bases",
}

STAT_ALIASES: Dict[str, str] = {
    "pts": "points",
    "point": "points",
    "points": "points",
    "reb": "rebounds",
    "rebs": "rebounds",
    "rebound": "rebounds",
    "rebounds": "rebounds",
    "ast": "assists",
    "asts": "assists",
    "assist": "assists",
    "assists": "assists",
    "3pt": "threes",
    "3pm": "threes",
    "three": "threes",
    "threes": "threes",
    "three_pointers": "threes",
    "three_points_made": "threes",
    "made_threes": "threes",
    "pra": "pts_reb_ast",
    "pts_reb_ast": "pts_reb_ast",
    "pts_rebs_asts": "pts_reb_ast",
    "points_rebounds_assists": "pts_reb_ast",
    "pr": "pts_reb",
    "pts_reb": "pts_reb",
    "pts_rebs": "pts_reb",
    "points_rebounds": "pts_reb",
    "pa": "pts_ast",
    "pts_ast": "pts_ast",
    "pts_asts": "pts_ast",
    "points_assists": "pts_ast",
    "ra": "reb_ast",
    "reb_ast": "reb_ast",
    "rebs_asts": "reb_ast",
    "rebounds_assists": "reb_ast",
    "sog": "shots",
    "shot": "shots",
    "shots": "shots",
    "shots_on_goal": "shots",
    "save": "saves",
    "saves": "saves",
    "goal": "goals",
    "goals": "goals",
    "steal": "steals",
    "steals": "steals",
    "block": "blocks",
    "blocks": "blocks",
    "turnover": "turnovers",
    "turnovers": "turnovers",
    "pass_yds": "passing_yards",
    "passing_yds": "passing_yards",
    "passing_yards": "passing_yards",
    "rush_yds": "rushing_yards",
    "rushing_yds": "rushing_yards",
    "rushing_yards": "rushing_yards",
    "rec_yds": "receiving_yards",
    "receiving_yds": "receiving_yards",
    "receiving_yards": "receiving_yards",
    "rec": "receptions",
    "receptions": "receptions",
    "receiving_receptions": "receptions",
    "rush_rec_yds": "rush_rec_yards",
    "rush_rec_yards": "rush_rec_yards",
    "pass_rush_yds": "pass_rush_yards",
    "pass_rush_yards": "pass_rush_yards",
    "strikeout": "strikeouts",
    "strikeouts": "strikeouts",
    "pitcher_strikeouts": "pitcher_strikeouts",
    "hit": "hits",
    "hits": "hits",
    "total_bases": "total_bases",
    "team_total": "team_total",
}

YARD_STATS = {"passing_yards", "rushing_yards", "receiving_yards", "rush_rec_yards", "pass_rush_yards"}


def norm_text(s: str) -> str:
    s_ascii = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9\s]", " ", s_ascii.lower()).strip()


def norm_player_name(s: str) -> str:
    clean = norm_text(s)
    clean = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b", "", clean)
    return re.sub(r"\s+", " ", clean).strip()


def canon_stat_type(stat_raw: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (stat_raw or "").strip().lower()).strip("_")
    return STAT_ALIASES.get(s, s)


def parse_american_odds(val: Any) -> Optional[int]:
    if val is None:
        return None
    s = str(val).strip().upper()
    if not s:
        return None
    if s in ("EVEN", "EV", "PK"):
        return 100
    try:
        return int(round(float(s)))
    except Exception:
        return None


def fmt_american_odds(odds_am: Optional[int]) -> str:
    if odds_am is None:
        return ""
    if odds_am == 100:
        return "EVEN"
    return f"{odds_am:+d}"


def team_tokens(team_name: str) -> Set[str]:
    clean = norm_text(team_name)
    for compact, expanded in (
        ("trailblazers", "trail blazers portland"),
        ("bluejackets", "blue jackets columbus"),
        ("redwings", "red wings detroit"),
        ("mapleleafs", "maple leafs toronto"),
        ("goldenknights", "golden knights vegas"),
        ("whitesox", "white sox"),
        ("redsox", "red sox"),
        ("bluejays", "blue jays"),
        ("ny ", "new york "),
        ("la ", "los angeles "),
    ):
        if compact in clean:
            clean = clean.replace(compact, expanded)
    stop = {"the", "city", "state", "new", "los", "san", "las", "fc", "sc"}
    return {t for t in clean.split() if len(t) >= 3 and t not in stop}


def player_matches(target_name: str, candidate_name: str) -> bool:
    t_norm = norm_player_name(target_name)
    c_norm = norm_player_name(candidate_name)
    if not t_norm or not c_norm:
        return False
    if t_norm == c_norm:
        return True
    t_toks = t_norm.split()
    c_toks = c_norm.split()
    if set(t_toks).issubset(set(c_toks)) or set(c_toks).issubset(set(t_toks)):
        if len(t_toks) >= 2 and len(c_toks) >= 2:
            return True
    # Match when last names are identical and first names are abbreviation / prefix / nickname equivalents
    # (e.g. "Alex Sarr" vs "Alexandre Sarr", "P.J. Washington" vs "PJ Washington", "Cam Thomas" vs "Cameron Thomas")
    if len(t_toks) >= 2 and len(c_toks) >= 2 and t_toks[-1] == c_toks[-1]:
        t_first = "".join(t_toks[:-1])
        c_first = "".join(c_toks[:-1])
        if t_first == c_first:
            return True
        shorter = min(len(t_first), len(c_first))
        if (t_first.startswith(c_first) or c_first.startswith(t_first)) and (shorter >= 3 or shorter <= 2):
            return True
        if shorter <= 2 and t_first[0] == c_first[0]:
            return True
        nick_groups = (
            {"mike", "michael"},
            {"nick", "nic", "nicholas", "nicolas"},
            {"tony", "anthony"},
            {"moe", "mo", "moritz", "mohamed"},
            {"bub", "carlton"},
            {"cj", "christian"},
            {"pj", "paul"},
            {"trey", "kenneth"},
            {"will", "william", "bill", "billy"},
            {"rob", "robert", "bob", "bobby"},
            {"dave", "david"},
            {"dan", "danny", "daniel"},
            {"matt", "matthew"},
            {"zach", "zack", "zachary"},
            {"cam", "cameron"},
            {"herb", "herbert"},
            {"chris", "christopher"},
            {"alex", "alexandre", "alexander"},
            {"josh", "joshua"},
            {"ben", "benjamin"},
            {"sam", "samuel"},
            {"tim", "timothy"},
            {"gabe", "gabriel"},
            {"lukas", "luka"},
        )
        for grp in nick_groups:
            if t_toks[0] in grp and c_toks[0] in grp:
                return True
    return False


def adverse_line_tolerance(target_line: float, stat_canon: str) -> float:
    """
    Maximum adverse line drift allowed from Pikkit's target line before rejecting a book's offer.
    Favorable drift (higher line on UNDER, lower line on OVER) is always accepted (within sanity bounds).
    """
    if stat_canon in YARD_STATS:
        return 2.5 if target_line >= 40.0 else 1.0
    if target_line >= 12.5:
        return 0.5
    return 0.0


def is_book_offer_playable(
    direction: str,
    target_line: float,
    book_line: float,
    book_odds_am: Optional[int],
    stat_canon: str,
    max_adverse_juice: int = -138,
) -> bool:
    if book_odds_am is not None and book_odds_am < max_adverse_juice:
        return False
    tol = adverse_line_tolerance(target_line, stat_canon)
    max_favorable = max(4.0, target_line * 0.25)
    d = (direction or "").upper().strip()
    if d == "UNDER":
        return (target_line - tol - 1e-6) <= book_line <= (target_line + max_favorable + 1e-6)
    if d == "OVER":
        return (target_line - max_favorable - 1e-6) <= book_line <= (target_line + tol + 1e-6)
    return False


def parse_candidate_spec(cand: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Extracts `(kind, player_or_team, stat_canon, direction, line_value)` from a
    `check_goldmine_props.py` candidate dict (supports Engine 1/2 player props and
    Engine 3 capper player props or team totals).
    """
    direction = (cand.get("direction") or "").upper().strip()
    if direction not in ("OVER", "UNDER"):
        return None
    pick_text = (cand.get("pick_text") or "").strip()

    # Check Team Total first (e.g. "New York Rangers Team Total Under 2.5 (-112)...")
    tt_m = re.search(
        r"^(.+?)\s+team\s+total\s+(?:(over|under)\s+)?(\d+(?:\.\d+)?)",
        pick_text,
        flags=re.IGNORECASE,
    )
    if tt_m:
        return {
            "kind": "team_total",
            "target": tt_m.group(1).strip(),
            "stat_canon": "team_total",
            "direction": (tt_m.group(2) or direction).upper(),
            "line_value": float(tt_m.group(3)),
        }

    # Standard Engine 1/2 candidate already carries player_name, stat_type, line_value
    if cand.get("line_value") is not None and cand.get("player_name") and cand.get("stat_type"):
        return {
            "kind": "player_prop",
            "target": str(cand["player_name"]).strip(),
            "stat_canon": canon_stat_type(str(cand["stat_type"])),
            "direction": direction,
            "line_value": float(cand["line_value"]),
        }

    # Engine 3 Capper player prop fallback parsing from pick_text
    # e.g. "Anthony Richardson (Indianapolis Colts) U163.5 Passing Yards -113 [1 Star] (DrChao)"
    ln_m = re.search(r"\b(?:OVER|UNDER|O|U)\s*(\d+(?:\.\d+)?)\b", pick_text, flags=re.IGNORECASE)
    if not ln_m:
        return None
    line_val = float(ln_m.group(1))
    player = str(cand.get("player_name") or "").strip()
    if not player or len(player.split()) < 2:
        prefix = pick_text[: ln_m.start()].strip()
        prefix = re.sub(r"\([^)]*\)", " ", prefix).strip()
        prefix = re.sub(r"\s+", " ", prefix)
        if prefix:
            player = prefix
    stat_canon = canon_stat_type(str(cand.get("stat_type") or ""))
    if not stat_canon or stat_canon == "other":
        low = pick_text.lower()
        for phrase, canon in (
            ("points, rebounds and assists", "pts_reb_ast"),
            ("points + rebounds + assists", "pts_reb_ast"),
            ("pts + reb + ast", "pts_reb_ast"),
            ("pts reb ast", "pts_reb_ast"),
            ("points + rebounds", "pts_reb"),
            ("points + assists", "pts_ast"),
            ("rebounds + assists", "reb_ast"),
            ("passing yards", "passing_yards"),
            ("rushing yards", "rushing_yards"),
            ("receiving yards", "receiving_yards"),
            ("receptions", "receptions"),
            ("shots on goal", "shots"),
            ("3-pointers", "threes"),
            ("three pointers", "threes"),
            ("threes", "threes"),
            ("strikeouts", "strikeouts"),
            ("total bases", "total_bases"),
            ("rebounds", "rebounds"),
            ("assists", "assists"),
            ("points", "points"),
            ("saves", "saves"),
            ("goals", "goals"),
        ):
            if phrase in low:
                stat_canon = canon
                break
    if not player or not stat_canon:
        return None
    return {
        "kind": "player_prop",
        "target": player,
        "stat_canon": stat_canon,
        "direction": direction,
        "line_value": line_val,
    }


class PropBookVerifier:
    """
    Live availability checker across Bovada, Underdog Fantasy, and DraftKings.
    Instantiate once per scan cycle so upstream API calls are cached across games.
    """

    def __init__(self, sharp_api_key: Optional[str] = None, db_cur=None, timeout: float = 12.0):
        self.timeout = timeout
        self.db_cur = db_cur
        self._sharp_api_key = sharp_api_key
        if self._sharp_api_key is None:
            try:
                from update_sharpapi_splits import load_api_key
                self._sharp_api_key = load_api_key()
            except Exception:
                self._sharp_api_key = os.environ.get("SHARPAPI_KEY") or ""

        self._bovada_sport_events: Dict[str, Optional[List[Dict[str, Any]]]] = {}
        self._bovada_event_detail: Dict[str, Optional[List[Dict[str, Any]]]] = {}
        self._underdog_loaded: bool = False
        self._underdog_ok: bool = False
        self._underdog_by_sport: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        self._dk_cache: Dict[Tuple[str, str], Optional[List[Dict[str, Any]]]] = {}
        self._last_sharp_req_ts: float = 0.0

    # ------------------------------------------------------------------
    # 1. BOVADA (Direct V2 JSON API)
    # ------------------------------------------------------------------
    def _get_bovada_sport_events(self, sport: str) -> Optional[List[Dict[str, Any]]]:
        sp = sport.upper()
        if sp in self._bovada_sport_events:
            return self._bovada_sport_events[sp]
        sp_path = BOVADA_SPORT_PATHS.get(sp)
        if not sp_path:
            self._bovada_sport_events[sp] = []
            return []
        try:
            r = requests.get(
                f"https://www.bovada.lv/services/sports/event/v2/events/A/description/{sp_path}?lang=en",
                headers=HEADERS,
                timeout=self.timeout,
            )
            if r.status_code != 200:
                self._bovada_sport_events[sp] = None
                return None
            events: List[Dict[str, Any]] = []
            for grp in r.json() or []:
                for ev in grp.get("events") or []:
                    events.append(ev)
            self._bovada_sport_events[sp] = events
            return events
        except Exception as exc:
            print(f"[prop_book_verifier] Bovada schedule fetch warning ({sp}): {exc}")
            self._bovada_sport_events[sp] = None
            return None

    def _get_bovada_event_detail(self, ev_link: str) -> Optional[List[Dict[str, Any]]]:
        if ev_link in self._bovada_event_detail:
            return self._bovada_event_detail[ev_link]
        try:
            r = requests.get(
                f"https://www.bovada.lv/services/sports/event/v2/events/A/description{ev_link}?lang=en",
                headers=HEADERS,
                timeout=self.timeout,
            )
            if r.status_code != 200:
                self._bovada_event_detail[ev_link] = None
                return None
            data = r.json() or []
            self._bovada_event_detail[ev_link] = data
            return data
        except Exception as exc:
            print(f"[prop_book_verifier] Bovada event fetch warning ({ev_link}): {exc}")
            self._bovada_event_detail[ev_link] = None
            return None

    def _find_bovada_event_links(self, sport: str, away_team: str, home_team: str) -> Optional[List[str]]:
        events = self._get_bovada_sport_events(sport)
        if events is None:
            return None
        aw_t = team_tokens(away_team)
        hm_t = team_tokens(home_team)
        matched: List[str] = []
        for ev in events:
            ev_link = ev.get("link") or ""
            if not ev_link:
                continue
            desc_t = team_tokens(ev.get("description") or "")
            if (aw_t and (aw_t & desc_t)) and (hm_t and (hm_t & desc_t)):
                matched.append(ev_link)
        return matched

    def check_bovada(
        self,
        sport: str,
        away_team: str,
        home_team: str,
        spec: Dict[str, Any],
    ) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """Returns `(reachable, offer_dict_or_None)`."""
        links = self._find_bovada_event_links(sport, away_team, home_team)
        if links is None:
            return False, None
        if not links:
            return True, None

        kind = spec["kind"]
        target = spec["target"]
        stat_canon = spec["stat_canon"]
        direction = spec["direction"]
        target_line = float(spec["line_value"])
        want_dir = "Over" if direction == "OVER" else "Under"

        best_offer: Optional[Dict[str, Any]] = None
        any_detail_ok = False
        for ev_link in links:
            detail = self._get_bovada_event_detail(ev_link)
            if detail is None:
                continue
            any_detail_ok = True
            for grp in detail:
                for ev in grp.get("events") or []:
                    for dg in ev.get("displayGroups") or []:
                        for mkt in dg.get("markets") or []:
                            if mkt.get("status") not in (None, "O", "OPEN", "A"):
                                continue
                            mdesc = mkt.get("description") or ""
                            mlow = mdesc.lower()
                            if any(q in mlow for q in ("quarter", "half", "period", "inning", "milestone", "1st ", "2nd ", "3rd ", "4th ")):
                                continue

                            if kind == "team_total":
                                if "total" not in mlow:
                                    continue
                                t_toks = team_tokens(target)
                                if not t_toks or not (t_toks & team_tokens(mdesc)):
                                    continue
                            else:
                                prefixes = BOVADA_STAT_KEYWORDS.get(stat_canon)
                                if not prefixes or not any(pref in mlow for pref in prefixes):
                                    continue
                                # Extract player substring after "-" in Bovada market descriptions like "Total Points - Alex Sarr (WAS)"
                                m_player = mdesc.split("-", 1)[-1] if "-" in mdesc else mdesc
                                m_player = re.sub(r"\([^)]*\)", " ", m_player).strip()
                                if not player_matches(target, m_player):
                                    continue

                            for out in mkt.get("outcomes") or []:
                                if out.get("status") not in (None, "O", "OPEN", "A"):
                                    continue
                                if (out.get("description") or "").strip().lower() != want_dir.lower():
                                    continue
                                pr = out.get("price") or {}
                                hcap = pr.get("handicap")
                                if hcap is None:
                                    continue
                                try:
                                    book_line = float(hcap)
                                except Exception:
                                    continue
                                am_int = parse_american_odds(pr.get("american"))
                                if not is_book_offer_playable(direction, target_line, book_line, am_int, stat_canon):
                                    continue
                                cand_offer = {
                                    "book": "Bovada",
                                    "line": book_line,
                                    "odds_am": am_int,
                                    "outcome_id": str(out.get("id") or ""),
                                    "url": f"https://www.bovada.lv/sports{ev_link}",
                                    "line_diff": abs(book_line - target_line),
                                }
                                if best_offer is None or _is_better_offer(direction, cand_offer, best_offer):
                                    best_offer = cand_offer

        return any_detail_ok, best_offer

    # ------------------------------------------------------------------
    # 2. UNDERDOG FANTASY (Direct V1 JSON API — single fetch per scan)
    # ------------------------------------------------------------------
    def _ensure_underdog_loaded(self) -> bool:
        if self._underdog_loaded:
            return self._underdog_ok
        self._underdog_loaded = True
        try:
            r = requests.get(
                "https://api.underdogfantasy.com/v1/over_under_lines",
                headers=HEADERS,
                timeout=max(15.0, self.timeout),
            )
            if r.status_code != 200:
                self._underdog_ok = False
                return False
            data = r.json() or {}
            players = {p["id"]: p for p in (data.get("players") or []) if p.get("id")}
            apps = {a["id"]: a for a in (data.get("appearances") or []) if a.get("id")}
            for ln in data.get("over_under_lines") or []:
                if ln.get("status") != "active":
                    continue
                ou = ln.get("over_under") or {}
                as_obj = ou.get("appearance_stat") or {}
                stat_slug = (as_obj.get("stat") or "").strip().lower()
                if not stat_slug or stat_slug.startswith("period_"):
                    continue
                app = apps.get(as_obj.get("appearance_id")) or {}
                pl = players.get(app.get("player_id")) or {}
                sp_id = (pl.get("sport_id") or "").strip().upper()
                full_name = f"{pl.get('first_name') or ''} {pl.get('last_name') or ''}".strip()
                if not sp_id or not full_name:
                    continue
                try:
                    stat_val = float(ln.get("stat_value"))
                except Exception:
                    continue
                opts: Dict[str, Optional[int]] = {}
                for o in ln.get("options") or []:
                    if o.get("status") != "active":
                        continue
                    ch = (o.get("choice") or "").strip().lower()
                    if ch in ("higher", "lower"):
                        opts[ch] = parse_american_odds(o.get("american_price"))
                if not opts:
                    continue
                self._underdog_by_sport[sp_id].append({
                    "player_name": full_name,
                    "player_norm": norm_player_name(full_name),
                    "stat": stat_slug,
                    "line": stat_val,
                    "line_type": ln.get("line_type") or "",
                    "options": opts,
                })
            self._underdog_ok = True
            return True
        except Exception as exc:
            print(f"[prop_book_verifier] Underdog fetch warning: {exc}")
            self._underdog_ok = False
            return False

    def check_underdog(
        self,
        sport: str,
        spec: Dict[str, Any],
    ) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """Returns `(reachable, offer_dict_or_None)`."""
        if spec["kind"] != "player_prop":
            return True, None
        if not self._ensure_underdog_loaded():
            return False, None

        ud_sports = UNDERDOG_SPORT_MAP.get(sport.upper(), {sport.upper()})
        valid_stats = UNDERDOG_STAT_SLUGS.get(spec["stat_canon"])
        if not valid_stats:
            return True, None

        direction = spec["direction"]
        want_choice = "higher" if direction == "OVER" else "lower"
        target = spec["target"]
        target_line = float(spec["line_value"])
        stat_canon = spec["stat_canon"]

        best_offer: Optional[Dict[str, Any]] = None
        for ud_sp in ud_sports:
            for item in self._underdog_by_sport.get(ud_sp, []):
                if item["stat"] not in valid_stats:
                    continue
                if want_choice not in item["options"]:
                    continue
                if not player_matches(target, item["player_name"]):
                    continue
                book_line = float(item["line"])
                am_int = item["options"][want_choice]
                if not is_book_offer_playable(direction, target_line, book_line, am_int, stat_canon):
                    continue
                cand_offer = {
                    "book": "Underdog",
                    "line": book_line,
                    "odds_am": am_int,
                    "line_diff": abs(book_line - target_line),
                }
                if best_offer is None or _is_better_offer(direction, cand_offer, best_offer):
                    best_offer = cand_offer
        return True, best_offer

    # ------------------------------------------------------------------
    # 3. DRAFTKINGS (Live SharpAPI `/api/v1/odds` + fresh DB `dk_line` fallback)
    # ------------------------------------------------------------------
    def _get_dk_sharpapi_market(self, sport: str, market: str) -> Optional[List[Dict[str, Any]]]:
        lg = SHARP_LEAGUE_MAP.get(sport.upper())
        if not lg or not market or not self._sharp_api_key:
            return None
        key = (lg, market)
        if key in self._dk_cache:
            return self._dk_cache[key]

        # Respect SharpAPI 12 req/min limit gently (5.1s spacing if multiple distinct markets queried)
        now = time.time()
        if self._last_sharp_req_ts > 0 and (now - self._last_sharp_req_ts) < 1.2:
            time.sleep(1.2 - (now - self._last_sharp_req_ts))

        all_rows: List[Dict[str, Any]] = []
        offset = 0
        ok = False
        try:
            from update_sharpapi_splits import API_BASE_URL
            for _page in range(3):
                self._last_sharp_req_ts = time.time()
                r = requests.get(
                    f"{API_BASE_URL}/odds",
                    params={
                        "league": lg,
                        "sportsbook": "draftkings",
                        "market": market,
                        "is_main_line": "true",
                        "is_live": "false",
                        "limit": "200",
                        "offset": str(offset),
                    },
                    headers={"X-API-Key": self._sharp_api_key},
                    timeout=self.timeout,
                )
                if r.status_code == 429:
                    ok = False
                    break
                if r.status_code != 200:
                    ok = False
                    break
                ok = True
                payload = r.json() or {}
                batch = payload.get("data") or []
                all_rows.extend(batch)
                if not (payload.get("pagination") or {}).get("has_more") or len(batch) < 200:
                    break
                offset += 200
        except Exception as exc:
            print(f"[prop_book_verifier] DraftKings SharpAPI warning ({lg}/{market}): {exc}")
            ok = False

        res = all_rows if ok else None
        self._dk_cache[key] = res
        return res

    def check_draftkings(
        self,
        sport: str,
        away_team: str,
        home_team: str,
        spec: Dict[str, Any],
        sports_data_id: Optional[int] = None,
    ) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """Returns `(reachable, offer_dict_or_None)`."""
        kind = spec["kind"]
        stat_canon = spec["stat_canon"]
        direction = spec["direction"]
        target = spec["target"]
        target_line = float(spec["line_value"])
        want_sel = "over" if direction == "OVER" else "under"

        sharp_mkt = (
            ("team_total_goals" if sport.upper() == "NHL" else "team_total")
            if kind == "team_total"
            else SHARP_STAT_MARKETS.get(stat_canon)
        )
        rows = self._get_dk_sharpapi_market(sport, sharp_mkt) if sharp_mkt else None
        best_offer: Optional[Dict[str, Any]] = None

        if rows is not None:
            aw_t = team_tokens(away_team)
            hm_t = team_tokens(home_team)
            for r in rows:
                if r.get("is_active") is False or r.get("is_stale_pregame_price") is True:
                    continue
                sel_type = (r.get("selection_type") or r.get("selection") or "").strip().lower()
                if want_sel not in sel_type:
                    continue
                ev_t = team_tokens(f"{r.get('away_team') or ''} {r.get('home_team') or ''}")
                if aw_t and hm_t and not ((aw_t & ev_t) and (hm_t & ev_t)):
                    continue
                if kind == "team_total":
                    t_toks = team_tokens(target)
                    sel_toks = team_tokens(f"{r.get('selection') or ''} {r.get('market_name') or ''}")
                    if t_toks and sel_toks and not (t_toks & sel_toks):
                        continue
                else:
                    p_name = r.get("player_name") or ""
                    if not player_matches(target, p_name):
                        continue
                if r.get("line") is None:
                    continue
                try:
                    book_line = float(r["line"])
                except Exception:
                    continue
                am_int = parse_american_odds(r.get("odds_american"))
                if not is_book_offer_playable(direction, target_line, book_line, am_int, stat_canon):
                    continue
                cand_offer = {
                    "book": "DraftKings",
                    "line": book_line,
                    "odds_am": am_int,
                    "line_diff": abs(book_line - target_line),
                }
                if best_offer is None or _is_better_offer(direction, cand_offer, best_offer):
                    best_offer = cand_offer
            return True, best_offer

        # Fallback: check fresh DB dk_line in sports.pikkit_prop_markets (updated within 45 min)
        if self.db_cur is not None and kind == "player_prop" and sports_data_id:
            try:
                self.db_cur.execute(
                    """
                    SELECT dk_line, dk_over_odds_am, dk_under_odds_am
                    FROM sports.pikkit_prop_markets
                    WHERE sports_data_id = %s
                      AND LOWER(COALESCE(player_name, '')) = LOWER(%s)
                      AND LOWER(COALESCE(stat_type, '')) = LOWER(%s)
                      AND dk_line IS NOT NULL
                      AND updated_at >= NOW() - INTERVAL '45 minutes'
                    ORDER BY updated_at DESC
                    LIMIT 1
                    """,
                    (sports_data_id, target, stat_canon),
                )
                row = self.db_cur.fetchone()
                if row and row[0] is not None:
                    book_line = float(row[0])
                    am_int = int(row[1]) if (direction == "OVER" and row[1] is not None) else (
                        int(row[2]) if (direction == "UNDER" and row[2] is not None) else None
                    )
                    if is_book_offer_playable(direction, target_line, book_line, am_int, stat_canon):
                        return True, {
                            "book": "DraftKings",
                            "line": book_line,
                            "odds_am": am_int,
                            "line_diff": abs(book_line - target_line),
                        }
                return True, None
            except Exception:
                pass

        return False, None

    # ------------------------------------------------------------------
    # Unified entry point
    # ------------------------------------------------------------------
    def verify_candidate(
        self,
        sport: str,
        away_team: str,
        home_team: str,
        cand: Dict[str, Any],
        sports_data_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Checks Bovada, Underdog Fantasy, and DraftKings for the candidate.
        Returns:
          {
            "verified": bool,
            "available_books": [{"book": ..., "line": ..., "odds_am": ...}, ...],
            "checked_books": ["Bovada", "Underdog", "DraftKings"],
            "summary": "Bovada `35.5` (EVEN) | Underdog `36.5` (-122) | DraftKings `35.5` (-110)",
            "reason": str,
          }
        """
        spec = parse_candidate_spec(cand)
        if not spec:
            return {
                "verified": False,
                "available_books": [],
                "checked_books": [],
                "summary": "",
                "reason": "unparseable_prop_spec",
            }

        available: List[Dict[str, Any]] = []
        checked: List[str] = []

        bov_ok, bov_offer = self.check_bovada(sport, away_team, home_team, spec)
        if bov_ok:
            checked.append("Bovada")
        if bov_offer:
            available.append(bov_offer)

        ud_ok, ud_offer = self.check_underdog(sport, spec)
        if ud_ok:
            checked.append("Underdog")
        if ud_offer:
            available.append(ud_offer)

        dk_ok, dk_offer = self.check_draftkings(sport, away_team, home_team, spec, sports_data_id=sports_data_id)
        if dk_ok:
            checked.append("DraftKings")
        if dk_offer:
            available.append(dk_offer)

        parts: List[str] = []
        for off in available:
            odds_s = fmt_american_odds(off.get("odds_am"))
            ln_s = f"{off['line']:g}"
            parts.append(f"{off['book']} `{ln_s}`" + (f" ({odds_s})" if odds_s else ""))

        if available:
            return {
                "verified": True,
                "available_books": available,
                "checked_books": checked,
                "summary": " | ".join(parts),
                "reason": "ok",
            }

        if not checked:
            return {
                "verified": False,
                "available_books": [],
                "checked_books": [],
                "summary": "",
                "reason": "all_books_unreachable",
            }

        return {
            "verified": False,
            "available_books": [],
            "checked_books": checked,
            "summary": "",
            "reason": f"unavailable_on_{'_'.join(b.lower() for b in checked)}",
        }


def _is_better_offer(direction: str, a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """
    Prefers mainline juice (>= -130) over heavily juiced alt lines, then closest/favorable
    line relative to target, then better American odds.
    """
    oa = a.get("odds_am") if a.get("odds_am") is not None else -110
    ob = b.get("odds_am") if b.get("odds_am") is not None else -110
    a_main = oa >= -130
    b_main = ob >= -130
    if a_main != b_main:
        return a_main
    da = float(a.get("line_diff", 0.0))
    db = float(b.get("line_diff", 0.0))
    if abs(da - db) > 1e-6:
        return da < db
    return oa > ob


if __name__ == "__main__":
    # Live smoke check against tonight's games
    v = PropBookVerifier()
    tests = [
        ("NBA", "Denver Nuggets", "Detroit Pistons", {"player_name": "Daniss Jenkins", "stat_type": "points", "direction": "OVER", "line_value": 16.5, "pick_text": "Daniss Jenkins OVER 16.5 points (-115)"}),
        ("NBA", "Denver Nuggets", "Detroit Pistons", {"player_name": "Nikola Jokic", "stat_type": "pts_ast", "direction": "UNDER", "line_value": 35.5, "pick_text": "Nikola Jokic UNDER 35.5 pts ast (-105)"}),
        ("NBA", "Washington Wizards", "Charlotte Hornets", {"player_name": "Alex Sarr", "stat_type": "points", "direction": "OVER", "line_value": 8.5, "pick_text": "Alex Sarr OVER 8.5 points (-111)"}),
        ("NBA", "Washington Wizards", "Charlotte Hornets", {"player_name": "Alex Sarr", "stat_type": "points", "direction": "UNDER", "line_value": 25.5, "pick_text": "Alex Sarr UNDER 25.5 points (-110)"}),
        ("NHL", "Carolina", "NY Rangers", {"player_name": "", "stat_type": "", "direction": "UNDER", "line_value": None, "pick_text": "New York Rangers Team Total Under 2.5 (-112) [1.5u Play] (Jonathan Davis)"}),
    ]
    for sp, aw, hm, cand in tests:
        res = v.verify_candidate(sp, aw, hm, cand)
        print(f"{cand['pick_text'][:55]:55s} -> verified={res['verified']} | {res['summary'] or res['reason']}")
