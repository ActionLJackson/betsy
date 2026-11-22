#!/usr/bin/env python3
"""
backfill_covers_consensus.py (v2 — Full HTML.gz Spider + Data Lake + Dual-DB Backfill)
======================================================================================
Polite, resumable historical Covers.com spider & backfill worker for Lightsail (`betsy`).

What is recorded & where:
1. Raw Gzipped HTML Archive (`data_lake/covers/raw_html/<YYYY>/<league>/<YYYY-MM-DD>/*.html.gz`):
   - `sides_overall.html.gz`    : Public (`overall`) Side/ML % & pick counts + lines + `contest_uuid`
   - `sides_top10pct.html.gz`   : Top 10% Leaderboard (`top10pct`) Side/ML % & pick counts
   - `sides_expert.html.gz`     : Covers Experts (`expert`) Side/ML % & pick counts3
   - `totals_overall.html.gz`   : Public (`overall`) Over/Under % & pick counts + total line
   - `totals_top10pct.html.gz`  : Top 10% Leaderboard (`top10pct`) Over/Under % & pick counts
   - `totals_expert.html.gz`    : Covers Experts (`expert`) Over/Under % & pick counts
   - `matchups_board.html.gz`   : Main `/sports/<lg>/matchups?selectedDate=<date>` cards (`covers_id`,
                                  `covers_matchup_url`, confirmed kickoff, pregame/closing lines, final scores)
   - Plus Top 10% / Money Leaders leaderboard snapshots in:
     `data_lake/covers/raw_html/pickleaders/<run_date>/<league>_leaders_p1.html.gz`
   * Cache-first: if `.html.gz` already exists on disk (>400 bytes), reads locally with 0 HTTP requests
     unless `--refetch` is passed. Ready to `tar` up by year/season at any time.

2. Structured Parsed Data Lake (`data_lake/covers/parsed_history/<YYYY>/<league>_<YYYY-MM-DD>.jsonl`):
   - Every game found on Covers (matched or unmatched to `sports.data`) with all Overall, Top 10%,
     Expert, and Matchup card fields merged into one clean JSONL record per game.

3. PostgreSQL `sports.data` (STRICTLY UPDATE-ONLY on Lightsail `5432` + Mac Studio Tunnel `15432`):
   - Updates `covers_id`, `covers_contest_id`, `covers_matchup_url`,
     `tickets_covers`, `tickets_covers_t`, `tickets_covers_ml`,
     `top10_covers`, `top10_covers_t`, `top10_covers_ml`,
     `picks_covers`, `picks_covers_t`, `picks_covers_ml`,
     `top10_picks_covers`, `top10_picks_covers_t`, `top10_picks_covers_ml`,
     plus `COALESCE` fallback for missing team logos and `close_*_pk` lines.
   - Resolves city-only Over/Under rows via `contest_uuid` cross-linking + `covers_abbr` / city lookup.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import psycopg2
import requests
from bs4 import BeautifulSoup

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

import update_covers as uc  # noqa: E402

SPORT_TO_COVERS_LEAGUE: Dict[str, str] = {
    "NHL": "nhl",
    "NBA": "nba",
    "CBB": "ncaab",
    "NFL": "nfl",
    "CFB": "ncaaf",
    "MLB": "mlb",
    "WNBA": "wnba",
    "CFL": "cfl",
}

COVERS_LEAGUE_TO_CANON_SPORT: Dict[str, str] = {v: k for k, v in SPORT_TO_COVERS_LEAGUE.items()}

# Pro-sport city / Covers abbreviation -> canonical Betsy board nickname fallback
# (Fixes `topoverunderconsensus` where Covers omits the mascot in `<a title="Philadelphia">Phi</a>`)
PRO_CITY_ABBR_FALLBACK: Dict[Tuple[str, str], str] = {
    # NBA
    ("NBA", "ATL"): "Hawks", ("NBA", "ATLANTA"): "Hawks",
    ("NBA", "BOS"): "Celtics", ("NBA", "BOSTON"): "Celtics",
    ("NBA", "BK"): "Nets", ("NBA", "BKN"): "Nets", ("NBA", "BROOKLYN"): "Nets",
    ("NBA", "CHA"): "Hornets", ("NBA", "CHARLOTTE"): "Hornets",
    ("NBA", "CHI"): "Bulls", ("NBA", "CHICAGO"): "Bulls",
    ("NBA", "CLE"): "Cavaliers", ("NBA", "CLEVELAND"): "Cavaliers",
    ("NBA", "DAL"): "Mavericks", ("NBA", "DALLAS"): "Mavericks",
    ("NBA", "DEN"): "Nuggets", ("NBA", "DENVER"): "Nuggets",
    ("NBA", "DET"): "Pistons", ("NBA", "DETROIT"): "Pistons",
    ("NBA", "GS"): "Warriors", ("NBA", "GSW"): "Warriors", ("NBA", "GOLDEN STATE"): "Warriors",
    ("NBA", "HOU"): "Rockets", ("NBA", "HOUSTON"): "Rockets",
    ("NBA", "IND"): "Pacers", ("NBA", "INDIANA"): "Pacers",
    ("NBA", "LAC"): "Clippers", ("NBA", "L.A. CLIPPERS"): "Clippers", ("NBA", "LA CLIPPERS"): "Clippers",
    ("NBA", "LAL"): "Lakers", ("NBA", "L.A. LAKERS"): "Lakers", ("NBA", "LA LAKERS"): "Lakers",
    ("NBA", "MEM"): "Grizzlies", ("NBA", "MEMPHIS"): "Grizzlies",
    ("NBA", "MIA"): "Heat", ("NBA", "MIAMI"): "Heat",
    ("NBA", "MIL"): "Bucks", ("NBA", "MILWAUKEE"): "Bucks",
    ("NBA", "MIN"): "Timberwolves", ("NBA", "MINNESOTA"): "Timberwolves",
    ("NBA", "NO"): "Pelicans", ("NBA", "NOP"): "Pelicans", ("NBA", "NEW ORLEANS"): "Pelicans",
    ("NBA", "NY"): "Knicks", ("NBA", "NYK"): "Knicks", ("NBA", "NEW YORK"): "Knicks",
    ("NBA", "OKC"): "Thunder", ("NBA", "OKLAHOMA CITY"): "Thunder",
    ("NBA", "ORL"): "Magic", ("NBA", "ORLANDO"): "Magic",
    ("NBA", "PHI"): "76ers", ("NBA", "PHILADELPHIA"): "76ers",
    ("NBA", "PHO"): "Suns", ("NBA", "PHX"): "Suns", ("NBA", "PHOENIX"): "Suns",
    ("NBA", "POR"): "Trail Blazers", ("NBA", "PORTLAND"): "Trail Blazers",
    ("NBA", "SAC"): "Kings", ("NBA", "SACRAMENTO"): "Kings",
    ("NBA", "SA"): "Spurs", ("NBA", "SAS"): "Spurs", ("NBA", "SAN ANTONIO"): "Spurs",
    ("NBA", "TOR"): "Raptors", ("NBA", "TORONTO"): "Raptors",
    ("NBA", "UTA"): "Jazz", ("NBA", "UTAH"): "Jazz",
    ("NBA", "WAS"): "Wizards", ("NBA", "WASHINGTON"): "Wizards",
    # NFL
    ("NFL", "ARI"): "Cardinals", ("NFL", "ARIZONA"): "Cardinals",
    ("NFL", "ATL"): "Falcons", ("NFL", "ATLANTA"): "Falcons",
    ("NFL", "BAL"): "Ravens", ("NFL", "BALTIMORE"): "Ravens",
    ("NFL", "BUF"): "Bills", ("NFL", "BUFFALO"): "Bills",
    ("NFL", "CAR"): "Panthers", ("NFL", "CAROLINA"): "Panthers",
    ("NFL", "CHI"): "Bears", ("NFL", "CHICAGO"): "Bears",
    ("NFL", "CIN"): "Bengals", ("NFL", "CINCINNATI"): "Bengals",
    ("NFL", "CLE"): "Browns", ("NFL", "CLEVELAND"): "Browns",
    ("NFL", "DAL"): "Cowboys", ("NFL", "DALLAS"): "Cowboys",
    ("NFL", "DEN"): "Broncos", ("NFL", "DENVER"): "Broncos",
    ("NFL", "DET"): "Lions", ("NFL", "DETROIT"): "Lions",
    ("NFL", "GB"): "Packers", ("NFL", "GREEN BAY"): "Packers",
    ("NFL", "HOU"): "Texans", ("NFL", "HOUSTON"): "Texans",
    ("NFL", "IND"): "Colts", ("NFL", "INDIANAPOLIS"): "Colts",
    ("NFL", "JAC"): "Jaguars", ("NFL", "JAX"): "Jaguars", ("NFL", "JACKSONVILLE"): "Jaguars",
    ("NFL", "KC"): "Chiefs", ("NFL", "KANSAS CITY"): "Chiefs",
    ("NFL", "LV"): "Raiders", ("NFL", "LAS VEGAS"): "Raiders", ("NFL", "OAK"): "Raiders",
    ("NFL", "LAC"): "Chargers", ("NFL", "L.A. CHARGERS"): "Chargers", ("NFL", "SD"): "Chargers",
    ("NFL", "LAR"): "Rams", ("NFL", "LA"): "Rams", ("NFL", "L.A. RAMS"): "Rams",
    ("NFL", "MIA"): "Dolphins", ("NFL", "MIAMI"): "Dolphins",
    ("NFL", "MIN"): "Vikings", ("NFL", "MINNESOTA"): "Vikings",
    ("NFL", "NE"): "Patriots", ("NFL", "NEW ENGLAND"): "Patriots",
    ("NFL", "NO"): "Saints", ("NFL", "NEW ORLEANS"): "Saints",
    ("NFL", "NYG"): "Giants", ("NFL", "N.Y. GIANTS"): "Giants",
    ("NFL", "NYJ"): "Jets", ("NFL", "N.Y. JETS"): "Jets",
    ("NFL", "PHI"): "Eagles", ("NFL", "PHILADELPHIA"): "Eagles",
    ("NFL", "PIT"): "Steelers", ("NFL", "PITTSBURGH"): "Steelers",
    ("NFL", "SEA"): "Seahawks", ("NFL", "SEATTLE"): "Seahawks",
    ("NFL", "SF"): "49ers", ("NFL", "SAN FRANCISCO"): "49ers",
    ("NFL", "TB"): "Buccaneers", ("NFL", "TAMPA BAY"): "Buccaneers",
    ("NFL", "TEN"): "Titans", ("NFL", "TENNESSEE"): "Titans",
    ("NFL", "WAS"): "Commanders", ("NFL", "WASHINGTON"): "Commanders",
    # WNBA
    ("WNBA", "ATL"): "Dream", ("WNBA", "CHI"): "Sky", ("WNBA", "CON"): "Sun",
    ("WNBA", "DAL"): "Wings", ("WNBA", "GS"): "Valkyries", ("WNBA", "GSV"): "Valkyries",
    ("WNBA", "IND"): "Fever", ("WNBA", "LV"): "Aces", ("WNBA", "LVA"): "Aces",
    ("WNBA", "LA"): "Sparks", ("WNBA", "LAS"): "Sparks", ("WNBA", "MIN"): "Lynx",
    ("WNBA", "NY"): "Liberty", ("WNBA", "NYL"): "Liberty", ("WNBA", "PHO"): "Mercury",
    ("WNBA", "PHX"): "Mercury", ("WNBA", "SEA"): "Storm", ("WNBA", "WAS"): "Mystics",
    # CFL
    ("CFL", "BC"): "BC Lions", ("CFL", "CGY"): "Calgary Stampeders", ("CFL", "EDM"): "Edmonton Elks",
    ("CFL", "HAM"): "Hamilton Tiger-Cats", ("CFL", "MTL"): "Montreal Alouettes", ("CFL", "OTT"): "Ottawa Redblacks",
    ("CFL", "SSK"): "Saskatchewan Roughriders", ("CFL", "TOR"): "Toronto Argonauts", ("CFL", "WPG"): "Winnipeg Blue Bombers",
}

LAKE_DIR = REPO_DIR / "data_lake" / "covers"
RAW_HTML_DIR = LAKE_DIR / "raw_html"
PARSED_DIR = LAKE_DIR / "parsed_history"
CHECKPOINT_PATH = LAKE_DIR / "backfill_v2_checkpoint.json"


class ThrottleAbortError(RuntimeError):
    """Raised when Covers throttles us repeatedly so we checkpoint and stop politely."""


class PoliteFetcher:
    def __init__(self, sleep_min: float = 1.0, sleep_max: float = 1.8, max_throttles: int = 3, refetch: bool = False):
        self.sleep_min = max(0.2, float(sleep_min))
        self.sleep_max = max(self.sleep_min, float(sleep_max))
        self.max_throttles = max(1, int(max_throttles))
        self.refetch = refetch
        self.session = requests.Session()
        self.session.headers.update(uc.HEADERS)
        self.http_requests_made = 0
        self.cache_hits = 0
        self.consecutive_throttles = 0

    def _polite_sleep(self) -> None:
        pause = random.uniform(self.sleep_min, self.sleep_max)
        if self.http_requests_made > 0 and self.http_requests_made % 15 == 0:
            pause += random.uniform(2.5, 4.5)
        time.sleep(pause)

    def fetch_and_archive_gz(self, url: str, gz_path: Path, allow_404: bool = True) -> Optional[str]:
        if not self.refetch and gz_path.is_file() and gz_path.stat().st_size > 400:
            try:
                html = gzip.decompress(gz_path.read_bytes()).decode("utf-8", errors="replace")
                if html and len(html) > 500:
                    self.cache_hits += 1
                    return html
            except Exception:
                pass

        for attempt in range(3):
            try:
                resp = self.session.get(url, timeout=25)
                self.http_requests_made += 1

                if resp.status_code in (429, 403, 503):
                    self.consecutive_throttles += 1
                    wait = (15.0 * (2 ** attempt)) + random.uniform(2.0, 6.0)
                    print(
                        f"[backfill_covers] ⚠️ HTTP {resp.status_code} (throttle #{self.consecutive_throttles}/{self.max_throttles}) "
                        f"on {url} — cooling down {wait:.1f}s...",
                        flush=True,
                    )
                    if self.consecutive_throttles >= self.max_throttles:
                        raise ThrottleAbortError(
                            f"Stopping politely after {self.consecutive_throttles} consecutive HTTP {resp.status_code} responses."
                        )
                    time.sleep(wait)
                    continue

                if resp.status_code == 404 and allow_404:
                    self.consecutive_throttles = 0
                    self._polite_sleep()
                    return None

                if resp.status_code >= 500:
                    wait = (attempt + 1) * 5.0
                    print(f"[backfill_covers] HTTP {resp.status_code} on {url}, retrying in {wait:.1f}s...", flush=True)
                    time.sleep(wait)
                    continue

                if resp.status_code != 200:
                    self._polite_sleep()
                    return None

                html = resp.text or ""
                lower_head = html[:4000].lower()
                if "just a moment..." in lower_head or "cf-browser-verification" in lower_head or "verify you are human" in lower_head:
                    self.consecutive_throttles += 1
                    raise ThrottleAbortError("Anti-bot / challenge page detected — stopping immediately per safety rules.")

                self.consecutive_throttles = 0
                gz_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_gz = gz_path.with_suffix(".gz.tmp")
                with gzip.open(tmp_gz, "wb", compresslevel=6) as f_out:
                    f_out.write(html.encode("utf-8", errors="replace"))
                tmp_gz.replace(gz_path)

                self._polite_sleep()
                return html
            except ThrottleAbortError:
                raise
            except Exception as exc:
                wait = (attempt + 1) * 4.0
                print(f"[backfill_covers] Network error ({attempt+1}/3) on {url}: {exc}", flush=True)
                time.sleep(wait)
        return None


def _connect_db(host: str, port: int, dbname: str = "sports", user: str = "postgres"):
    conn = psycopg2.connect(host=host, port=port, dbname=dbname, user=user, connect_timeout=5)
    conn.autocommit = False
    return conn


def _load_checkpoint() -> Set[str]:
    if not CHECKPOINT_PATH.is_file():
        return set()
    try:
        data = json.loads(CHECKPOINT_PATH.read_text())
        if isinstance(data, dict) and isinstance(data.get("done"), list):
            return set(str(x) for x in data["done"])
    except Exception:
        pass
    return set()


def _save_checkpoint(done: Set[str]) -> None:
    try:
        CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CHECKPOINT_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"updated_at": dt.datetime.now().isoformat(), "done": sorted(done)}))
        tmp.replace(CHECKPOINT_PATH)
    except Exception as exc:
        print(f"[backfill_covers] Warning saving checkpoint: {exc}", flush=True)


def _load_abbr_map(conn) -> Dict[Tuple[str, str], str]:
    out = dict(PRO_CITY_ABBR_FALLBACK)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT UPPER(sport), UPPER(covers_abbr), team_name FROM sports.team_logos WHERE covers_abbr IS NOT NULL")
            for sp, abbr, tname in cur.fetchall():
                if sp and abbr and tname:
                    out.setdefault((sp.strip(), abbr.strip()), tname.strip())
    except Exception:
        conn.rollback()
    return out


def _parse_consensus_date_cell_local(
    date_text: str,
    ref_year: int,
    ref_date: Optional[dt.date] = None,
) -> Optional[dt.datetime]:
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


def _parse_html_consensus_rows(
    html: Optional[str],
    expected_sport: str,
    is_totals: bool,
    ref_year: int,
    ref_date: dt.date,
) -> List[Dict[str, Any]]:
    if not html:
        return []
    rows_out: List[Dict[str, Any]] = []
    soup = BeautifulSoup(html, "html.parser")
    trs = soup.select(".covers-CoversConsensus-consensusTableContainer table tr")
    for tr in trs[1:]:
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue

        lg_el = tds[0].select_one(".covers-CoversConsensus-table--league")
        lg_txt = (lg_el.get_text(strip=True) if lg_el else "").lower()
        sport = COVERS_LEAGUE_TO_CANON_SPORT.get(lg_txt) or uc.COVERS_LEAGUE_TO_SPORT.get(lg_txt) or expected_sport

        tb1 = tds[0].select_one(".covers-CoversConsensus-table--teamBlock")
        tb2 = tds[0].select_one(".covers-CoversConsensus-table--teamBlock2")
        if not tb1 or not tb2:
            continue

        a1, a2 = tb1.find("a"), tb2.find("a")
        img1, img2 = tb1.find("img"), tb2.find("img")
        away_title = (a1.get("title") if a1 else "") or (a1.get_text(strip=True) if a1 else "")
        home_title = (a2.get("title") if a2 else "") or (a2.get_text(strip=True) if a2 else "")
        away_short = a1.get_text(strip=True) if a1 else ""
        home_short = a2.get_text(strip=True) if a2 else ""
        away_alt = re.sub(r"\s+Picks$", "", (img1.get("alt") or "").strip(), flags=re.IGNORECASE) if img1 else ""
        home_alt = re.sub(r"\s+Picks$", "", (img2.get("alt") or "").strip(), flags=re.IGNORECASE) if img2 else ""

        dt_val = _parse_consensus_date_cell_local(
            tds[1].get_text(" ", strip=True),
            ref_year=ref_year,
            ref_date=ref_date,
        )
        if not dt_val:
            continue

        pct_lines = [s.strip() for s in tds[2].get_text("\n", strip=True).splitlines() if s.strip()]
        line_col_txt = tds[3].get_text(" ", strip=True)
        pick_lines = [s.strip() for s in tds[4].get_text("\n", strip=True).splitlines() if s.strip()]
        nums_pct = [int(m.group(1)) for line in pct_lines for m in [re.search(r"(\d+)\s*%", line)] if m]
        nums_picks = [int(m.group(1)) for line in pick_lines for m in [re.search(r"(\d+)", line)] if m]
        if len(nums_pct) < 2:
            continue

        total_picks = sum(nums_picks[:2]) if len(nums_picks) >= 2 else (nums_picks[0] if nums_picks else 0)
        if is_totals:
            joined_pct = " | ".join(pct_lines).lower()
            over_idx = joined_pct.find("over")
            under_idx = joined_pct.find("under")
            if under_idx != -1 and (over_idx == -1 or under_idx < over_idx):
                over_pct = nums_pct[1]
            else:
                over_pct = nums_pct[0]
            away_pct = None
        else:
            away_pct = nums_pct[0]
            over_pct = None

        contest_uuid = None
        if len(tds) >= 6:
            det_a = tds[5].find("a", href=True)
            if det_a:
                m_uuid = re.search(r"matchupconsensusdetails/([0-9a-fA-F\-]{20,})", det_a["href"])
                if m_uuid:
                    contest_uuid = m_uuid.group(1).lower()

        rows_out.append({
            "sport": sport,
            "date": dt_val,
            "away_title": away_title.strip(),
            "home_title": home_title.strip(),
            "away_short": away_short.strip(),
            "home_short": home_short.strip(),
            "away_alt": away_alt.strip(),
            "home_alt": home_alt.strip(),
            "away_pct": away_pct,
            "over_pct": over_pct,
            "total_picks": total_picks,
            "line_col": line_col_txt,
            "contest_uuid": contest_uuid,
        })
    return rows_out


def _parse_matchups_board_html(html: Optional[str], sport: str, target_date: dt.date) -> List[Dict[str, Any]]:
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select("article.gamebox")
    parsed_cards: List[Dict[str, Any]] = []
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

        anchors = card.select("a.gamebox-team-anchor")
        away_slug = anchors[0].get("href", "").split("/")[-1] if len(anchors) >= 1 else ""
        home_slug = anchors[1].get("href", "").split("/")[-1] if len(anchors) >= 2 else ""
        away_img = anchors[0].select_one("img.team-logo-box, img") if len(anchors) >= 1 else None
        home_img = anchors[1].select_one("img.team-logo-box, img") if len(anchors) >= 2 else None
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

        pregame_odds = uc.parse_covers_pregame_card_odds(card, sport)
        game_dt, time_confirmed = uc.parse_covers_pregame_datetime(card, target_date)
        live_info = uc.parse_covers_live_telemetry(card)

        parsed_cards.append({
            "covers_id": covers_id,
            "covers_matchup_url": covers_matchup_url,
            "raw_away": raw_away,
            "raw_home": raw_home,
            "away_nickname": card.get("data-away-team-nickname", "") or "",
            "home_nickname": card.get("data-home-team-nickname", "") or "",
            "away_short": (away_abbr or "").strip(),
            "home_short": (home_abbr or "").strip(),
            "away_slug": away_slug,
            "home_slug": home_slug,
            "is_neutral": is_neutral_card,
            "game_dt": game_dt,
            "time_confirmed": bool(time_confirmed),
            "home_spread_line": pregame_odds.get("home_spread_line"),
            "home_ml_line": pregame_odds.get("home_ml_line"),
            "total_line": pregame_odds.get("total_line"),
            "card_away_consensus_pct": pregame_odds.get("away_consensus_pct"),
            "away_score": live_info.get("away_score"),
            "home_score": live_info.get("home_score"),
            "away_reg_score": live_info.get("away_reg_score"),
            "home_reg_score": live_info.get("home_reg_score"),
            "is_overtime": live_info.get("is_overtime"),
            "status": live_info.get("status"),
        })
    return parsed_cards


def _resolve_team_with_city_fallback(
    resolver: uc.CoversTeamResolver,
    abbr_map: Dict[Tuple[str, str], str],
    sport: str,
    raw_title: str,
    nickname: str = "",
    shortname: str = "",
    slug: str = "",
) -> str:
    sp = sport.upper()
    # 1. Exact canonical pro-sport lookup first so Sides, Totals (city-only), Top10%, and Matchups all share 1 canonical name
    for cand in (shortname, raw_title):
        key = (sp, (cand or "").strip().upper())
        if key in PRO_CITY_ABBR_FALLBACK:
            return PRO_CITY_ABBR_FALLBACK[key]

    res = resolver.resolve(sp, raw_title, nickname=nickname, shortname=shortname, slug=slug)
    if sp == "NHL" and res:
        res = uc.normalize_nhl_team(res) or res
    elif sp == "MLB" and res:
        res = uc.normalize_mlb_team(res) or res

    for cand in (shortname, raw_title):
        key = (sp, (cand or "").strip().upper())
        if key in abbr_map and (not res or res.strip().upper() == (raw_title or "").strip().upper()):
            return abbr_map[key]
    return res or raw_title


def _find_game_across_sport_aliases(
    cur,
    resolver: uc.CoversTeamResolver,
    sport: str,
    game_date: dt.date,
    away_team: str,
    home_team: str,
    covers_id: Optional[str] = None,
    raw_away: str = "",
    raw_home: str = "",
) -> Tuple[Optional[Dict[str, Any]], bool]:
    # Primary lookup
    existing, inv = uc.find_existing_game_in_db(
        cur,
        resolver,
        sport=sport,
        game_date=game_date,
        away_team=away_team,
        home_team=home_team,
        covers_id=covers_id,
        raw_away=raw_away,
        raw_home=raw_home,
        allow_agy_name_match=False,
    )
    if existing:
        return existing, inv

    # Secondary lookup for CFL (`XFB` or `CFL - ...`) or prefixed sports (`CFB - ...`, `STANLEY CUP FINAL - ...`)
    extra_sports: List[str] = []
    if sport == "CFL":
        extra_sports = ["XFB"]
    for alt_sp in extra_sports:
        existing, inv = uc.find_existing_game_in_db(
            cur,
            resolver,
            sport=alt_sp,
            game_date=game_date,
            away_team=away_team,
            home_team=home_team,
            covers_id=covers_id,
            raw_away=raw_away,
            raw_home=raw_home,
            allow_agy_name_match=False,
        )
        if existing:
            return existing, inv
    return None, False


def _merge_and_write_lake_jsonl(
    date_iso: str,
    league: str,
    sport: str,
    consensus_sets: Dict[str, List[Dict[str, Any]]],
    matchup_cards: List[Dict[str, Any]],
    resolver: uc.CoversTeamResolver,
    abbr_map: Dict[Tuple[str, str], str],
) -> List[Dict[str, Any]]:
    """
    Unites all 6 consensus tables (`sides_overall`, `sides_top10pct`, `sides_expert`,
    `totals_overall`, `totals_top10pct`, `totals_expert`) + `matchups_board` into
    clean per-game records, saving to `data_lake/covers/parsed_history/<YYYY>/<lg>_<date>.jsonl`.
    """
    by_key: Dict[str, Dict[str, Any]] = {}
    uuid_to_key: Dict[str, str] = {}

    def _make_pair_key(a_res: str, h_res: str) -> str:
        pair = sorted([(a_res or "").strip().upper(), (h_res or "").strip().upper()])
        return f"{sport}|{date_iso}|{pair[0]}|{pair[1]}"

    # 1. Seed from Matchup Board cards first (richest team metadata + covers_id + lines + scores)
    for c in matchup_cards:
        a_res = _resolve_team_with_city_fallback(
            resolver, abbr_map, sport, c["raw_away"],
            nickname=c["away_nickname"], shortname=c["away_short"], slug=c["away_slug"]
        )
        h_res = _resolve_team_with_city_fallback(
            resolver, abbr_map, sport, c["raw_home"],
            nickname=c["home_nickname"], shortname=c["home_short"], slug=c["home_slug"]
        )
        pk = _make_pair_key(a_res, h_res)
        rec = by_key.setdefault(pk, {
            "date": date_iso,
            "game_dt": c["game_dt"].isoformat() if c.get("game_dt") else None,
            "time_confirmed": c["time_confirmed"],
            "sport": sport,
            "league": league,
            "covers_id": c["covers_id"],
            "covers_matchup_url": c["covers_matchup_url"],
            "contest_uuid": None,
            "away_raw": c["raw_away"],
            "home_raw": c["raw_home"],
            "away_short": c["away_short"],
            "home_short": c["home_short"],
            "away_resolved": a_res,
            "home_resolved": h_res,
            "home_spread_line": c["home_spread_line"],
            "home_ml_line": c["home_ml_line"],
            "total_line": c["total_line"],
            "away_score": c["away_score"],
            "home_score": c["home_score"],
            "away_reg_score": c.get("away_reg_score"),
            "home_reg_score": c.get("home_reg_score"),
            "is_overtime": c["is_overtime"],
            "status": c["status"],
            "tickets_covers": None,
            "picks_covers": None,
            "tickets_covers_ml": None,
            "picks_covers_ml": None,
            "tickets_covers_t": None,
            "picks_covers_t": None,
            "top10_covers": None,
            "top10_picks_covers": None,
            "top10_covers_ml": None,
            "top10_picks_covers_ml": None,
            "top10_covers_t": None,
            "top10_picks_covers_t": None,
            "expert_covers_side": None,
            "expert_picks_side": None,
            "expert_covers_t": None,
            "expert_picks_t": None,
        })
        if c.get("card_away_consensus_pct") is not None:
            if sport in ("NHL", "MLB"):
                rec["tickets_covers_ml"] = c["card_away_consensus_pct"]
            else:
                rec["tickets_covers"] = c["card_away_consensus_pct"]

    # 2. Merge Sides Consensus (`sides_overall`, `sides_top10pct`, `sides_expert`) then Totals Consensus
    ordered_tables = [
        ("sides_overall", False, "overall"),
        ("sides_top10pct", False, "top10"),
        ("sides_expert", False, "expert"),
        ("totals_overall", True, "overall"),
        ("totals_top10pct", True, "top10"),
        ("totals_expert", True, "expert"),
    ]
    is_ml_sport = sport in ("NHL", "MLB")

    for tbl_name, is_totals, tier in ordered_tables:
        for item in consensus_sets.get(tbl_name, []):
            cuuid = item.get("contest_uuid")
            a_nick = item["away_alt"].split()[-1] if item.get("away_alt") else ""
            h_nick = item["home_alt"].split()[-1] if item.get("home_alt") else ""
            a_res = _resolve_team_with_city_fallback(
                resolver, abbr_map, sport, item["away_title"],
                nickname=a_nick, shortname=item["away_short"], slug=item["away_alt"].replace(" ", "-")
            )
            h_res = _resolve_team_with_city_fallback(
                resolver, abbr_map, sport, item["home_title"],
                nickname=h_nick, shortname=item["home_short"], slug=item["home_alt"].replace(" ", "-")
            )

            pk = (uuid_to_key.get(cuuid) if cuuid else None) or _make_pair_key(a_res, h_res)
            rec = by_key.get(pk)
            if rec is None:
                rec = {
                    "date": date_iso,
                    "game_dt": item["date"].isoformat() if item.get("date") else None,
                    "time_confirmed": bool(item.get("date") and item["date"].time() != dt.time(0, 0)),
                    "sport": sport,
                    "league": league,
                    "covers_id": None,
                    "covers_matchup_url": None,
                    "contest_uuid": cuuid,
                    "away_raw": item["away_title"],
                    "home_raw": item["home_title"],
                    "away_short": item["away_short"],
                    "home_short": item["home_short"],
                    "away_resolved": a_res,
                    "home_resolved": h_res,
                    "home_spread_line": None,
                    "home_ml_line": None,
                    "total_line": None,
                    "away_score": None,
                    "home_score": None,
                    "away_reg_score": None,
                    "home_reg_score": None,
                    "is_overtime": None,
                    "status": None,
                    "tickets_covers": None,
                    "picks_covers": None,
                    "tickets_covers_ml": None,
                    "picks_covers_ml": None,
                    "tickets_covers_t": None,
                    "picks_covers_t": None,
                    "top10_covers": None,
                    "top10_picks_covers": None,
                    "top10_covers_ml": None,
                    "top10_picks_covers_ml": None,
                    "top10_covers_t": None,
                    "top10_picks_covers_t": None,
                    "expert_covers_side": None,
                    "expert_picks_side": None,
                    "expert_covers_t": None,
                    "expert_picks_t": None,
                }
                by_key[pk] = rec

            if cuuid:
                rec["contest_uuid"] = rec.get("contest_uuid") or cuuid
                uuid_to_key[cuuid] = pk

            # Check if item away/home is inverted relative to `rec`
            rec_a_up = (rec.get("away_resolved") or "").strip().upper()
            rec_h_up = (rec.get("home_resolved") or "").strip().upper()
            inv_to_rec = bool(a_res and h_res and a_res.strip().upper() == rec_h_up and h_res.strip().upper() == rec_a_up)

            if is_totals:
                ov_pct = item["over_pct"]
                p_cnt = item["total_picks"]
                if tier == "overall":
                    rec["tickets_covers_t"] = ov_pct
                    rec["picks_covers_t"] = p_cnt
                elif tier == "top10":
                    rec["top10_covers_t"] = ov_pct
                    rec["top10_picks_covers_t"] = p_cnt
                elif tier == "expert":
                    rec["expert_covers_t"] = ov_pct
                    rec["expert_picks_t"] = p_cnt
            else:
                aw_pct = item["away_pct"]
                if aw_pct is not None and inv_to_rec:
                    aw_pct = 100 - int(aw_pct)
                p_cnt = item["total_picks"]
                if tier == "overall":
                    if is_ml_sport:
                        rec["tickets_covers_ml"] = aw_pct
                        rec["picks_covers_ml"] = p_cnt
                    else:
                        rec["tickets_covers"] = aw_pct
                        rec["picks_covers"] = p_cnt
                elif tier == "top10":
                    if is_ml_sport:
                        rec["top10_covers_ml"] = aw_pct
                        rec["top10_picks_covers_ml"] = p_cnt
                    else:
                        rec["top10_covers"] = aw_pct
                        rec["top10_picks_covers"] = p_cnt
                elif tier == "expert":
                    rec["expert_covers_side"] = aw_pct
                    rec["expert_picks_side"] = p_cnt

    records = list(by_key.values())
    if records:
        year_str = date_iso[:4]
        out_path = PARSED_DIR / year_str / f"{league}_{date_iso}.jsonl"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = out_path.with_suffix(".jsonl.tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        tmp_path.replace(out_path)
    return records


def _apply_merged_records_to_db(
    conn,
    resolver: uc.CoversTeamResolver,
    sport: str,
    target_date: dt.date,
    records: List[Dict[str, Any]],
) -> int:
    """
    Strictly UPDATE-only into `sports.data` for all matched records.
    """
    if not records:
        return 0
    updated = 0
    with conn.cursor() as cur:
        for rec in records:
            existing, is_inv = _find_game_across_sport_aliases(
                cur,
                resolver,
                sport=sport,
                game_date=target_date,
                away_team=rec["away_resolved"],
                home_team=rec["home_resolved"],
                covers_id=rec.get("covers_id"),
                raw_away=rec.get("away_raw") or "",
                raw_home=rec.get("home_raw") or "",
            )
            if not existing:
                continue

            gid = existing["id"]

            def _orient_side(pct_val: Optional[int]) -> Optional[int]:
                if pct_val is None:
                    return None
                return (100 - int(pct_val)) if is_inv else int(pct_val)

            t_sp = _orient_side(rec.get("tickets_covers"))
            t_ml = _orient_side(rec.get("tickets_covers_ml"))
            t_tot = rec.get("tickets_covers_t")
            top_sp = _orient_side(rec.get("top10_covers"))
            top_ml = _orient_side(rec.get("top10_covers_ml"))
            top_tot = rec.get("top10_covers_t")

            sp_line = rec.get("home_spread_line")
            if sp_line is not None and is_inv:
                sp_line = -float(sp_line)
            ml_line = rec.get("home_ml_line")
            if ml_line is not None and is_inv:
                ml_line = -float(ml_line) if abs(float(ml_line)) <= 105 else None

            a_sc = rec.get("away_score")
            h_sc = rec.get("home_score")
            if is_inv and a_sc is not None and h_sc is not None:
                a_sc, h_sc = h_sc, a_sc

            a_reg = rec.get("away_reg_score")
            h_reg = rec.get("home_reg_score")
            if is_inv and a_reg is not None and h_reg is not None:
                a_reg, h_reg = h_reg, a_reg

            ot_flag = rec.get("is_overtime")
            is_fin_card = rec.get("status") == "finished" and a_sc is not None and h_sc is not None

            cur.execute(
                """
                UPDATE sports.data
                SET covers_id = COALESCE(%s, covers_id),
                    covers_contest_id = COALESCE(%s, covers_contest_id),
                    covers_matchup_url = COALESCE(%s, covers_matchup_url),
                    tickets_covers = COALESCE(%s, tickets_covers),
                    tickets_covers_t = COALESCE(%s, tickets_covers_t),
                    tickets_covers_ml = COALESCE(%s, tickets_covers_ml),
                    top10_covers = COALESCE(%s, top10_covers),
                    top10_covers_t = COALESCE(%s, top10_covers_t),
                    top10_covers_ml = COALESCE(%s, top10_covers_ml),
                    picks_covers = COALESCE(%s, picks_covers),
                    picks_covers_t = COALESCE(%s, picks_covers_t),
                    picks_covers_ml = COALESCE(%s, picks_covers_ml),
                    top10_picks_covers = COALESCE(%s, top10_picks_covers),
                    top10_picks_covers_t = COALESCE(%s, top10_picks_covers_t),
                    top10_picks_covers_ml = COALESCE(%s, top10_picks_covers_ml),
                    close_spread_pk = COALESCE(close_spread_pk, %s),
                    close_total_pk = COALESCE(close_total_pk, %s),
                    close_ml_pk = COALESCE(close_ml_pk, %s),
                    is_overtime = CASE
                        WHEN %s IS TRUE THEN TRUE
                        WHEN %s IS FALSE THEN COALESCE(NULLIF(is_overtime, FALSE), FALSE)
                        ELSE is_overtime
                    END,
                    away_reg_score = COALESCE(%s, away_reg_score),
                    home_reg_score = COALESCE(%s, home_reg_score),
                    away_score = COALESCE(away_score, %s),
                    home_score = COALESCE(home_score, %s),
                    is_final = CASE WHEN %s THEN TRUE ELSE is_final END,
                    status = CASE WHEN %s AND (status IS NULL OR status IN ('upcoming', 'notstarted')) THEN 'finished' ELSE status END,
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (
                    rec.get("covers_id"),
                    rec.get("contest_uuid"),
                    rec.get("covers_matchup_url"),
                    t_sp,
                    t_tot,
                    t_ml,
                    top_sp,
                    top_tot,
                    top_ml,
                    rec.get("picks_covers"),
                    rec.get("picks_covers_t"),
                    rec.get("picks_covers_ml"),
                    rec.get("top10_picks_covers"),
                    rec.get("top10_picks_covers_t"),
                    rec.get("top10_picks_covers_ml"),
                    sp_line,
                    rec.get("total_line"),
                    ml_line,
                    ot_flag,
                    ot_flag,
                    a_reg,
                    h_reg,
                    a_sc if is_fin_card else None,
                    h_sc if is_fin_card else None,
                    bool(is_fin_card),
                    bool(is_fin_card),
                    gid,
                ),
            )
            updated += cur.rowcount
    conn.commit()
    return updated


