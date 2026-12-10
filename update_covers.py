#!/usr/bin/env python3
"""
update_covers.py
----------------
Primary 7:00 AM game seeder (for NHL, NBA, CBB, NFL, CFB, MLB, WNBA) and
15-minute / live monitor for Covers.com:

1. Main Matchup List Pages (`https://www.covers.com/sports/<league>/matchups`):
   - Seeds new games into `sports.data` with canonical board team names and
     confirmed match start times (`start_time_confirmed = TRUE`), `covers_id`,
     and `covers_matchup_url`.
   - Resolves unconfirmed `00:00:00` placeholder start times on existing rows.
   - Once a game starts (`LIVE` in green / `article.ingamebox`), records:
     * `live_clock` (period/quarter & game clock, e.g. `'4th • 08:21'`, `'2nd • 04:56'`, `'Halftime'`)
     * `trending_total` (numeric live total pace projection, e.g. `265.0`)
     * `trending_to` (formatted live total projection with Over/Under line, e.g. `'Trending to 265 (o236)'`)
     * `covers_cover_by` (live spread cover margin, e.g. `'Cover By +17.5 (MIA -12.5)'`)
     * Live `away_score`, `home_score`, and `status = 'inprogress'` / `'halftime'`.

2. Consensus & Top 10% Consensus Pages (`https://contests.covers.com/consensus`):
   - Records Normal (`overall`) and Top 10% (`top10pct`) consensus percentages
     and raw number of picks for Sides (Spread), Totals (Over/Under), and Moneyline:
     * `tickets_covers`, `tickets_covers_t`, `tickets_covers_ml`
     * `top10_covers`, `top10_covers_t`, `top10_covers_ml`
     * `picks_covers`, `picks_covers_t`, `picks_covers_ml`
     * `top10_picks_covers`, `top10_picks_covers_t`, `top10_picks_covers_ml`
   - Appends snapshots to `data_lake/covers/covers_snapshots_<YYYY-MM-DD>.jsonl`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

import psycopg2
import requests
from bs4 import BeautifulSoup

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from dk_splits_db import (
    ensure_covers_columns,
    normalize_mlb_team,
    normalize_nhl_team,
    parse_line,
)
from kickoff_cutoff import is_kicked_off_py
from update_dk_circa_browser import TEAM_NAME_MAPPING, translate_team_name

DB_DSN = os.environ.get(
    "SPORTS_DB_DSN",
    "dbname='sports' user='postgres' host='localhost' port='5432'",
)
NY_TZ = ZoneInfo("America/New_York")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# Map Covers league slug -> Betsy canonical sport code
COVERS_LEAGUE_TO_SPORT: Dict[str, str] = {
    "nhl": "NHL",
    "nba": "NBA",
    "ncaab": "CBB",
    "nfl": "NFL",
    "ncaaf": "CFB",
    "mlb": "MLB",
    "wnba": "WNBA",
}

SPORT_TO_COVERS_LEAGUE: Dict[str, str] = {v: k for k, v in COVERS_LEAGUE_TO_SPORT.items()}

# NCAA Division I Basketball conferences on Covers (used to exclude unlined D2/D3/NAIA exhibitions)
NCAAB_D1_CONFERENCES: Set[str] = {
    "acc", "aac", "ae", "america-east", "atlantic-10", "a-10", "atlantic-sun", "asun",
    "big-12", "big-east", "big-sky", "big-south", "big-ten", "big-west", "caa",
    "conference-usa", "c-usa", "horizon", "ivy", "ivy-league", "maac", "mac", "meac",
    "missouri-valley", "mvc", "mountain-west", "mwc", "northeast", "nec", "ohio-valley",
    "ovc", "pac-12", "patriot", "patriot-league", "sec", "southern", "socon", "southland",
    "summit", "summit-league", "sun-belt", "swac", "wac", "wcc", "west-coast", "independent",
}

# Explicit Covers school display name -> canonical Betsy board team name overrides
COVERS_CBB_OVERRIDES: Dict[str, str] = {
    "DETROIT MERCY": "Detroit",
    "EASTERN MICHIGAN": "E Michigan",
    "WESTERN MICHIGAN": "W Michigan",
    "CENTRAL MICHIGAN": "C Michigan",
    "NORTHERN ILLINOIS": "N Illinois",
    "NIU": "N Illinois",
    "MOREHEAD ST.": "Morehead ST",
    "MOREHEAD STATE": "Morehead ST",
    "COPPIN ST.": "Coppin ST",
    "COPPIN STATE": "Coppin ST",
    "YOUNGSTOWN ST.": "Youngstown ST",
    "YOUNGSTOWN STATE": "Youngstown ST",
    "WICHITA ST.": "Wichita ST",
    "WICHITA STATE": "Wichita ST",
    "SAN JOSE ST.": "San Jose ST",
    "SAN JOSE STATE": "San Jose ST",
    "SAN DIEGO ST.": "San Diego ST",
    "SAN DIEGO STATE": "San Diego ST",
    "ALCORN ST.": "Alcorn ST",
    "ALCORN STATE": "Alcorn ST",
    "CHICAGO ST.": "Chicago ST",
    "CHICAGO STATE": "Chicago ST",
    "JACKSON STATE": "Jackson ST",
    "JACKSON ST.": "Jackson ST",
    "NORTH DAKOTA ST.": "N Dakota ST",
    "NORTH DAKOTA STATE": "N Dakota ST",
    "SOUTH DAKOTA ST.": "S Dakota ST",
    "SOUTH DAKOTA STATE": "S Dakota ST",
    "SOUTH DAKOTA": "S Dakota",
    "NORTH DAKOTA": "N Dakota",
    "NORTHERN CO": "N Colorado",
    "NORTHERN COLORADO": "N Colorado",
    "UL MONROE": "LA Monroe",
    "UL LAFAYETTE": "LA Lafayette",
    "FDU": "Fairleigh Dickinson",
    "AR-PINE BLUFF": "Ark-Pine Bluff",
    "ARKANSAS-PINE BLUFF": "Ark-Pine Bluff",
    "UC RIVERSIDE": "UC-Riverside",
    "UC IRVINE": "UC-Irvine",
    "UC DAVIS": "UC-Davis",
    "UC SAN DIEGO": "UC-San Diego",
    "UC SANTA BARBARA": "UC-Santa Barbara",
    "USC UPSTATE": "SC-Upstate",
    "FLORIDA ATLANTIC": "FL Atlantic",
    "FAU": "FL Atlantic",
    "FGCU": "FL Gulf Coast",
    "FLORIDA GULF COAST": "FL Gulf Coast",
    "NC A&T": "N Carolina A&T",
    "NORTH CAROLINA A&T": "N Carolina A&T",
    "UNC WILMINGTON": "UNC-Wilmington",
    "UNC GREENSBORO": "UNC-Greensboro",
    "UNC ASHEVILLE": "UNC-Asheville",
    "LIU": "Long Island",
    "LONG ISLAND UNIVERSITY": "Long Island",
    "ELON UNIVERSITY": "Elon",
    "ST. JOHN'S": "ST Johns",
    "SAINT JOHN'S": "ST Johns",
    "UTSA": "Texas-San Antonio",
    "CAL STATE FULLERTON": "CSU-Fullerton",
    "CSU FULLERTON": "CSU-Fullerton",
    "FORT WAYNE": "IPFW",
    "PURDUE FORT WAYNE": "IPFW",
    "IU INDIANAPOLIS": "IUPUI",
    "UCONN": "Connecticut",
    "OLE MISS": "Mississippi",
    "MIAMI (OH)": "Miami OH",
    "MIAMI (FL)": "Miami FL",
}

COVERS_CFB_OVERRIDES: Dict[str, str] = {
    "CENTRAL MICHIGAN": "C Michigan Chippewas",
    "EASTERN MICHIGAN": "E Michigan Eagles",
    "WESTERN MICHIGAN": "W Michigan Broncos",
    "NORTHERN ILLINOIS": "N Illinois Huskies",
    "UMASS": "Massachusetts Minutemen",
    "MASSACHUSETTS": "Massachusetts Minutemen",
    "MIAMI (OH)": "Miami OH RedHawks",
    "BALL ST.": "Ball ST Cardinals",
    "BALL STATE": "Ball ST Cardinals",
    "KENT ST.": "Kent ST Golden Flashes",
    "KENT STATE": "Kent ST Golden Flashes",
    "IOWA STATE": "Iowa ST Cyclones",
    "IOWA ST.": "Iowa ST Cyclones",
    "OHIO STATE": "Ohio ST Buckeyes",
    "OHIO ST.": "Ohio ST Buckeyes",
    "PENN STATE": "Penn ST Nittany Lions",
    "PENN ST.": "Penn ST Nittany Lions",
    "FLORIDA STATE": "Florida ST Seminoles",
    "FLORIDA ST.": "Florida ST Seminoles",
    "KANSAS STATE": "Kansas ST Wildcats",
    "KANSAS ST.": "Kansas ST Wildcats",
    "OKLAHOMA STATE": "Oklahoma ST Cowboys",
    "OKLAHOMA ST.": "Oklahoma ST Cowboys",
    "MISSISSIPPI STATE": "Mississippi ST Bulldogs",
    "MISSISSIPPI ST.": "Mississippi ST Bulldogs",
    "MICHIGAN STATE": "Michigan ST Spartans",
    "MICHIGAN ST.": "Michigan ST Spartans",
    "ARIZONA STATE": "Arizona ST Sun Devils",
    "ARIZONA ST.": "Arizona ST Sun Devils",
    "OREGON STATE": "Oregon ST Beavers",
    "OREGON ST.": "Oregon ST Beavers",
    "WASHINGTON STATE": "Washington ST Cougars",
    "WASHINGTON ST.": "Washington ST Cougars",
    "COLORADO STATE": "Colorado ST Rams",
    "COLORADO ST.": "Colorado ST Rams",
    "FRESNO STATE": "Fresno ST Bulldogs",
    "FRESNO ST.": "Fresno ST Bulldogs",
    "BOISE STATE": "Boise ST Broncos",
    "BOISE ST.": "Boise ST Broncos",
    "SAN DIEGO STATE": "San Diego ST Aztecs",
    "SAN DIEGO ST.": "San Diego ST Aztecs",
    "SAN JOSE STATE": "San Jose ST Spartans",
    "SAN JOSE ST.": "San Jose ST Spartans",
    "UTAH STATE": "Utah ST Aggies",
    "UTAH ST.": "Utah ST Aggies",
    "NEW MEXICO STATE": "New Mexico ST Aggies",
    "NEW MEXICO ST.": "New Mexico ST Aggies",
    "TEXAS STATE": "Texas ST Bobcats",
    "TEXAS ST.": "Texas ST Bobcats",
    "GEORGIA STATE": "Georgia ST Panthers",
    "GEORGIA ST.": "Georgia ST Panthers",
    "ARKANSAS STATE": "Arkansas ST Red Wolves",
    "ARKANSAS ST.": "Arkansas ST Red Wolves",
    "APPALACHIAN STATE": "Appalachian ST Mountaineers",
    "APPALACHIAN ST.": "Appalachian ST Mountaineers",
    "JACKSONVILLE STATE": "Jacksonville ST Gamecocks",
    "JACKSONVILLE ST.": "Jacksonville ST Gamecocks",
    "SAM HOUSTON": "Sam Houston ST Bearkats",
    "SAM HOUSTON ST.": "Sam Houston ST Bearkats",
    "KENNESAW STATE": "Kennesaw ST Owls",
    "KENNESAW ST.": "Kennesaw ST Owls",
}


def norm_alnum_team(s: str) -> str:
    if not s:
        return ""
    cleaned = re.sub(r"\s*\(N\)\s*$", "", str(s), flags=re.IGNORECASE).upper().strip()
    cleaned = re.sub(r"\bST\.?(?=\s|$)", "STATE", cleaned)
    cleaned = re.sub(r"^E\b", "EASTERN", cleaned)
    cleaned = re.sub(r"^W\b", "WESTERN", cleaned)
    cleaned = re.sub(r"^N\b", "NORTHERN", cleaned)
    cleaned = re.sub(r"^S\b", "SOUTHERN", cleaned)
    cleaned = re.sub(r"^C\b", "CENTRAL", cleaned)
    return re.sub(r"[^A-Z0-9]", "", cleaned)


class CoversTeamResolver:
    """
    Resolves Covers.com team names/nicknames/shortnames/slugs to canonical Betsy
    `sports.data` team names and records new mappings in `sports.team_translations`.
    """

    def __init__(self, cur):
        self.cur = cur
        self.recent_board_teams: Dict[str, Dict[str, str]] = {}
        self.norm_board_teams: Dict[str, Dict[str, str]] = {}
        self.equiv_graph: Dict[str, Dict[str, Set[str]]] = {}
        self._load_state()

    def _load_state(self):
        # 1. Load board team names from recent sports.data rows (prioritizing recent rows)
        self.cur.execute(
            """
            SELECT UPPER(sport) AS sp, team, MAX(date) AS last_dt, COUNT(*) AS cnt
            FROM (
                SELECT sport, away_team AS team, date FROM sports.data WHERE date >= CURRENT_DATE - INTERVAL '60 days'
                UNION ALL
                SELECT sport, home_team AS team, date FROM sports.data WHERE date >= CURRENT_DATE - INTERVAL '60 days'
            ) t
            WHERE sport IS NOT NULL AND team IS NOT NULL AND team <> ''
            GROUP BY UPPER(sport), team
            ORDER BY last_dt DESC, cnt DESC
            """
        )
        for sp, tm, _last_dt, _cnt in self.cur.fetchall():
            sp_key = "CFB" if sp in ("CFB", "NCAAF") else ("CBB" if sp in ("CBB", "NCAAB") else sp)
            u_map = self.recent_board_teams.setdefault(sp_key, {})
            n_map = self.norm_board_teams.setdefault(sp_key, {})
            if tm.upper() not in u_map:
                u_map[tm.upper()] = tm
            nk = norm_alnum_team(tm)
            if nk and nk not in n_map:
                n_map[nk] = tm

        # 2. Load bidirectional equivalence graph from sports.team_translations
        self.cur.execute(
            """
            SELECT UPPER(sport), raw_name, translated_name
            FROM sports.team_translations
            WHERE raw_name IS NOT NULL AND translated_name IS NOT NULL
            """
        )
        for sp, r_name, t_name in self.cur.fetchall():
            sp_key = "CFB" if sp.startswith("CFB") else ("CBB" if sp in ("CBB", "NCAAB") else sp)
            g = self.equiv_graph.setdefault(sp_key, {})
            r_clean, t_clean = r_name.strip(), t_name.strip()
            ru, tu = r_clean.upper(), t_clean.upper()
            g.setdefault(ru, set()).update([r_clean, t_clean])
            g.setdefault(tu, set()).update([r_clean, t_clean])

    def expand_aliases(self, sport: str, *names: Optional[str]) -> Set[str]:
        sp = sport.upper()
        seeds: Set[str] = set()
        for nm in names:
            if not nm:
                continue
            c = re.sub(r"\s*\(N\)\s*$", "", str(nm).strip(), flags=re.IGNORECASE).strip()
            if not c:
                continue
            seeds.add(c)
            seeds.add(re.sub(r"\bSt\.?(?=\s|$)", "ST", c))
            seeds.add(re.sub(r"\bSt\.?(?=\s|$)", "State", c))
            seeds.add(translate_team_name(re.sub(r"\bSt\.?(?=\s|$)", "ST", c), TEAM_NAME_MAPPING))
            if sp == "CBB" and c.upper() in COVERS_CBB_OVERRIDES:
                seeds.add(COVERS_CBB_OVERRIDES[c.upper()])
            elif sp == "CFB" and c.upper() in COVERS_CFB_OVERRIDES:
                seeds.add(COVERS_CFB_OVERRIDES[c.upper()])

        g = self.equiv_graph.get(sp, {})
        expanded = set(seeds)
        for s in list(seeds):
            su = s.upper()
            if su in g:
                expanded.update(g[su])
                for eq in list(g[su]):
                    if eq.upper() in g:
                        expanded.update(g[eq.upper()])
        return {x for x in expanded if x}

    def resolve(
        self,
        sport: str,
        header_name: str,
        nickname: str = "",
        shortname: str = "",
        slug: str = "",
    ) -> str:
        sp = sport.upper()
        h_clean = re.sub(r"\s*\(N\)\s*$", "", (header_name or "").strip(), flags=re.IGNORECASE).strip()
        nick_clean = (nickname or "").strip()
        slug_lower = (slug or "").lower()

        if sp in ("NFL", "NBA", "WNBA"):
            # Build clean full team name from Covers top bar + slug/nickname (e.g. "Indianapolis Colts", "Portland Trail Blazers")
            slug_words = [w for w in (slug or "").replace("-", " ").split() if w]
            full_from_slug = " ".join(w.upper() if w.lower() in ("la", "ny") else w.title() for w in slug_words).strip()
            full_from_slug = re.sub(r"\b76Ers\b", "76ers", re.sub(r"\b49Ers\b", "49ers", full_from_slug))
            h_expanded = re.sub(r"\bL\.?A\.?\b", "Los Angeles", re.sub(r"\bN\.?Y\.?\b", "New York", h_clean))
            full_from_hdr = f"{h_expanded} {nick_clean.title()}".strip() if (nick_clean and nick_clean.lower() not in h_expanded.lower()) else h_expanded
            full_pro = full_from_slug if len(slug_words) >= 2 else full_from_hdr

            nick_only = nick_clean.title() if (nick_clean and not nick_clean[0].isdigit()) else nick_clean
            if "trail" in slug_lower or "blazers" in nick_clean.lower():
                nick_only = "Trailblazers"
            elif "76ers" in slug_lower:
                nick_only = "76ers"
            elif "49ers" in slug_lower:
                nick_only = "49ers"

            # Prefer existing board team name if already present so we never break historical joins;
            # for brand-new teams/seasons or full-name imports, return full_pro and register all aliases!
            u_map = self.recent_board_teams.get(sp, {})
            if full_pro and full_pro.upper() in u_map:
                return u_map[full_pro.upper()]
            return full_pro or nick_only or h_clean

        if sp == "MLB":
            return (
                (normalize_mlb_team(h_clean) if normalize_mlb_team else None)
                or (normalize_mlb_team(shortname) if normalize_mlb_team else None)
                or h_clean
            )

        if sp == "NHL":
            slug_words = [w for w in (slug or "").replace("-", " ").split() if w]
            full_slug_nhl = " ".join(w.title() for w in slug_words).strip()
            full_nhl = full_slug_nhl if len(slug_words) >= 2 else (f"{h_clean} {nick_clean}".strip() if nick_clean else h_clean)
            return (
                (normalize_nhl_team(full_nhl) if normalize_nhl_team else None)
                or (normalize_nhl_team(h_clean) if normalize_nhl_team else None)
                or full_nhl
                or h_clean
            )

        if sp == "CBB" and h_clean.upper() in COVERS_CBB_OVERRIDES:
            return COVERS_CBB_OVERRIDES[h_clean.upper()]
        if sp == "CFB" and h_clean.upper() in COVERS_CFB_OVERRIDES:
            return COVERS_CFB_OVERRIDES[h_clean.upper()]

        h_st = re.sub(r"\bSt\.?(?=\s|$)", "ST", h_clean)
        h_state = re.sub(r"\bSt\.?(?=\s|$)", "State", h_clean)
        full_st_nick = f"{h_st} {nick_clean.title()}".strip() if nick_clean else h_st
        full_state_nick = f"{h_state} {nick_clean.title()}".strip() if nick_clean else h_state
        slug_title = (slug or "").replace("-", " ").strip().title()
        vsin_std = translate_team_name(h_st, TEAM_NAME_MAPPING)

        candidates = self.expand_aliases(
            sp,
            h_clean,
            h_st,
            h_state,
            vsin_std,
            full_st_nick,
            full_state_nick,
            slug_title,
        )

        u_map = self.recent_board_teams.get(sp, {})
        n_map = self.norm_board_teams.get(sp, {})

        # 1. Exact case-insensitive match in recent sports.data board teams
        for cand in (h_st, vsin_std, full_st_nick, full_state_nick, h_clean, h_state, slug_title):
            if cand and cand.upper() in u_map:
                return u_map[cand.upper()]
        for cand in candidates:
            if cand.upper() in u_map:
                return u_map[cand.upper()]

        # 2. Alphanumeric normalized match in recent sports.data board teams
        for cand in (h_st, vsin_std, full_st_nick, full_state_nick, h_clean, h_state):
            nk = norm_alnum_team(cand)
            if nk and nk in n_map:
                return n_map[nk]
        for cand in candidates:
            nk = norm_alnum_team(cand)
            if nk and nk in n_map:
                return n_map[nk]

        # 3. Default canonical convention for new teams
        if sp == "CFB" and nick_clean:
            return full_st_nick
        return h_st if " ST" in h_st else vsin_std


def parse_covers_pregame_datetime(
    card: BeautifulSoup,
    fallback_date: dt.date,
) -> Tuple[dt.datetime, bool]:
    """
    Parses the pre-game date and time from a Covers `<article class="gamebox">` card.
    Returns `(naive_eastern_datetime, start_time_confirmed)`.
    """
    pre_status = card.select_one(".preGame-status")
    pre_time = card.select_one(".preGame-time")

    game_date = fallback_date
    if pre_status:
        raw_date_txt = pre_status.get_text(" ", strip=True)
        # Look for e.g. "Nov 18" or "November 18"
        m_dt = re.search(
            r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})\b",
            raw_date_txt,
            re.IGNORECASE,
        )
        if m_dt:
            mon_str = m_dt.group(1)[:3].title()
            day_int = int(m_dt.group(2))
            try:
                cand_dt = dt.datetime.strptime(
                    f"{fallback_date.year} {mon_str} {day_int:02d}", "%Y %b %d"
                ).date()
                if cand_dt < fallback_date - dt.timedelta(days=180):
                    cand_dt = cand_dt.replace(year=fallback_date.year + 1)
                elif cand_dt > fallback_date + dt.timedelta(days=180):
                    cand_dt = cand_dt.replace(year=fallback_date.year - 1)
                game_date = cand_dt
            except ValueError:
                pass

    if pre_time:
        raw_time_txt = pre_time.get_text(" ", strip=True)
        m_tm = re.search(r"(\d{1,2}):(\d{2})\s*(AM|PM)", raw_time_txt, re.IGNORECASE)
        if m_tm:
            hr = int(m_tm.group(1))
            mn = int(m_tm.group(2))
            ampm = m_tm.group(3).upper()
            if ampm == "PM" and hr != 12:
                hr += 12
            elif ampm == "AM" and hr == 12:
                hr = 0
            return dt.datetime.combine(game_date, dt.time(hr, mn)), True

    return dt.datetime.combine(game_date, dt.time(0, 0)), False


def parse_covers_live_telemetry(card: BeautifulSoup) -> Dict[str, Any]:
    """
    Extracts live game clock/period, scores, regulation scores, overtime flag,
    "Trending to" total projection, and "Cover By" margin from a live or final
    Covers `<article class="gamebox">`.
    """
    classes = {c.lower() for c in (card.get("class") or [])}
    is_ingame = "ingamebox" in classes
    is_postgame = "postgamebox" in classes
    is_nhl = "nhl" in classes
    is_ncaab = "ncaab" in classes
    is_mlb = "mlb" in classes
    reg_periods = 3 if is_nhl else (2 if is_ncaab else (9 if is_mlb else 4))

    away_score: Optional[float] = None
    home_score: Optional[float] = None
    away_sc_el = card.select_one("strong.team-score.away")
    home_sc_el = card.select_one("strong.team-score.home")
    if away_sc_el and home_sc_el:
        try:
            away_score = float(away_sc_el.get_text(strip=True))
            home_score = float(home_sc_el.get_text(strip=True))
        except (ValueError, TypeError):
            pass

    # Parse period-by-period boxscore table when present on the card
    completed_reg_periods = 0
    has_period_table = False
    has_ot_period = False
    away_reg_sum = 0
    home_reg_sum = 0
    away_reg_score: Optional[int] = None
    home_reg_score: Optional[int] = None

    score_table = card.select_one(".scoring-and-betgraph-btn-container table") or card.find("table")
    if score_table:
        ths = [th.get_text(" ", strip=True).upper() for th in score_table.select("thead th")]
        trs = score_table.select("tbody tr")
        if ths and len(trs) >= 2:
            away_cells = [td.get_text(" ", strip=True) for td in trs[0].find_all(["th", "td"])]
            home_cells = [td.get_text(" ", strip=True) for td in trs[1].find_all(["th", "td"])]
            for col_idx in range(1, min(len(ths), len(away_cells), len(home_cells))):
                hdr = ths[col_idx].strip()
                if hdr in ("", "TEAM", "SCORE", "T", "TOT", "TOTAL", "R", "H", "E"):
                    continue
                has_period_table = True
                a_txt = away_cells[col_idx].strip()
                h_txt = home_cells[col_idx].strip()
                a_val: Optional[int] = None
                h_val: Optional[int] = None
                if re.match(r"^\d+$", a_txt) and re.match(r"^\d+$", h_txt):
                    a_val = int(a_txt)
                    h_val = int(h_txt)
                if hdr.isdigit():
                    p_num = int(hdr)
                    if p_num <= reg_periods:
                        if a_val is not None and h_val is not None:
                            completed_reg_periods += 1
                            away_reg_sum += a_val
                            home_reg_sum += h_val
                    else:
                        if a_val is not None or h_val is not None:
                            has_ot_period = True
                elif re.search(r"\b(?:\d*\s*OT|OVERTIME|SO|SHOOTOUT)\b", hdr, re.IGNORECASE):
                    if a_val is not None or h_val is not None or (a_txt not in ("", "-") or h_txt not in ("", "-")):
                        has_ot_period = True

    live_clock: Optional[str] = None
    status_str: Optional[str] = None
    is_overtime: Optional[bool] = None

    if is_postgame:
        pg_el = card.select_one(".post-game-status, .postgame-status, .gamebox-status")
        pg_txt = pg_el.get_text(" ", strip=True) if pg_el else ""
        has_final_badge = bool(re.search(r"\bfinal\b", pg_txt, re.IGNORECASE))
        is_tied_non_draw_sport = (
            away_score is not None
            and home_score is not None
            and away_score == home_score
            and ("nhl" in classes or "nba" in classes or "ncaab" in classes or "mlb" in classes or "wnba" in classes)
        )
        incomplete_nhl_reg = (
            is_nhl
            and has_period_table
            and completed_reg_periods < 3
        )
        if not has_final_badge or away_score is None or home_score is None or is_tied_non_draw_sport or incomplete_nhl_reg:
            # Guard against premature/false postgame finalization (e.g. NHL intermission or tied end of regulation)
            is_postgame = False
            if away_score is not None and home_score is not None:
                is_ingame = True
        else:
            status_str = "finished"
            if (
                re.search(r"\bfinal\s*(?:[/\-•(\s]+)?\s*(?:\d*\s*ot|overtime|so|shootout)\b", pg_txt, re.IGNORECASE)
                or has_ot_period
            ):
                is_overtime = True
            else:
                is_overtime = False

            if is_overtime is False:
                away_reg_score = int(round(away_score))
                home_reg_score = int(round(home_score))
            elif completed_reg_periods >= reg_periods:
                away_reg_score = away_reg_sum
                home_reg_score = home_reg_sum

    if is_ingame:
        st_el = card.select_one(".ingame-status")
        tm_el = card.select_one(".ingame-time")
        st_txt = st_el.get_text(" ", strip=True) if st_el else ""
        tm_txt = tm_el.get_text(" ", strip=True) if tm_el else ""
        # Strip leading "Live •" or "LIVE" prefix from period label
        period_clean = re.sub(r"^live\s*[•·\-]?\s*", "", st_txt, flags=re.IGNORECASE).strip()
        is_end_token = tm_txt.lower() in ("end", "end of period", "int", "intermission")

        if period_clean and tm_txt:
            if tm_txt.lower() in ("half", "halftime"):
                live_clock = "Halftime"
            elif is_end_token:
                if is_nhl and period_clean.lower() in ("1st", "2nd"):
                    live_clock = f"{period_clean} INT"
                else:
                    live_clock = f"End {period_clean}"
            else:
                live_clock = f"{period_clean} • {tm_txt}"
        elif period_clean:
            live_clock = period_clean
        elif tm_txt:
            if tm_txt.lower() in ("half", "halftime"):
                live_clock = "Halftime"
            elif is_end_token:
                # Covers drops the period from .ingame-status during NHL intermissions (.ingame-status="Live", .ingame-time="End")
                if completed_reg_periods == 1:
                    live_clock = "1st INT" if is_nhl else "End 1st"
                elif completed_reg_periods == 2:
                    live_clock = "2nd INT" if is_nhl else ("Halftime" if is_ncaab else "End 2nd")
                elif completed_reg_periods == 3:
                    live_clock = "End 3rd"
                elif completed_reg_periods >= 4:
                    live_clock = "End OT" if is_nhl else f"End {completed_reg_periods}th"
                else:
                    live_clock = "INT" if is_nhl else "End of Period"
            else:
                live_clock = tm_txt
        else:
            if completed_reg_periods == 1 and is_nhl:
                live_clock = "1st INT"
            elif completed_reg_periods == 2 and is_nhl:
                live_clock = "2nd INT"
            elif completed_reg_periods >= 3 and is_nhl and away_score == home_score:
                live_clock = "OT"
            else:
                live_clock = "LIVE"

        if (period_clean and re.search(r"\b(?:\d*\s*ot|overtime|so|shootout)\b", period_clean, re.IGNORECASE)) or has_ot_period:
            is_overtime = True

        if completed_reg_periods >= reg_periods:
            away_reg_score = away_reg_sum
            home_reg_score = home_reg_sum

        if live_clock and "half" in live_clock.lower():
            status_str = "halftime"
        else:
            status_str = "inprogress"

    trending_total: Optional[float] = None
    trending_to: Optional[str] = None
    covers_cover_by: Optional[str] = None

    trend_container = card.select_one(".trending-and-cover-by-container")
    if trend_container:
        for p_el in trend_container.find_all("p"):
            p_text = p_el.get_text(" ", strip=True)
            if "trending" in p_text.lower():
                m_tr = re.search(r"Trending\s+(?:to\s+)?(\d+(?:\.\d+)?)", p_text, re.IGNORECASE)
                if m_tr:
                    try:
                        trending_total = float(m_tr.group(1))
                    except ValueError:
                        trending_total = None
                    span_el = p_el.find("span")
                    ou_tag = span_el.get_text(" ", strip=True) if span_el else ""
                    num_lbl = m_tr.group(1)
                    if ou_tag and ou_tag != "-":
                        trending_to = f"Trending to {num_lbl} ({ou_tag})"
                    else:
                        trending_to = f"Trending to {num_lbl}"
            elif "cover by" in p_text.lower():
                span_el = p_el.find("span")
                team_line = span_el.get_text(" ", strip=True) if span_el else ""
                m_cb = re.search(r"(Cover\s+By\s+[+-]?\d+(?:\.\d+)?)", p_text, re.IGNORECASE)
                if m_cb:
                    cb_head = m_cb.group(1)
                    covers_cover_by = f"{cb_head} ({team_line})" if team_line else cb_head

    return {
        "is_ingame": is_ingame,
        "is_postgame": is_postgame,
        "status": status_str,
        "is_overtime": is_overtime,
        "away_score": away_score,
        "home_score": home_score,
        "away_reg_score": away_reg_score,
        "home_reg_score": home_reg_score,
        "live_clock": live_clock,
        "trending_total": trending_total,
        "trending_to": trending_to,
        "covers_cover_by": covers_cover_by,
    }


def parse_covers_pregame_card_odds(card: BeautifulSoup, sport: str) -> Dict[str, Any]:
    """
    Parses the pre-game consensus % and spread/total/moneyline from `.team_odds_and_consensus`
    on a Covers `<article class="gamebox pregamebox">` card.
    """
    res: Dict[str, Any] = {
        "has_odds": False,
        "away_consensus_pct": None,
        "home_spread_line": None,
        "home_ml_line": None,
        "total_line": None,
    }
    box = card.select_one(".team_odds_and_consensus")
    if not box:
        return res

    raw_txt = box.get_text(" ", strip=True)
    if not raw_txt or raw_txt == "- -":
        return res

    cons_spans = box.select(".team-consensus")
    ou_span = box.select_one(".team-overunder")

    if ou_span:
        ou_txt = ou_span.get_text(" ", strip=True)
        m_ou = re.search(r"(\d+(?:\.\d+)?)", ou_txt)
        if m_ou:
            res["total_line"] = float(m_ou.group(1))
            res["has_odds"] = True

    if len(cons_spans) >= 2:
        away_span_txt = cons_spans[0].get_text(" ", strip=True)
        home_span_txt = cons_spans[1].get_text(" ", strip=True)

        m_apct = re.search(r"(\d+)\s*%", away_span_txt)
        if m_apct:
            res["away_consensus_pct"] = int(m_apct.group(1))
            res["has_odds"] = True

        # Remove percentage token to parse line
        home_line_part = re.sub(r"\d+\s*%", "", home_span_txt).strip()
        away_line_part = re.sub(r"\d+\s*%", "", away_span_txt).strip()
        h_line = parse_line(home_line_part)
        a_line = parse_line(away_line_part)
        if h_line is None and a_line is not None and abs(a_line) < 100:
            h_line = -a_line

        if h_line is not None:
            res["has_odds"] = True
            if sport.upper() in ("NHL", "MLB") or abs(h_line) >= 100:
                res["home_ml_line"] = h_line
            else:
                res["home_spread_line"] = h_line

    return res


_COVERS_AGY_ATTEMPT_FILE = "/tmp/betsy_covers_agy_attempted.json"
_COVERS_AGY_CALLS_THIS_RUN = 0
_COVERS_AGY_MAX_PER_RUN = int(os.environ.get("COVERS_AGY_MAX_PER_RUN", "5"))


def _disambiguate_covers_matchup_with_agy(
    cur,
    resolver: CoversTeamResolver,
    sport: str,
    game_date: dt.date,
    raw_away: str,
    raw_home: str,
    candidates: List[Any],
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """
    Uses `agy --model gemini-4-hydrogen-low` once per unique unmatched
    Covers matchup to resolve confusing team/school names against unlinked `sports.data` rows,
    persisting learned aliases into `sports.team_translations` (`source='agy'`).
    """
    global _COVERS_AGY_CALLS_THIS_RUN
    if _COVERS_AGY_CALLS_THIS_RUN >= _COVERS_AGY_MAX_PER_RUN:
        return None, False

    unlinked = [
        r for r in candidates
        if not r[8] and r[2] is not None and getattr(r[2], "date", lambda: game_date)() == game_date
    ]
    if not unlinked:
        return None, False

    key = f"{sport.upper()}|{game_date.isoformat()}|{raw_away.strip().upper()}|{raw_home.strip().upper()}"
    attempted: Dict[str, Any] = {}
    try:
        if os.path.isfile(_COVERS_AGY_ATTEMPT_FILE):
            attempted = json.loads(Path(_COVERS_AGY_ATTEMPT_FILE).read_text(encoding="utf-8") or "{}")
    except Exception:
        attempted = {}

    if key in attempted:
        return None, False

    agy_bin = shutil.which("agy") or "/usr/local/bin/agy"
    if not os.path.exists(agy_bin):
        return None, False

    attempted[key] = dt.datetime.now(NY_TZ).isoformat()
    try:
        # Prune old keys if cache grows > 600 entries
        if len(attempted) > 600:
            attempted = dict(list(attempted.items())[-400:])
        Path(_COVERS_AGY_ATTEMPT_FILE).write_text(json.dumps(attempted), encoding="utf-8")
    except Exception:
        pass

    cand_lines = [
        f"- id={r[0]}: away='{r[3]}' @ home='{r[4]}' (date={r[2]})"
        for r in unlinked[:35]
    ]
    prompt = (
        f"Match this Covers.com {sport.upper()} game on {game_date.isoformat()} to the exact same game in our sports.data table (if present).\n"
        f"Covers Matchup: away='{raw_away}' @ home='{raw_home}'\n\n"
        f"Unlinked sports.data candidates on {game_date.isoformat()}:\n"
        + "\n".join(cand_lines)
        + "\n\nRespond ONLY with raw JSON: {\"matched_id\": <integer id or null>, \"inverted\": <true if away/home are swapped, else false>}."
    )

    _COVERS_AGY_CALLS_THIS_RUN += 1
    try:
        res = subprocess.run(
            [
                agy_bin,
                "--print",
                prompt,
                "--model",
                "gemini-4-hydrogen-low",
                "--dangerously-skip-permissions",
            ],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        txt = (res.stdout or "").strip()
        m_json = re.search(r"\{.*\}", txt, re.DOTALL)
        if not m_json:
            return None, False
        parsed = json.loads(m_json.group(0))
        matched_id = parsed.get("matched_id")
        if matched_id is None:
            return None, False
        matched_id = int(matched_id)
        is_inv = bool(parsed.get("inverted", False))
        for r in unlinked:
            if int(r[0]) == matched_id:
                db_away = (r[3] or "").strip()
                db_home = (r[4] or "").strip()
                target_away = db_home if is_inv else db_away
                target_home = db_away if is_inv else db_home
                for raw_nm, canon_nm in ((raw_away, target_away), (raw_home, target_home)):
                    rc = re.sub(r"\s*\(N\)\s*$", "", (raw_nm or "").strip(), flags=re.IGNORECASE).strip()
                    if rc and canon_nm and rc.upper() != canon_nm.upper():
                        try:
                            cur.execute(
                                """
                                INSERT INTO sports.team_translations (sport, raw_name, translated_name, source)
                                VALUES (%s, %s, %s, 'agy')
                                ON CONFLICT (sport, raw_name) DO NOTHING
                                """,
                                (sport.upper(), rc, canon_nm),
                            )
                        except Exception:
                            pass
                resolver._load_state()
                print(
                    f"  🤖 [Covers agy hydrogen-low] Linked '{raw_away} @ {raw_home}' -> "
                    f"#{r[0]} '{db_away} @ {db_home}' (inverted={is_inv})"
                )
                return {
                    "id": r[0], "sport": r[1], "date": r[2], "away_team": r[3], "home_team": r[4],
                    "status": r[5], "is_final": r[6], "start_time_confirmed": r[7],
                    "covers_id": r[8], "covers_matchup_url": r[9],
                }, is_inv
    except Exception as exc:
        print(f"  [Covers agy warning] {exc}")

    return None, False


def find_existing_game_in_db(
    cur,
    resolver: CoversTeamResolver,
    sport: str,
    game_date: dt.date,
    away_team: str,
    home_team: str,
    covers_id: Optional[str] = None,
    raw_away: str = "",
    raw_home: str = "",
    allow_agy_name_match: bool = False,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """
    Finds an existing row in `sports.data` matching `covers_id` or `(sport, date, away_team, home_team)`.
    Returns `(row_dict, is_inverted)`.
    """
    sp = sport.upper()
    away_aliases = resolver.expand_aliases(sp, away_team, raw_away)
    home_aliases = resolver.expand_aliases(sp, home_team, raw_home)
    away_norms = {norm_alnum_team(a) for a in away_aliases if a}
    home_norms = {norm_alnum_team(h) for h in home_aliases if h}

    def _check_row_orientation(db_away_val: str, db_home_val: str) -> Tuple[bool, bool]:
        """Returns `(matched_any, is_inverted)` comparing DB `(away, home)` against Covers `(away, home)`."""
        db_away_s = (db_away_val or "").strip()
        db_home_s = (db_home_val or "").strip()
        db_a_norm = norm_alnum_team(db_away_s)
        db_h_norm = norm_alnum_team(db_home_s)

        direct_a = db_away_s in away_aliases or db_a_norm in away_norms
        direct_h = db_home_s in home_aliases or db_h_norm in home_norms
        if direct_a and direct_h:
            return True, False

        inv_a = db_away_s in home_aliases or db_a_norm in home_norms
        inv_h = db_home_s in away_aliases or db_h_norm in away_norms
        if inv_a and inv_h:
            return True, True

        try:
            from matchup_dedup_ai import canonicalize_school_or_team
            in_a_k = canonicalize_school_or_team(away_team, sp) | canonicalize_school_or_team(raw_away, sp)
            in_h_k = canonicalize_school_or_team(home_team, sp) | canonicalize_school_or_team(raw_home, sp)
            db_a_k = canonicalize_school_or_team(db_away_s, sp)
            db_h_k = canonicalize_school_or_team(db_home_s, sp)
            if (in_a_k & db_a_k) and (in_h_k & db_h_k):
                return True, False
            if (in_a_k & db_h_k) and (in_h_k & db_a_k):
                return True, True
        except Exception:
            pass
        return False, False

    # 1. Exact covers_id match (still verify away/home orientation for neutral-site games!)
    if covers_id:
        cur.execute(
            """
            SELECT id, sport, date, away_team, home_team, status, is_final,
                   start_time_confirmed, covers_id, covers_matchup_url
            FROM sports.data
            WHERE covers_id = %s
            ORDER BY id ASC
            LIMIT 1
            """,
            (str(covers_id),),
        )
        r = cur.fetchone()
        if r:
            _, is_inv_cid = _check_row_orientation(r[3], r[4])
            return {
                "id": r[0], "sport": r[1], "date": r[2], "away_team": r[3], "home_team": r[4],
                "status": r[5], "is_final": r[6], "start_time_confirmed": r[7],
                "covers_id": r[8], "covers_matchup_url": r[9],
            }, is_inv_cid

    # 2. Match by sport + date window (±1 day) + team aliases

    cur.execute(
        """
        SELECT id, sport, date, away_team, home_team, status, is_final,
               start_time_confirmed, covers_id, covers_matchup_url
        FROM sports.data
        WHERE (UPPER(sport) = %s OR LEFT(UPPER(sport), 3) = LEFT(%s, 3))
          AND date::date BETWEEN %s::date - 1 AND %s::date + 1
        ORDER BY
            CASE WHEN date::date = %s::date THEN 0 ELSE 1 END,
            CASE WHEN date::time != '00:00:00' THEN 0 ELSE 1 END,
            id ASC
        """,
        (sp, sp, game_date, game_date, game_date),
    )
    candidates = cur.fetchall()

    for r in candidates:
        db_away = (r[3] or "").strip()
        db_home = (r[4] or "").strip()
        db_a_norm = norm_alnum_team(db_away)
        db_h_norm = norm_alnum_team(db_home)

        direct_a = db_away in away_aliases or db_a_norm in away_norms
        direct_h = db_home in home_aliases or db_h_norm in home_norms
        if direct_a and direct_h:
            return {
                "id": r[0], "sport": r[1], "date": r[2], "away_team": r[3], "home_team": r[4],
                "status": r[5], "is_final": r[6], "start_time_confirmed": r[7],
                "covers_id": r[8], "covers_matchup_url": r[9],
            }, False

        inv_a = db_away in home_aliases or db_a_norm in home_norms
        inv_h = db_home in away_aliases or db_h_norm in away_norms
        if inv_a and inv_h:
            return {
                "id": r[0], "sport": r[1], "date": r[2], "away_team": r[3], "home_team": r[4],
                "status": r[5], "is_final": r[6], "start_time_confirmed": r[7],
                "covers_id": r[8], "covers_matchup_url": r[9],
            }, True

    # 3. Shared bidirectional deterministic + `ayy`/`agy` deduplication resolver
    try:
        from matchup_dedup_ai import find_existing_matchup_interchangeable
        ex_shared, inv_shared = find_existing_matchup_interchangeable(
            cur,
            sport=sp,
            game_date=game_date,
            away_team=away_team,
            home_team=home_team,
            raw_away=raw_away,
            raw_home=raw_home,
            missing_col="covers_id",
            allow_ai=allow_agy_name_match,
        )
        if ex_shared:
            resolver._load_state()
            return ex_shared, inv_shared
    except Exception as shared_exc:
        print(f"  [Covers shared dedup note] {shared_exc}")

    return None, False


def record_covers_translation(cur, sport: str, raw_name: str, translated_name: str):
    """Stores a Covers raw school/team name -> canonical board name mapping if different."""
    r_clean = re.sub(r"\s*\(N\)\s*$", "", (raw_name or "").strip(), flags=re.IGNORECASE).strip()
    t_clean = (translated_name or "").strip()
    if not r_clean or not t_clean or r_clean.upper() == t_clean.upper():
        return
    try:
        cur.execute(
            """
            INSERT INTO sports.team_translations (sport, raw_name, translated_name, source)
            VALUES (%s, %s, %s, 'covers')
            ON CONFLICT (sport, raw_name) DO NOTHING
            """,
            (sport.upper(), r_clean, t_clean),
        )
    except Exception:
        pass


MIN_ELAPSED_FINAL_MINUTES: Dict[str, int] = {
    "NFL": 155,
    "CFB": 155,
    "NCAAF": 155,
    "NBA": 115,
    "WNBA": 105,
    "NHL": 125,
    "MLB": 125,
    "CBB": 95,
    "NCAAB": 95,
}


def _guard_early_final_status(
    sport: str,
    game_dt: Optional[dt.datetime],
    live_info: Dict[str, Any],
) -> Dict[str, Any]:
    """Prevents marking a game final before realistic minimum elapsed duration since kickoff."""
    if live_info.get("status") != "finished":
        return live_info
    if live_info.get("away_score") is None or live_info.get("home_score") is None:
        patched = dict(live_info)
        patched["status"] = "inprogress" if live_info.get("is_ingame") else None
        patched["is_postgame"] = False
        return patched
    if game_dt is not None and game_dt.time() != dt.time(0, 0):
        now_naive = dt.datetime.now(NY_TZ).replace(tzinfo=None)
        min_mins = MIN_ELAPSED_FINAL_MINUTES.get(sport.upper(), 95)
        elapsed_mins = (now_naive - game_dt).total_seconds() / 60.0
        if elapsed_mins < min_mins:
            patched = dict(live_info)
            patched["status"] = "inprogress"
            patched["is_postgame"] = False
            patched["is_ingame"] = True
            return patched
    return live_info


_LOGO_CACHE: Dict[Tuple[str, str], Optional[str]] = {}


def download_and_register_team_logo(
    cur,
    sport: str,
    league: str,
    team_name: str,
    abbr: str = "",
    img_src: str = "",
    dry_run: bool = False,
) -> Optional[str]:
    """
    Downloads the team mascot icon (SVG preferred, PNG/GIF fallback) from Covers
    into `django/sports/static/sports/team_logos/<sport>/` (and mirrors into
    `django/staticfiles/sports/team_logos/<sport>/`), registers it in `sports.team_logos`,
    and returns the web-accessible static path `/static/sports/team_logos/<sport>/<file>`.
    """
    sp_up = (sport or "").strip().upper()
    sp_low = sp_up.lower()
    lg_low = (league or "").strip().lower()
    t_clean = (team_name or "").strip()
    if not sp_up or not t_clean:
        return None

    abbr_clean = re.sub(r"[^a-z0-9_-]", "", (abbr or "").strip().lower())
    if not abbr_clean and img_src:
        m_ab = re.search(r"/([a-z0-9_-]+)\.(?:svg|png|gif)(?:\?|$)", img_src, re.IGNORECASE)
        if m_ab:
            abbr_clean = m_ab.group(1).lower()
    if not abbr_clean:
        abbr_clean = re.sub(r"[^a-z0-9]", "", t_clean.lower())[:16]
    if not abbr_clean or abbr_clean == "no_team":
        return None

    cache_key = (sp_up, abbr_clean)
    static_dir = REPO_DIR / "django" / "sports" / "static" / "sports" / "team_logos" / sp_low
    staticfiles_dir = REPO_DIR / "django" / "staticfiles" / "sports" / "team_logos" / sp_low

    static_url_found: Optional[str] = _LOGO_CACHE.get(cache_key)
    source_url_found: Optional[str] = img_src or None

    if not static_url_found:
        for ext in ("svg", "png", "gif"):
            f_cand = static_dir / f"{abbr_clean}.{ext}"
            if f_cand.is_file() and f_cand.stat().st_size > 80:
                static_url_found = f"/static/sports/team_logos/{sp_low}/{abbr_clean}.{ext}"
                # Ensure mirror in staticfiles_dir exists
                sf_cand = staticfiles_dir / f"{abbr_clean}.{ext}"
                if not sf_cand.is_file() and not dry_run:
                    try:
                        staticfiles_dir.mkdir(parents=True, exist_ok=True)
                        sf_cand.write_bytes(f_cand.read_bytes())
                    except Exception:
                        pass
                break

    if not static_url_found:
        candidate_urls: List[Tuple[str, str]] = []
        if img_src and "no_team" not in img_src:
            ext_m = re.search(r"\.(svg|png|gif)(?:\?|$)", img_src, re.IGNORECASE)
            ext = ext_m.group(1).lower() if ext_m else "svg"
            candidate_urls.append((img_src, ext))
        if lg_low and abbr_clean:
            svg_u = f"https://img.covers.com/covers/data/svg_logos/{lg_low}/{abbr_clean}.svg"
            png_u = f"https://img.covers.com/covers/data/new_logos/{lg_low}/{abbr_clean}.png"
            gif_u = f"https://img.covers.com/covers/data/logos/{lg_low}/{abbr_clean}.gif"
            for u, e in ((svg_u, "svg"), (png_u, "png"), (gif_u, "gif")):
                if not any(x[0] == u for x in candidate_urls):
                    candidate_urls.append((u, e))

        for u, ext in candidate_urls:
            try:
                r = requests.get(u, headers=HEADERS, timeout=10)
                if r.status_code == 200 and len(r.content) > 80 and "no_team" not in r.url:
                    if ext == "svg" and b"<html" in r.content[:200].lower():
                        continue
                    static_url_found = f"/static/sports/team_logos/{sp_low}/{abbr_clean}.{ext}"
                    source_url_found = u
                    if not dry_run:
                        static_dir.mkdir(parents=True, exist_ok=True)
                        staticfiles_dir.mkdir(parents=True, exist_ok=True)
                        (static_dir / f"{abbr_clean}.{ext}").write_bytes(r.content)
                        (staticfiles_dir / f"{abbr_clean}.{ext}").write_bytes(r.content)
                    break
            except Exception:
                continue

    if static_url_found:
        _LOGO_CACHE[cache_key] = static_url_found
        if not dry_run:
            try:
                cur.execute(
                    """
                    INSERT INTO sports.team_logos (sport, team_name, covers_abbr, static_url, source_url, updated_at)
                    VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (sport, team_name) DO UPDATE SET
                        covers_abbr = COALESCE(EXCLUDED.covers_abbr, sports.team_logos.covers_abbr),
                        static_url = EXCLUDED.static_url,
                        source_url = COALESCE(EXCLUDED.source_url, sports.team_logos.source_url),
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (sp_up, t_clean, abbr_clean, static_url_found, source_url_found),
                )
            except Exception:
                pass

    return static_url_found


def scrape_covers_sport_matchups(
    cur,
    resolver: CoversTeamResolver,
    league: str,
    target_date: dt.date,
    seed_new_games: bool = True,
    dry_run: bool = False,
) -> Dict[str, int]:
    """
    Scrapes `https://www.covers.com/sports/<league>/matchups?selectedDate=YYYY-MM-DD`,
    seeds new games (when `seed_new_games=True`), resolves unconfirmed 12:00 AM start times,
    and updates live game clock/period (`live_clock`), scores, and `"Trending to"` (`trending_to`).
    """
    sport = COVERS_LEAGUE_TO_SPORT[league]
    date_iso = target_date.isoformat()
    url = f"https://www.covers.com/sports/{league}/matchups?selectedDate={date_iso}"
    stats: Dict[str, Any] = {"inserted": 0, "updated": 0, "live_updated": 0, "skipped_non_d1": 0, "live_game_ids": []}

    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        if resp.status_code != 200:
            print(f"[update_covers] Warning: HTTP {resp.status_code} for {url}")
            return stats
    except Exception as exc:
        print(f"[update_covers] Error fetching {url}: {exc}")
        return stats

    soup = BeautifulSoup(resp.text, "html.parser")
    cards = soup.select("article.gamebox")
    if not cards:
        return stats

    for card in cards:
        card_id_attr = card.get("id") or ""
        m_cid = re.search(r"(\d+)$", card_id_attr)
        covers_id = m_cid.group(1) if m_cid else None

        matchup_btn = card.select_one("a.matchup-btn-link")
        covers_matchup_url = None
        if matchup_btn and matchup_btn.get("href"):
            href = matchup_btn["href"].strip()
            covers_matchup_url = href if href.startswith("http") else f"https://www.covers.com{href}"
        elif covers_id:
            covers_matchup_url = f"https://www.covers.com/sports/game/{covers_id}"

        header_el = card.select_one("#gamebox-header, .gamebox-header")
        if not header_el:
            continue
        header_txt = header_el.get_text(" ", strip=True)
        if "@" not in header_txt:
            continue
        is_neutral_card = bool(re.search(r"\(\s*N\s*\)", header_txt, re.IGNORECASE))
        parts = [p.strip() for p in header_txt.split("@", 1)]
        raw_away = re.sub(r"\s*\(\s*N\s*\)\s*$", "", parts[0], flags=re.IGNORECASE).strip()
        raw_home = re.sub(r"\s*\(\s*N\s*\)\s*$", "", parts[1], flags=re.IGNORECASE).strip()

        # Filter out non-D1 exhibition games in NCAAB (CBB) when seeding pre-game cards
        away_conf = re.sub(r"-conference$", "", (card.get("data-awayconference") or "").strip().lower())
        home_conf = re.sub(r"-conference$", "", (card.get("data-homeconference") or "").strip().lower())
        pregame_odds = parse_covers_pregame_card_odds(card, sport)
        card_classes = {c.lower() for c in (card.get("class") or [])}
        is_live_or_post_card = ("ingamebox" in card_classes) or ("postgamebox" in card_classes)

        if sport == "CBB" and not is_live_or_post_card:
            if (away_conf not in NCAAB_D1_CONFERENCES or home_conf not in NCAAB_D1_CONFERENCES) and not pregame_odds["has_odds"]:
                stats["skipped_non_d1"] += 1
                continue

        anchors = card.select("a.gamebox-team-anchor")
        away_slug = anchors[0].get("href", "").split("/")[-1] if len(anchors) >= 1 else ""
        home_slug = anchors[1].get("href", "").split("/")[-1] if len(anchors) >= 2 else ""
        away_img = anchors[0].select_one("img.team-logo-box, img") if len(anchors) >= 1 else None
        home_img = anchors[1].select_one("img.team-logo-box, img") if len(anchors) >= 2 else None
        away_img_src = (away_img.get("src") or "").strip() if away_img else ""
        home_img_src = (home_img.get("src") or "").strip() if home_img else ""
        away_abbr = (
            (away_img.get("data-abbreviation") if away_img else None)
            or card.get("data-away-team-shortname")
            or ""
        )
        home_abbr = (
            (home_img.get("data-abbreviation") if home_img else None)
            or card.get("data-home-team-shortname")
            or ""
        )

        away_team = resolver.resolve(
            sport,
            raw_away,
            nickname=card.get("data-away-team-nickname", ""),
            shortname=card.get("data-away-team-shortname", ""),
            slug=away_slug,
        )
        home_team = resolver.resolve(
            sport,
            raw_home,
            nickname=card.get("data-home-team-nickname", ""),
            shortname=card.get("data-home-team-shortname", ""),
            slug=home_slug,
        )
        if not away_team or not home_team:
            continue

        away_logo_url = download_and_register_team_logo(
            cur,
            sport=sport,
            league=league,
            team_name=away_team,
            abbr=away_abbr,
            img_src=away_img_src,
            dry_run=dry_run,
        )
        home_logo_url = download_and_register_team_logo(
            cur,
            sport=sport,
            league=league,
            team_name=home_team,
            abbr=home_abbr,
            img_src=home_img_src,
            dry_run=dry_run,
        )

        game_dt, time_confirmed = parse_covers_pregame_datetime(card, target_date)
        live_info = _guard_early_final_status(sport, game_dt, parse_covers_live_telemetry(card))

        existing, is_inverted = find_existing_game_in_db(
            cur,
            resolver,
            sport=sport,
            game_date=game_dt.date(),
            away_team=away_team,
            home_team=home_team,
            covers_id=covers_id,
            raw_away=raw_away,
            raw_home=raw_home,
            allow_agy_name_match=not dry_run,
        )

        eff_away_logo = home_logo_url if is_inverted else away_logo_url
        eff_home_logo = away_logo_url if is_inverted else home_logo_url

        # Orient pre-game card consensus % to sports.data row (Away %)
        card_cons_pct = pregame_odds.get("away_consensus_pct")
        if card_cons_pct is not None and is_inverted:
            card_cons_pct = 100 - int(card_cons_pct)

        if existing:
            gid = existing["id"]
            existing_dt = existing["date"]
            needs_time_update = (
                time_confirmed
                and game_dt.time() != dt.time(0, 0)
                and (
                    existing_dt is None
                    or existing_dt.time() == dt.time(0, 0)
                    or not existing.get("start_time_confirmed")
                )
            )
            new_dt_val = game_dt if needs_time_update else existing_dt
            # Only Pikkit uses T-0 frozen numbers; Covers splits update whenever available.
            kicked_off = False

            # Determine scores oriented to existing row
            a_sc = live_info["away_score"]
            h_sc = live_info["home_score"]
            a_reg = live_info.get("away_reg_score")
            h_reg = live_info.get("home_reg_score")
            if is_inverted:
                if a_sc is not None and h_sc is not None:
                    a_sc, h_sc = h_sc, a_sc
                if a_reg is not None and h_reg is not None:
                    a_reg, h_reg = h_reg, a_reg

            eff_status = live_info["status"]
            eff_clock = live_info["live_clock"]
            # Guard against cross-date false finalization or premature finalization (<105 min after confirmed start)
            if (
                eff_status in ("finished", "inprogress", "halftime")
                and existing_dt is not None
                and existing_dt.time() != dt.time(0, 0)
                and bool(existing.get("start_time_confirmed"))
                and str(existing.get("covers_id") or "") != str(covers_id or "")
                and existing_dt.date() != target_date
            ):
                # Do not apply live/postgame score from target_date to an unlinked game confirmed on a different calendar date
                continue

            if (
                eff_status == "finished"
                and new_dt_val is not None
                and new_dt_val.time() != dt.time(0, 0)
                and bool(existing.get("start_time_confirmed") or time_confirmed)
            ):
                now_naive_et = dt.datetime.now(NY_TZ).replace(tzinfo=None)
                elapsed_min = (now_naive_et - new_dt_val).total_seconds() / 60.0
                if elapsed_min < 105:
                    # Premature finalization guard: game started <105 minutes ago
                    eff_status = "inprogress" if elapsed_min >= -5 else None
                    if eff_status == "inprogress" and not eff_clock:
                        eff_clock = "INT" if sport == "NHL" else "LIVE"

            if dry_run:
                print(
                    f"  [DRY-RUN Update] {sport} #{gid}: {existing['away_team']} @ {existing['home_team']} "
                    f"(covers_id={covers_id}, status={eff_status!r}, live_clock={eff_clock!r}, trending_to={live_info['trending_to']!r}, "
                    f"logos=({eff_away_logo}, {eff_home_logo}))"
                )
                stats["updated"] += 1
                continue

            # Update existing row
            eff_home_ml = pregame_odds["home_ml_line"]
            if is_inverted and eff_home_ml is not None:
                eff_home_ml = -float(eff_home_ml) if abs(float(eff_home_ml)) <= 105 else None
            eff_neutral = bool(is_neutral_card or is_inverted)

            cur.execute(
                """
                UPDATE sports.data
                SET covers_id = COALESCE(%s, covers_id),
                    covers_matchup_url = COALESCE(%s, covers_matchup_url),
                    away_logo_url = COALESCE(%s, away_logo_url),
                    home_logo_url = COALESCE(%s, home_logo_url),
                    is_neutral_site = CASE WHEN %s THEN TRUE ELSE COALESCE(is_neutral_site, FALSE) END,
                    date = CASE WHEN %s THEN %s ELSE date END,
                    start_time_confirmed = CASE WHEN %s THEN TRUE ELSE start_time_confirmed END,
                    tickets_covers = CASE
                        WHEN NOT %s AND %s NOT IN ('NHL', 'MLB') AND %s IS NOT NULL THEN COALESCE(tickets_covers, %s)
                        ELSE tickets_covers
                    END,
                    tickets_covers_ml = CASE
                        WHEN NOT %s AND %s IN ('NHL', 'MLB') AND %s IS NOT NULL THEN COALESCE(tickets_covers_ml, %s)
                        ELSE tickets_covers_ml
                    END,
                    close_spread_pk = COALESCE(close_spread_pk, %s),
                    close_total_pk = COALESCE(close_total_pk, %s),
                    close_ml_pk = COALESCE(close_ml_pk, %s),
                    status = CASE
                        WHEN is_final IS TRUE AND away_score IS NOT NULL AND home_score IS NOT NULL THEN status
                        WHEN %s = 'finished' THEN 'finished'
                        WHEN %s IN ('inprogress', 'halftime') THEN %s
                        ELSE status
                    END,
                    status_updated_at = CASE
                        WHEN %s IS NOT NULL AND status IS DISTINCT FROM %s THEN CURRENT_TIMESTAMP
                        ELSE status_updated_at
                    END,
                    is_final = CASE
                        WHEN %s = 'finished' THEN TRUE
                        ELSE is_final
                    END,
                    is_overtime = COALESCE(%s, is_overtime),
                    away_score = CASE
                        WHEN %s IS NOT NULL AND (is_final IS NOT TRUE OR away_score IS NULL OR %s = 'finished') THEN %s
                        ELSE away_score
                    END,
                    home_score = CASE
                        WHEN %s IS NOT NULL AND (is_final IS NOT TRUE OR home_score IS NULL OR %s = 'finished') THEN %s
                        ELSE home_score
                    END,
                    away_reg_score = COALESCE(%s, away_reg_score),
                    home_reg_score = COALESCE(%s, home_reg_score),
                    live_clock = CASE
                        WHEN is_final IS TRUE OR %s = 'finished' THEN NULL
                        WHEN %s IN ('inprogress', 'halftime') THEN %s
                        ELSE live_clock
                    END,
                    trending_total = COALESCE(%s, trending_total),
                    trending_to = COALESCE(%s, trending_to),
                    covers_cover_by = COALESCE(%s, covers_cover_by),
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (
                    covers_id,
                    covers_matchup_url,
                    eff_away_logo,
                    eff_home_logo,
                    eff_neutral,
                    bool(needs_time_update),
                    game_dt,
                    bool(needs_time_update),
                    bool(kicked_off),
                    sport,
                    card_cons_pct,
                    card_cons_pct,
                    bool(kicked_off),
                    sport,
                    card_cons_pct,
                    card_cons_pct,
                    (-pregame_odds["home_spread_line"] if is_inverted and pregame_odds["home_spread_line"] is not None else pregame_odds["home_spread_line"]),
                    pregame_odds["total_line"],
                    eff_home_ml,
                    eff_status,
                    eff_status,
                    eff_status,
                    eff_status,
                    eff_status,
                    eff_status,
                    live_info["is_overtime"],
                    a_sc,
                    eff_status,
                    a_sc,
                    h_sc,
                    eff_status,
                    h_sc,
                    a_reg,
                    h_reg,
                    eff_status,
                    eff_status,
                    eff_clock,
                    live_info["trending_total"],
                    live_info["trending_to"],
                    live_info["covers_cover_by"],
                    gid,
                ),
            )
            stats["updated"] += 1
            if eff_status in ("inprogress", "halftime") and not existing.get("is_final"):
                stats["live_updated"] += 1
                stats["live_game_ids"].append(gid)
                print(
                    f"  🔴 [Covers LIVE] {sport} #{gid}: {existing['away_team']} {a_sc} @ {existing['home_team']} {h_sc} "
                    f"| {eff_clock} | {live_info['trending_to'] or 'N/A'}"
                )
            elif eff_status == "finished" and not existing.get("is_final") and a_sc is not None and h_sc is not None:
                stats["live_updated"] += 1
                ot_lbl = " (OT)" if live_info.get("is_overtime") else ""
                print(
                    f"  🏁 [Covers FINAL] {sport} #{gid}: {existing['away_team']} {a_sc} @ {existing['home_team']} {h_sc}{ot_lbl}"
                )
                try:
                    cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                except Exception as grade_exc:
                    print(f"  [Covers Grade Warning] #{gid}: {grade_exc}")
        elif seed_new_games and not live_info["is_postgame"] and time_confirmed:
            if dry_run:
                print(
                    f"  [DRY-RUN Seed] {sport}: {away_team} @ {home_team} at {game_dt} "
                    f"(confirmed={time_confirmed}, neutral={is_neutral_card}, covers_id={covers_id}, logos=({away_logo_url}, {home_logo_url}))"
                )
                stats["inserted"] += 1
                continue

            init_status = live_info["status"] or "upcoming"
            init_final = bool(live_info["status"] == "finished")
            init_tix_sp = card_cons_pct if sport not in ("NHL", "MLB") else None
            init_tix_ml = card_cons_pct if sport in ("NHL", "MLB") else None

            cur.execute(
                """
                INSERT INTO sports.data (
                    sport, date, start_time_confirmed, away_team, home_team,
                    is_neutral_site,
                    status, is_final, away_score, home_score,
                    covers_id, covers_matchup_url,
                    away_logo_url, home_logo_url,
                    tickets_covers, tickets_covers_ml,
                    close_spread_pk, close_total_pk, close_ml_pk,
                    live_clock, trending_total, trending_to, covers_cover_by
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s,
                    %s, %s, %s, %s,
                    %s, %s,
                    %s, %s,
                    %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s
                )
                ON CONFLICT (home_team, away_team, date) DO UPDATE SET
                    covers_id = COALESCE(EXCLUDED.covers_id, sports.data.covers_id),
                    covers_matchup_url = COALESCE(EXCLUDED.covers_matchup_url, sports.data.covers_matchup_url),
                    away_logo_url = COALESCE(EXCLUDED.away_logo_url, sports.data.away_logo_url),
                    home_logo_url = COALESCE(EXCLUDED.home_logo_url, sports.data.home_logo_url),
                    is_neutral_site = COALESCE(sports.data.is_neutral_site, FALSE) OR COALESCE(EXCLUDED.is_neutral_site, FALSE),
                    start_time_confirmed = sports.data.start_time_confirmed OR EXCLUDED.start_time_confirmed,
                    live_clock = COALESCE(EXCLUDED.live_clock, sports.data.live_clock),
                    trending_total = COALESCE(EXCLUDED.trending_total, sports.data.trending_total),
                    trending_to = COALESCE(EXCLUDED.trending_to, sports.data.trending_to),
                    covers_cover_by = COALESCE(EXCLUDED.covers_cover_by, sports.data.covers_cover_by),
                    modified_at = CURRENT_TIMESTAMP
                RETURNING id
                """,
                (
                    sport,
                    game_dt,
                    bool(time_confirmed),
                    away_team,
                    home_team,
                    bool(is_neutral_card),
                    init_status,
                    init_final,
                    live_info["away_score"],
                    live_info["home_score"],
                    covers_id,
                    covers_matchup_url,
                    away_logo_url,
                    home_logo_url,
                    init_tix_sp,
                    init_tix_ml,
                    pregame_odds["home_spread_line"],
                    pregame_odds["total_line"],
                    pregame_odds["home_ml_line"],
                    live_info["live_clock"] if live_info["is_ingame"] else None,
                    live_info["trending_total"],
                    live_info["trending_to"],
                    live_info["covers_cover_by"],
                ),
            )
            ins_row = cur.fetchone()
            for alias_src in (raw_away, away_abbr.upper() if away_abbr else "", (card.get("data-away-team-nickname") or "").title()):
                if alias_src:
                    record_covers_translation(cur, sport, alias_src, away_team)
            for alias_src in (raw_home, home_abbr.upper() if home_abbr else "", (card.get("data-home-team-nickname") or "").title()):
                if alias_src:
                    record_covers_translation(cur, sport, alias_src, home_team)
            resolver._load_state()
            stats["inserted"] += 1
            print(
                f"  🌱 [Covers Seed] {sport} #{ins_row[0] if ins_row else '?'}: "
                f"{away_team} @ {home_team} ({game_dt.strftime('%Y-%m-%d %I:%M %p')} ET, covers_id={covers_id})"
            )

    return stats


def _parse_consensus_date_cell(
    date_text: str,
    ref_year: int,
    ref_date: Optional[dt.date] = None,
) -> Optional[dt.datetime]:
    """Parses `'Wed. Nov 18 8:00 pm ET'` or `'Wed. Nov. 18 10:00 pm ET'` into a naive Eastern datetime."""
    if not date_text:
        return None
    m_dt = re.search(
        r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})\b",
        date_text,
        re.IGNORECASE,
    )
    if not m_dt:
        return None
    mon_str = m_dt.group(1)[:3].title()
    day_int = int(m_dt.group(2))
    eff_year = ref_year
    if ref_date is not None:
        if ref_date.month == 1 and mon_str == "Dec":
            eff_year = ref_year - 1
        elif ref_date.month == 12 and mon_str == "Jan":
            eff_year = ref_year + 1
    try:
        d_val = dt.datetime.strptime(f"{eff_year} {mon_str} {day_int:02d}", "%Y %b %d").date()
    except ValueError:
        return None

    m_tm = re.search(r"(\d{1,2}):(\d{2})\s*(am|pm)", date_text, re.IGNORECASE)
    if m_tm:
        hr = int(m_tm.group(1))
        mn = int(m_tm.group(2))
        ampm = m_tm.group(3).upper()
        if ampm == "PM" and hr != 12:
            hr += 12
        elif ampm == "AM" and hr == 12:
            hr = 0
        return dt.datetime.combine(d_val, dt.time(hr, mn))
    return dt.datetime.combine(d_val, dt.time(0, 0))


def _fetch_consensus_table_rows(
    url: str,
    is_totals: bool,
    ref_year: int,
    ref_date: Optional[dt.date] = None,
) -> List[Dict[str, Any]]:
    """
    Fetches and parses a `contests.covers.com/consensus/topconsensus/...` or
    `topoverunderconsensus/...` table.
    """
    rows_out: List[Dict[str, Any]] = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        if resp.status_code != 200:
            return rows_out
    except Exception as exc:
        print(f"[update_covers] Warning fetching {url}: {exc}")
        return rows_out

    soup = BeautifulSoup(resp.text, "html.parser")
    trs = soup.select(".covers-CoversConsensus-consensusTableContainer table tr")
    for tr in trs[1:]:
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue

        # 1. League & Teams
        lg_el = tds[0].select_one(".covers-CoversConsensus-table--league")
        lg_txt = (lg_el.get_text(strip=True) if lg_el else "").lower()
        sport = COVERS_LEAGUE_TO_SPORT.get(lg_txt)
        if not sport:
            continue

        tb1 = tds[0].select_one(".covers-CoversConsensus-table--teamBlock")
        tb2 = tds[0].select_one(".covers-CoversConsensus-table--teamBlock2")
        if not tb1 or not tb2:
            continue

        a1 = tb1.find("a")
        a2 = tb2.find("a")
        img1 = tb1.find("img")
        img2 = tb2.find("img")

        away_title = (a1.get("title") if a1 else "") or (a1.get_text(strip=True) if a1 else "")
        home_title = (a2.get("title") if a2 else "") or (a2.get_text(strip=True) if a2 else "")
        away_short = a1.get_text(strip=True) if a1 else ""
        home_short = a2.get_text(strip=True) if a2 else ""
        away_alt = re.sub(r"\s+Picks$", "", (img1.get("alt") or "").strip(), flags=re.IGNORECASE) if img1 else ""
        home_alt = re.sub(r"\s+Picks$", "", (img2.get("alt") or "").strip(), flags=re.IGNORECASE) if img2 else ""

        # 2. Date & Time
        dt_val = _parse_consensus_date_cell(
            tds[1].get_text(" ", strip=True),
            ref_year=ref_year,
            ref_date=ref_date,
        )
        if not dt_val:
            continue

        # 3. Consensus % and Raw Picks
        pct_lines = [s.strip() for s in tds[2].get_text("\n", strip=True).splitlines() if s.strip()]
        pick_lines = [s.strip() for s in tds[4].get_text("\n", strip=True).splitlines() if s.strip()]
        nums_pct = [int(m.group(1)) for line in pct_lines for m in [re.search(r"(\d+)\s*%", line)] if m]
        nums_picks = [int(m.group(1)) for line in pick_lines for m in [re.search(r"(\d+)", line)] if m]

        if len(nums_pct) < 2:
            continue

        total_picks = sum(nums_picks[:2]) if len(nums_picks) >= 2 else (nums_picks[0] if nums_picks else 0)

        if is_totals:
            # Check if first line is Over or Under
            first_line_lower = pct_lines[0].lower() if pct_lines else ""
            if "under" in first_line_lower and "over" not in first_line_lower:
                over_pct = nums_pct[1]
            else:
                over_pct = nums_pct[0]
            away_pct = None
        else:
            # In Sides/ML table, first line is always Away teamBlock, second line is Home teamBlock2
            away_pct = nums_pct[0]
            over_pct = None

        # 4. Contest UUID if present in Details column
        contest_uuid = None
        if len(tds) >= 6:
            det_a = tds[5].find("a", href=True)
            if det_a:
                m_uuid = re.search(r"matchupconsensusdetails/([0-9a-fA-F\-]{20,})", det_a["href"])
                if m_uuid:
                    contest_uuid = m_uuid.group(1)

        rows_out.append({
            "sport": sport,
            "date": dt_val,
            "away_title": away_title,
            "home_title": home_title,
            "away_short": away_short,
            "home_short": home_short,
            "away_alt": away_alt,
            "home_alt": home_alt,
            "away_pct": away_pct,
            "over_pct": over_pct,
            "total_picks": total_picks,
            "contest_uuid": contest_uuid,
        })

    return rows_out


def scrape_covers_consensus_splits(
    cur,
    resolver: CoversTeamResolver,
    leagues: List[str],
    date_suffix: Optional[str] = None,
    allow_started_backfill: bool = False,
    dry_run: bool = False,
) -> int:
    """
    Scrapes Normal (`overall`) and Top 10% (`top10pct`) consensus % and raw pick counts
    for Sides/ML (`topconsensus`) and Totals (`topoverunderconsensus`) from `contests.covers.com/consensus`
    and updates `sports.data` + appends to the Covers Data Lake.
    """
    now_ny = dt.datetime.now(NY_TZ)
    ref_year = now_ny.year
    ref_date: Optional[dt.date] = None
    if date_suffix:
        try:
            ref_date = dt.date.fromisoformat(str(date_suffix).strip()[:10])
            ref_year = ref_date.year
        except ValueError:
            pass
    sfx = f"/{date_suffix}" if date_suffix else ""

    # Keyed by sports.data.id -> merged consensus dict
    updates_by_gid: Dict[int, Dict[str, Any]] = {}

    for lg in leagues:
        sport = COVERS_LEAGUE_TO_SPORT[lg]
        is_ml_sport = sport in ("NHL", "MLB")

        endpoints = [
            (f"https://contests.covers.com/consensus/topconsensus/{lg}/overall{sfx}", False, False),
            (f"https://contests.covers.com/consensus/topconsensus/{lg}/top10pct{sfx}", False, True),
            (f"https://contests.covers.com/consensus/topoverunderconsensus/{lg}/overall{sfx}", True, False),
            (f"https://contests.covers.com/consensus/topoverunderconsensus/{lg}/top10pct{sfx}", True, True),
        ]

        for url, is_totals, is_top10 in endpoints:
            parsed_rows = _fetch_consensus_table_rows(
                url,
                is_totals=is_totals,
                ref_year=ref_year,
                ref_date=ref_date,
            )
            for item in parsed_rows:
                a_nick = item["away_alt"].split()[-1] if item["away_alt"] else ""
                h_nick = item["home_alt"].split()[-1] if item["home_alt"] else ""
                away_res = resolver.resolve(
                    sport,
                    item["away_title"],
                    nickname=a_nick,
                    shortname=item["away_short"],
                    slug=item["away_alt"].replace(" ", "-"),
                )
                home_res = resolver.resolve(
                    sport,
                    item["home_title"],
                    nickname=h_nick,
                    shortname=item["home_short"],
                    slug=item["home_alt"].replace(" ", "-"),
                )
                existing, is_inverted = find_existing_game_in_db(
                    cur,
                    resolver,
                    sport=sport,
                    game_date=item["date"].date(),
                    away_team=away_res,
                    home_team=home_res,
                    raw_away=item["away_title"],
                    raw_home=item["home_title"],
                )
                if not existing:
                    continue

                gid = existing["id"]
                u = updates_by_gid.setdefault(
                    gid,
                    {
                        "game": existing,
                        "contest_uuid": None,
                        "tickets_covers": None,
                        "tickets_covers_t": None,
                        "tickets_covers_ml": None,
                        "top10_covers": None,
                        "top10_covers_t": None,
                        "top10_covers_ml": None,
                        "picks_covers": None,
                        "picks_covers_t": None,
                        "picks_covers_ml": None,
                        "top10_picks_covers": None,
                        "top10_picks_covers_t": None,
                        "top10_picks_covers_ml": None,
                    },
                )
                if item.get("contest_uuid"):
                    u["contest_uuid"] = item["contest_uuid"]

                if is_totals:
                    ov_pct = item["over_pct"]
                    p_cnt = item["total_picks"]
                    if is_top10:
                        u["top10_covers_t"] = ov_pct
                        u["top10_picks_covers_t"] = p_cnt
                    else:
                        u["tickets_covers_t"] = ov_pct
                        u["picks_covers_t"] = p_cnt
                else:
                    aw_pct = item["away_pct"]
                    if aw_pct is not None and is_inverted:
                        aw_pct = 100 - int(aw_pct)
                    p_cnt = item["total_picks"]
                    if is_ml_sport:
                        if is_top10:
                            u["top10_covers_ml"] = aw_pct
                            u["top10_picks_covers_ml"] = p_cnt
                        else:
                            u["tickets_covers_ml"] = aw_pct
                            u["picks_covers_ml"] = p_cnt
                    else:
                        if is_top10:
                            u["top10_covers"] = aw_pct
                            u["top10_picks_covers"] = p_cnt
                        else:
                            u["tickets_covers"] = aw_pct
                            u["picks_covers"] = p_cnt

    updated_count = 0
    lake_dir = REPO_DIR / "data_lake" / "covers"
    lake_dir.mkdir(parents=True, exist_ok=True)
    lake_file = lake_dir / f"covers_snapshots_{now_ny.strftime('%Y-%m-%d')}.jsonl"

    for gid, u in updates_by_gid.items():
        g = u["game"]
        freeze_live = False

        if dry_run:
            print(
                f"  [DRY-RUN Consensus] #{gid} [{g['sport']}] {g['away_team']} @ {g['home_team']}: "
                f"side={u['tickets_covers']}% (top10={u['top10_covers']}%, picks={u['picks_covers']}), "
                f"tot={u['tickets_covers_t']}% (top10={u['top10_covers_t']}%, picks={u['picks_covers_t']}), "
                f"ml={u['tickets_covers_ml']}% (top10={u['top10_covers_ml']}%, picks={u['picks_covers_ml']})"
            )
            updated_count += 1
            continue

        cur.execute(
            """
            UPDATE sports.data
            SET covers_contest_id = COALESCE(%s, covers_contest_id),
                tickets_covers = CASE WHEN NOT %s THEN COALESCE(%s, tickets_covers) ELSE COALESCE(tickets_covers, %s) END,
                tickets_covers_t = CASE WHEN NOT %s THEN COALESCE(%s, tickets_covers_t) ELSE COALESCE(tickets_covers_t, %s) END,
                tickets_covers_ml = CASE WHEN NOT %s THEN COALESCE(%s, tickets_covers_ml) ELSE COALESCE(tickets_covers_ml, %s) END,
                top10_covers = CASE WHEN NOT %s THEN COALESCE(%s, top10_covers) ELSE COALESCE(top10_covers, %s) END,
                top10_covers_t = CASE WHEN NOT %s THEN COALESCE(%s, top10_covers_t) ELSE COALESCE(top10_covers_t, %s) END,
                top10_covers_ml = CASE WHEN NOT %s THEN COALESCE(%s, top10_covers_ml) ELSE COALESCE(top10_covers_ml, %s) END,
                picks_covers = CASE WHEN NOT %s THEN COALESCE(%s, picks_covers) ELSE COALESCE(picks_covers, %s) END,
                picks_covers_t = CASE WHEN NOT %s THEN COALESCE(%s, picks_covers_t) ELSE COALESCE(picks_covers_t, %s) END,
                picks_covers_ml = CASE WHEN NOT %s THEN COALESCE(%s, picks_covers_ml) ELSE COALESCE(picks_covers_ml, %s) END,
                top10_picks_covers = CASE WHEN NOT %s THEN COALESCE(%s, top10_picks_covers) ELSE COALESCE(top10_picks_covers, %s) END,
                top10_picks_covers_t = CASE WHEN NOT %s THEN COALESCE(%s, top10_picks_covers_t) ELSE COALESCE(top10_picks_covers_t, %s) END,
                top10_picks_covers_ml = CASE WHEN NOT %s THEN COALESCE(%s, top10_picks_covers_ml) ELSE COALESCE(top10_picks_covers_ml, %s) END,
                modified_at = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (
                u["contest_uuid"],
                freeze_live, u["tickets_covers"], u["tickets_covers"],
                freeze_live, u["tickets_covers_t"], u["tickets_covers_t"],
                freeze_live, u["tickets_covers_ml"], u["tickets_covers_ml"],
                freeze_live, u["top10_covers"], u["top10_covers"],
                freeze_live, u["top10_covers_t"], u["top10_covers_t"],
                freeze_live, u["top10_covers_ml"], u["top10_covers_ml"],
                freeze_live, u["picks_covers"], u["picks_covers"],
                freeze_live, u["picks_covers_t"], u["picks_covers_t"],
                freeze_live, u["picks_covers_ml"], u["picks_covers_ml"],
                freeze_live, u["top10_picks_covers"], u["top10_picks_covers"],
                freeze_live, u["top10_picks_covers_t"], u["top10_picks_covers_t"],
                freeze_live, u["top10_picks_covers_ml"], u["top10_picks_covers_ml"],
                gid,
            ),
        )
        updated_count += 1

        # Append to Covers Data Lake JSONL
        try:
            snap = {
                "ts": now_ny.isoformat(),
                "game_id": gid,
                "sport": g["sport"],
                "game_date": str(g["date"]),
                "away_team": g["away_team"],
                "home_team": g["home_team"],
                "tickets_covers": u["tickets_covers"],
                "tickets_covers_t": u["tickets_covers_t"],
                "tickets_covers_ml": u["tickets_covers_ml"],
                "top10_covers": u["top10_covers"],
                "top10_covers_t": u["top10_covers_t"],
                "top10_covers_ml": u["top10_covers_ml"],
                "picks_covers": u["picks_covers"],
                "picks_covers_t": u["picks_covers_t"],
                "picks_covers_ml": u["picks_covers_ml"],
                "top10_picks_covers": u["top10_picks_covers"],
                "top10_picks_covers_t": u["top10_picks_covers_t"],
                "top10_picks_covers_ml": u["top10_picks_covers_ml"],
            }
            with open(lake_file, "a", encoding="utf-8") as lf:
                lf.write(json.dumps(snap) + "\n")
        except Exception:
            pass

    return updated_count