def _snapshot_pickleaders_pages(fetcher: PoliteFetcher, run_date_iso: str) -> None:
    """
    Archives page 1 of the Top 10% / Money Leaders capper leaderboards for each league
    into `data_lake/covers/raw_html/pickleaders/<run_date>/<lg>_leaders_p1.html.gz`.
    """
    for sp, lg in SPORT_TO_COVERS_LEAGUE.items():
        gz_path = RAW_HTML_DIR / "pickleaders" / run_date_iso / f"{lg}_leaders_p1.html.gz"
        url = f"https://contests.covers.com/consensus/pickleaders/{lg}"
        fetcher.fetch_and_archive_gz(url, gz_path, allow_404=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Polite Covers.com HTML.gz spider + JSONL lake + dual-DB backfill.")
    parser.add_argument("--min-date", default="2025-09-01", help="Earliest YYYY-MM-DD date to spider (default: 2025-09-01 current season)")
    parser.add_argument("--max-date", default=None, help="Latest YYYY-MM-DD date to spider (default: today ET)")
    parser.add_argument("--max-tasks", type=int, default=0, help="Optional cap on (date, sport) pairs (0 = unlimited)")
    parser.add_argument("--sleep-min", type=float, default=1.0, help="Minimum polite sleep seconds between HTTP requests")
    parser.add_argument("--sleep-max", type=float, default=1.8, help="Maximum polite sleep seconds between HTTP requests")
    parser.add_argument("--max-throttles", type=int, default=3, help="Stop & save checkpoint after N consecutive 429/403 responses")
    parser.add_argument("--refetch", action="store_true", help="Ignore cached .html.gz files and re-download")
    parser.add_argument("--ignore-checkpoint", action="store_true", help="Re-process even if in v2 checkpoint")
    args = parser.parse_args()

    today_et = dt.datetime.now(uc.NY_TZ).date()
    max_dt = dt.date.fromisoformat(args.max_date) if args.max_date else today_et
    min_dt = dt.date.fromisoformat(args.min_date)

    local_conn = _connect_db("127.0.0.1", 5432)
    tunnel_conn = None
    try:
        tunnel_conn = _connect_db("127.0.0.1", 15432)
        print("[backfill_covers] Connected to BOTH Lightsail DB (5432) and Mac Studio tunnel DB (15432).", flush=True)
    except Exception as exc:
        print(f"[backfill_covers] Connected to Lightsail DB (5432) only (tunnel 15432 unavailable: {exc}).", flush=True)

    local_res_cur = local_conn.cursor()
    local_resolver = uc.CoversTeamResolver(local_res_cur)
    abbr_map = _load_abbr_map(local_conn)

    tunnel_resolver = None
    tunnel_res_cur = None
    if tunnel_conn is not None:
        tunnel_res_cur = tunnel_conn.cursor()
        tunnel_resolver = uc.CoversTeamResolver(tunnel_res_cur)

    # Discover all active (date, canonical_sport) slates in [min_dt .. max_dt] across all 8 Covers sports
    source_conn = tunnel_conn if tunnel_conn is not None else local_conn
    with source_conn.cursor() as cur:
        cur.execute(
            """
            SELECT date::date AS gdate,
                   CASE
                       WHEN UPPER(sport) IN ('CFL', 'XFB') OR UPPER(sport) LIKE 'CFL%%' THEN 'CFL'
                       WHEN UPPER(sport) LIKE 'CFB%%' THEN 'CFB'
                       WHEN UPPER(sport) LIKE 'STANLEY CUP%%' THEN 'NHL'
                       ELSE UPPER(sport)
                   END AS canon_sport,
                   COUNT(*) AS game_cnt
            FROM sports.data
            WHERE date::date BETWEEN %s AND %s
              AND (
                  UPPER(sport) IN ('NHL', 'NBA', 'CBB', 'NFL', 'CFB', 'MLB', 'WNBA', 'CFL', 'XFB')
                  OR UPPER(sport) LIKE 'CFL%%'
                  OR UPPER(sport) LIKE 'CFB%%'
                  OR UPPER(sport) LIKE 'STANLEY CUP%%'
              )
            GROUP BY 1, 2
            ORDER BY 1 DESC, 2 ASC
            """,
            (min_dt, max_dt),
        )
        tasks = cur.fetchall()

    done_set = set() if args.ignore_checkpoint else _load_checkpoint()
    pending = [
        (gdate, sp, cnt)
        for (gdate, sp, cnt) in tasks
        if (f"{gdate.isoformat()}:{sp}" not in done_set) or (gdate >= today_et - dt.timedelta(days=1))
    ]

    fetcher = PoliteFetcher(
        sleep_min=args.sleep_min,
        sleep_max=args.sleep_max,
        max_throttles=args.max_throttles,
        refetch=args.refetch,
    )

    print(
        f"[backfill_covers v2] Window [{min_dt} .. {max_dt}] | Total slates={len(tasks)} | "
        f"Pending={len(pending)} | Sleep={args.sleep_min:.1f}-{args.sleep_max:.1f}s + breather",
        flush=True,
    )

    processed = 0
    total_local_updated = 0
    total_tunnel_updated = 0
    total_lake_games = 0

    try:
        # Archive today's Top 10% / Money Leaders capper leaderboard pages first
        _snapshot_pickleaders_pages(fetcher, today_et.isoformat())

        for gdate, sp, game_cnt in pending:
            if args.max_tasks and processed >= args.max_tasks:
                break

            lg = SPORT_TO_COVERS_LEAGUE.get(sp)
            if not lg:
                continue

            date_iso = gdate.isoformat()
            year_str = date_iso[:4]
            day_gz_dir = RAW_HTML_DIR / year_str / lg / date_iso

            consensus_urls = [
                ("sides_overall", f"https://contests.covers.com/consensus/topconsensus/{lg}/overall/{date_iso}", False),
                ("sides_top10pct", f"https://contests.covers.com/consensus/topconsensus/{lg}/top10pct/{date_iso}", False),
                ("sides_expert", f"https://contests.covers.com/consensus/topconsensus/{lg}/expert/{date_iso}", False),
                ("totals_overall", f"https://contests.covers.com/consensus/topoverunderconsensus/{lg}/overall/{date_iso}", True),
                ("totals_top10pct", f"https://contests.covers.com/consensus/topoverunderconsensus/{lg}/top10pct/{date_iso}", True),
                ("totals_expert", f"https://contests.covers.com/consensus/topoverunderconsensus/{lg}/expert/{date_iso}", True),
            ]

            consensus_sets: Dict[str, List[Dict[str, Any]]] = {}
            for key_name, url, is_tot in consensus_urls:
                html = fetcher.fetch_and_archive_gz(url, day_gz_dir / f"{key_name}.html.gz")
                consensus_sets[key_name] = _parse_html_consensus_rows(
                    html,
                    expected_sport=sp,
                    is_totals=is_tot,
                    ref_year=gdate.year,
                    ref_date=gdate,
                )

            matchups_url = f"https://www.covers.com/sports/{lg}/matchups?selectedDate={date_iso}"
            matchups_html = fetcher.fetch_and_archive_gz(matchups_url, day_gz_dir / "matchups_board.html.gz")
            matchup_cards = _parse_matchups_board_html(matchups_html, sp, gdate)

            merged_records = _merge_and_write_lake_jsonl(
                date_iso=date_iso,
                league=lg,
                sport=sp,
                consensus_sets=consensus_sets,
                matchup_cards=matchup_cards,
                resolver=local_resolver,
                abbr_map=abbr_map,
            )
            total_lake_games += len(merged_records)

            upd_local = 0
            upd_tunnel = 0
            if merged_records:
                try:
                    upd_local = _apply_merged_records_to_db(local_conn, local_resolver, sp, gdate, merged_records)
                    total_local_updated += upd_local
                except Exception as exc:
                    local_conn.rollback()
                    print(f"[backfill_covers] Local DB error on {date_iso} {sp}: {exc}", flush=True)
                    try:
                        local_conn = _connect_db("127.0.0.1", 5432)
                    except Exception:
                        pass

                if tunnel_conn is not None and tunnel_resolver is not None:
                    try:
                        upd_tunnel = _apply_merged_records_to_db(tunnel_conn, tunnel_resolver, sp, gdate, merged_records)
                        total_tunnel_updated += upd_tunnel
                    except Exception as exc:
                        try:
                            tunnel_conn.rollback()
                        except Exception:
                            pass
                        print(f"[backfill_covers] Tunnel DB (15432) error on {date_iso} {sp}: {exc} — reconnecting...", flush=True)
                        try:
                            tunnel_conn = _connect_db("127.0.0.1", 15432)
                            with tunnel_conn.cursor() as tcur:
                                tunnel_resolver = uc.CoversTeamResolver(tcur)
                            upd_tunnel = _apply_merged_records_to_db(tunnel_conn, tunnel_resolver, sp, gdate, merged_records)
                            total_tunnel_updated += upd_tunnel
                        except Exception as exc2:
                            print(f"[backfill_covers] Tunnel DB reconnect failed: {exc2}", flush=True)

            processed += 1
            if gdate < today_et:
                done_set.add(f"{date_iso}:{sp}")
                if processed % 5 == 0:
                    _save_checkpoint(done_set)

            print(
                f"[{processed}/{len(pending)}] {date_iso} {sp:4s} (db_games={game_cnt:3d}) -> "
                f"lake_games={len(merged_records):3d} | updated local={upd_local:3d}, primary={upd_tunnel:3d} | "
                f"http={fetcher.http_requests_made} cache={fetcher.cache_hits}",
                flush=True,
            )

    except ThrottleAbortError as throttle_exc:
        _save_checkpoint(done_set)
        print(f"[backfill_covers] 🛑 {throttle_exc} Checkpoint saved cleanly at {CHECKPOINT_PATH}.", flush=True)
        return 2
    except KeyboardInterrupt:
        _save_checkpoint(done_set)
        print(f"[backfill_covers] Interrupted — checkpoint saved at {CHECKPOINT_PATH}.", flush=True)
        return 130

    _save_checkpoint(done_set)
    print(
        f"[backfill_covers v2] DONE! Slates={processed} | lake_games={total_lake_games} | "
        f"local_updated={total_local_updated} | primary_updated={total_tunnel_updated} | "
        f"http_requests={fetcher.http_requests_made} | gz_cache_hits={fetcher.cache_hits}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