def run_covers_pipeline(
    target_date: Optional[str] = None,
    days: int = 2,
    sports_filter: Optional[List[str]] = None,
    seed_new_games: bool = True,
    live_only: bool = False,
    dry_run: bool = False,
) -> Dict[str, int]:
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    ensure_covers_columns(cur)
    resolver = CoversTeamResolver(cur)

    now_ny = dt.datetime.now(NY_TZ)
    base_date = (
        dt.date.fromisoformat(target_date)
        if target_date
        else now_ny.date()
    )

    if sports_filter:
        leagues = []
        for s in sports_filter:
            su = s.strip().upper()
            lg = SPORT_TO_COVERS_LEAGUE.get(su) or s.strip().lower()
            if lg in COVERS_LEAGUE_TO_SPORT and lg not in leagues:
                leagues.append(lg)
    else:
        leagues = ["nhl", "nba", "ncaab", "nfl", "ncaaf", "mlb", "wnba"]

    daily_dates = [base_date + dt.timedelta(days=offset) for offset in range(max(1, days))]
    weekly_dates = [base_date, base_date + dt.timedelta(days=7), base_date + dt.timedelta(days=14)]
    if live_only:
        daily_dates = [base_date]
        weekly_dates = [base_date]

    totals: Dict[str, Any] = {"inserted": 0, "updated": 0, "live_updated": 0, "consensus_updated": 0, "live_game_ids": []}

    for lg in leagues:
        lg_dates = weekly_dates if lg in ("nfl", "ncaaf") else daily_dates
        for d_val in lg_dates:
            st = scrape_covers_sport_matchups(
                cur,
                resolver,
                league=lg,
                target_date=d_val,
                seed_new_games=seed_new_games and not live_only,
                dry_run=dry_run,
            )
            totals["inserted"] += st["inserted"]
            totals["updated"] += st["updated"]
            totals["live_updated"] += st["live_updated"]
            if st.get("live_game_ids"):
                totals["live_game_ids"].extend(st["live_game_ids"])

    if not live_only:
        # 1. Scrape upcoming consensus across active leagues
        c_up = scrape_covers_consensus_splits(
            cur,
            resolver,
            leagues=leagues,
            date_suffix=None,
            allow_started_backfill=False,
            dry_run=dry_run,
        )
        # 2. Also scrape today's date-specific consensus page so games that already started today
        #    still get their pre-game Covers consensus % & pick counts backfilled if NULL
        c_today = scrape_covers_consensus_splits(
            cur,
            resolver,
            leagues=leagues,
            date_suffix=base_date.isoformat(),
            allow_started_backfill=True,
            dry_run=dry_run,
        )
        totals["consensus_updated"] = c_up + c_today

    if not dry_run and (totals["inserted"] + totals["updated"] + totals["live_updated"] + totals["consensus_updated"]) > 0:
        try:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sports.source_feed_status (
                    source_key TEXT PRIMARY KEY,
                    last_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    note TEXT
                );
                INSERT INTO sports.source_feed_status (source_key, last_updated_at)
                VALUES ('covers', NOW())
                ON CONFLICT (source_key) DO UPDATE SET last_updated_at = NOW();
                """
            )
        except Exception as hb_exc:
            print(f"[update_covers] Warning updating source_feed_status: {hb_exc}")

    print(
        f"\n✅ [update_covers] Done: seeded={totals['inserted']}, "
        f"matchups_updated={totals['updated']}, live_updated={totals['live_updated']}, "
        f"consensus_updated={totals['consensus_updated']}"
    )
    cur.close()
    conn.close()
    return totals


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Seed games and update live 'Trending to', live clock, and Normal/Top10% consensus splits from Covers.com."
    )
    parser.add_argument("--date", type=str, default=None, help="Base date YYYY-MM-DD (default: today ET).")
    parser.add_argument("--days", type=int, default=5, help="Number of days of daily matchup pages to scan (default: 5; NFL/CFB scan 3 weeks).")
    parser.add_argument("--sport", type=str, default=None, help="Comma-separated sports filter (e.g. NHL,NBA,CBB).")
    parser.add_argument("--no-seed", action="store_true", help="Only update existing games in sports.data (do not INSERT new games).")
    parser.add_argument("--live-only", action="store_true", help="Fast live pass: only scrape main matchup pages for live scores, clock, and 'Trending to'.")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without writing to PostgreSQL.")
    args = parser.parse_args()

    sports_filter = [s.strip() for s in args.sport.split(",") if s.strip()] if args.sport else None
    run_covers_pipeline(
        target_date=args.date,
        days=args.days,
        sports_filter=sports_filter,
        seed_new_games=not args.no_seed,
        live_only=args.live_only,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
