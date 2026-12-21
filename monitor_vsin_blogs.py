#!/usr/bin/env python3
"""
monitor_vsin_blogs.py
=====================
Unified VSiN Expert Blog Monitor, Pick Extractor & Multi-Model AI Ranker ("One Script"):

  1. **Jonathan Davis (JD) — NHL (`https://vsin.com/nhl/`)**:
     - Checked **daily** (`11:00 AM – 11:55 PM ET`) + immediate live nightly grading.
     - Delegates to `monitor_jd.py` (`#vsin-nhl-ai-sorted`).

  2. **Zachary Cohen (Zach) — NBA (`https://vsin.com/nba/`)**:
     - Checked **daily** (`11:00 AM – 11:55 PM ET`, same cadence as JD).
     - Strictly matches posts **authored by Zach / Zachary Cohen** whose blog title contains
       **"player props"** (or `"player prop"`) or **"picks"** (skipping opinion columns like
       `"Three in the Key"` and skipping other authors like Steve Makinen).
     - Extracts official `NBA Best Bets`, `NBA Player Props`, `Player Prop Best Bets`, and
       `Late Additions` (excluding automated `OptaAI` promo blurbs), links to `sports.data`
       (`sport='NBA'`), deduplicates against `temp.picks`, scores via `run_pick_pipeline.py`
       (`openai,claude` for props; `openai,gemini` for sides/totals) with Zach's writeup context,
       saves `todays_splits/zach_nba_picks.md`, and posts ranked AI cards to Slack.

  3. **Nigel Seeley — Soccer / EPL (`https://vsin.com/soccer/`)**:
     - Checked **Wednesday–Friday** (`weekday in 2..4`), throttled **once every 3 hours**
       (`8:00 AM – 10:30 PM ET`).
     - Strictly matches posts **authored by Nigel Seeley** (skipping Alex Blowers, etc.).
     - Extracts each `EPL Best Bet:` / `Best Bet:` + Nigel's full tactical match commentary,
       links to `sports.data` (`SOC%` / `EPL`), upserts into `temp.picks` (`expert_name='Nigel Seeley'`),
       scores via `run_pick_pipeline.py --providers openai,gemini`, and posts ranked AI cards to Slack.

  4. **Mike Somich — Horse Racing (`https://vsin.com/horse-racing/`)**:
     - Checked **Thursday–Saturday** (`weekday in 3..5`), throttled **once every 3 hours**
       (`8:00 AM – 10:30 PM ET`), running `monitor_somich.py` when due.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import pickle
import re
import subprocess
import sys
import time
from datetime import datetime, time as dt_time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import psycopg2
import requests
from bs4 import BeautifulSoup

REPO_DIR = Path(__file__).resolve().parent
DJANGO_DIR = REPO_DIR / "django"
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))
if str(DJANGO_DIR) not in sys.path:
    sys.path.insert(0, str(DJANGO_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")
os.environ["VSIN_CRON_ENABLED"] = "0"
os.environ["RUN_ALL_CRON"] = "0"

DB_DSN = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
STATE_FILE = REPO_DIR / "sent_vsin_blogs_state.json"
BASE_WEB_URL = os.environ.get("BETSY_BASE_URL", "https://betsy.gpt-bet.com").rstrip("/")

DEFAULT_ZACH_CHANNEL = os.environ.get("ZACH_NBA_SLACK_CHANNEL", "ai-service-plays")
DEFAULT_SOCCER_CHANNEL = os.environ.get("NIGEL_SOCCER_SLACK_CHANNEL", "ai-service-plays")
WEEKLY_THROTTLE_SECONDS = int(os.environ.get("VSIN_WEEKLY_BLOG_INTERVAL_SEC", str(3 * 3600)))  # 3 hours

NBA_TEAM_ALIASES: Dict[str, List[str]] = {
    "ATL": ["atlanta", "hawks", "atlanta hawks"],
    "BOS": ["boston", "celtics", "boston celtics"],
    "BKN": ["brooklyn", "nets", "brooklyn nets"],
    "CHA": ["charlotte", "hornets", "charlotte hornets"],
    "CHI": ["chicago", "bulls", "chicago bulls"],
    "CLE": ["cleveland", "cavaliers", "cavs", "cleveland cavaliers"],
    "DAL": ["dallas", "mavericks", "mavs", "dallas mavericks"],
    "DEN": ["denver", "nuggets", "denver nuggets"],
    "DET": ["detroit", "pistons", "detroit pistons"],
    "GSW": ["golden state", "warriors", "golden state warriors"],
    "HOU": ["houston", "rockets", "houston rockets"],
    "IND": ["indiana", "pacers", "indiana pacers"],
    "LAC": ["la clippers", "los angeles clippers", "clippers"],
    "LAL": ["la lakers", "los angeles lakers", "lakers"],
    "MEM": ["memphis", "grizzlies", "memphis grizzlies"],
    "MIA": ["miami", "heat", "miami heat"],
    "MIL": ["milwaukee", "bucks", "milwaukee bucks"],
    "MIN": ["minnesota", "timberwolves", "wolves", "minnesota timberwolves"],
    "NOP": ["new orleans", "pelicans", "new orleans pelicans"],
    "NYK": ["new york", "knicks", "new york knicks", "ny knicks"],
    "OKC": ["oklahoma city", "thunder", "oklahoma city thunder", "okc"],
    "ORL": ["orlando", "magic", "orlando magic"],
    "PHI": ["philadelphia", "76ers", "sixers", "philadelphia 76ers"],
    "PHX": ["phoenix", "suns", "phoenix suns"],
    "POR": ["portland", "trail blazers", "blazers", "portland trail blazers"],
    "SAC": ["sacramento", "kings", "sacramento kings"],
    "SAS": ["san antonio", "spurs", "san antonio spurs"],
    "TOR": ["toronto", "raptors", "toronto raptors"],
    "UTA": ["utah", "jazz", "utah jazz"],
    "WAS": ["washington", "wizards", "washington wizards"],
}


def load_state() -> Dict[str, Any]:
    if STATE_FILE.is_file():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception as exc:
            print(f"[vsin_blogs] Warning reading {STATE_FILE}: {exc}")
    return {
        "zach_nba": {"processed_articles": {}, "pick_alerts": {}, "summaries": {}},
        "nigel_soccer": {"last_check_ts": 0.0, "processed_articles": {}, "pick_alerts": {}, "summaries": {}},
        "somich_horse": {"last_check_ts": 0.0},
    }


def save_state(state: Dict[str, Any]) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    except Exception as exc:
        print(f"[vsin_blogs] Warning saving {STATE_FILE}: {exc}")


def is_daily_active_hours(now_et: datetime) -> bool:
    return dt_time(11, 0) <= now_et.time() <= dt_time(23, 55)


def is_weekly_active_hours(now_et: datetime) -> bool:
    return dt_time(8, 0) <= now_et.time() <= dt_time(22, 30)


def generate_blog_mid(prefix: str, sport: str, core_play: str, date_str: str) -> int:
    norm = re.sub(r"\s+", " ", (core_play or "").strip().lower())
    key = f"{prefix.lower()}|{sport.upper()}|{date_str}|{norm}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return 900_000_000 + (int(digest[:12], 16) % 19_999_999)


def build_vsin_http_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    try:
        from vsin_cookie_pool import apply_vsin_cookies_to_session

        slot = apply_vsin_cookies_to_session(s, REPO_DIR, rotate=True, caller="vsin_blogs")
        if slot:
            return s
    except Exception as exc:
        print(f"[vsin_blogs] Cookie pool fallback note: {exc}")

    cookie_pkl = REPO_DIR / "vsin_cookies.pkl"
    if cookie_pkl.is_file():
        try:
            cookies = pickle.loads(cookie_pkl.read_bytes())
            for c in cookies:
                if isinstance(c, dict) and c.get("name") and c.get("value"):
                    s.cookies.set(c["name"], c["value"], domain=c.get("domain", ".vsin.com"))
        except Exception as exc:
            print(f"[vsin_blogs] Cookie load note: {exc}")
    return s


def fetch_vsin_html(url: str, session: requests.Session, caller: str) -> Optional[str]:
    from vsin_captcha_guard import enforce_vsin_rate_limit, is_vsin_captcha_tripped

    if is_vsin_captcha_tripped():
        print(f"🛑 [vsin_blogs] VSiN CAPTCHA tripwire active; skipping {url}")
        return None
    enforce_vsin_rate_limit(min_interval=10.0, caller=caller)
    try:
        resp = session.get(url, timeout=20)
        if resp.status_code == 200 and resp.text and ("td-main-content-wrap" in resp.text or "td-post-content" in resp.text):
            return resp.text
    except Exception as exc:
        print(f"[vsin_blogs] HTTP fetch warning on {url}: {exc}")

    # Browser fallback via Headless Playwright MCP pool if plain HTTP was challenged/incomplete
    try:
        from playwright_mcp_driver import connect_headless_playwright_mcp
        from vsin_captcha_guard import check_driver_for_vsin_captcha

        driver = connect_headless_playwright_mcp(role="general")
        orig = driver.current_window_handle
        try:
            driver.switch_to.new_window("tab")
            enforce_vsin_rate_limit(min_interval=10.0, caller=f"{caller} (mcp)")
            driver.get(url)
            if check_driver_for_vsin_captcha(driver, caller=caller, context_url=url):
                return None
            time.sleep(1.5)
            return driver.page_source
        finally:
            try:
                driver.close()
                if orig in driver.window_handles:
                    driver.switch_to.window(orig)
            except Exception:
                pass
            try:
                driver.quit()
            except Exception:
                pass
    except Exception as mcp_exc:
        print(f"[vsin_blogs] Playwright MCP fallback unavailable for {url}: {mcp_exc}")
    return None


def _parse_article_published_date(soup: BeautifulSoup) -> Optional[dt.date]:
    for sel in ("time.entry-date", "meta[property='article:published_time']", "time[datetime]"):
        el = soup.select_one(sel)
        if not el:
            continue
        raw = (el.get("datetime") or el.get("content") or "").strip()
        if len(raw) >= 10:
            try:
                return dt.date.fromisoformat(raw[:10])
            except Exception:
                pass
    return None


def _extract_article_author(soup: BeautifulSoup) -> str:
    for sel in (".td-post-author-name a", ".td-post-author-name", "meta[name='author']", ".tdb-author-name"):
        el = soup.select_one(sel)
        if el:
            val = (el.get("content") if el.name == "meta" else el.get_text(" ", strip=True)) or ""
            val = val.replace("By", "").strip(" -–—")
            if val:
                return val
    return ""


def discover_category_articles(
    category_url: str,
    url_prefix: str,
    author_keywords: Tuple[str, ...],
    title_keywords: Tuple[str, ...],
    exclude_title_keywords: Tuple[str, ...],
    session: requests.Session,
    caller: str,
    max_candidates: int = 5,
) -> List[Dict[str, str]]:
    html = fetch_vsin_html(category_url, session, caller=caller)
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    matches: List[Dict[str, str]] = []
    seen_urls = set()

    for mod in soup.select(".td_module_wrap, .td-module-container, article"):
        a_el = mod.select_one("h3.entry-title a, h3.td-module-title a, h2 a, a[href]")
        if not a_el:
            continue
        href = (a_el.get("href") or "").strip()
        if not href or href in seen_urls or not href.startswith(url_prefix) or href.rstrip("/") == url_prefix.rstrip("/"):
            continue
        if any(seg in href for seg in ("/page/", "/category/", "/tag/", "vegas-odds", "betting-splits", "injury-report", "power-ratings")):
            continue

        title = (a_el.get_text(" ", strip=True) or a_el.get("title") or "").strip()
        if not title:
            continue
        title_low = title.lower()

        if exclude_title_keywords and any(ex in title_low for ex in exclude_title_keywords):
            continue
        if title_keywords and not any(kw in title_low for kw in title_keywords):
            continue

        auth_el = mod.select_one(".td-post-author-name")
        card_author = (auth_el.get_text(" ", strip=True) if auth_el else "").strip(" -–—")
        card_author_low = card_author.lower()

        # If card shows an explicit author and it does NOT match our target capper, skip immediately!
        if card_author_low and not all(ak in card_author_low for ak in author_keywords):
            continue

        time_el = mod.select_one("time[datetime]")
        pub_date_str = (time_el.get("datetime") or "")[:10] if time_el else ""

        seen_urls.add(href)
        matches.append({
            "url": href,
            "title": title,
            "author": card_author,
            "pub_date": pub_date_str,
        })
        if len(matches) >= max_candidates:
            break

    return matches


# ===========================================================================
# ZACH COHEN NBA BLOG PARSER (`https://vsin.com/nba/`)
# ===========================================================================

_ZACH_ODDS_UNIT_CLEAN_RE = re.compile(
    r"\(\s*([+-]\d{3,4})\s*(?:[–—\-]\s*(\d+(?:\.\d+)?)\s*(?:units?|u))?\s*\)",
    re.IGNORECASE,
)


def _clean_zach_primary_pick(raw_line: str) -> Tuple[str, float, str]:
    """
    Splits a Zach Cohen pick header like:
      'Cam Spencer Over 7.5 Assists (-129 – 1.5 units) & Alt Assists 10+ (+210 – 0.5 units)'
    into `(primary_pick_text, units, alt_note)`.
    """
    txt = re.sub(r"\s+", " ", (raw_line or "").strip())
    alt_note = ""
    if " & " in txt:
        parts = [p.strip() for p in txt.split(" & ") if p.strip()]
        primary = parts[0]
        alt_parts = parts[1:]
        # Preserve trailing 'vs. <Team>' if attached at the very end of the alt string
        m_vs_end = re.search(r"\b(vs\.?\s+[A-Za-z0-9 .'\-]+)$", alt_parts[-1], re.IGNORECASE)
        if m_vs_end and not re.search(r"\b(?:vs\.?|at)\s+", primary, re.IGNORECASE):
            primary = f"{primary} {m_vs_end.group(1)}"
        alt_note = " & ".join(alt_parts)
    else:
        primary = txt

    units = 1.0
    m_u = _ZACH_ODDS_UNIT_CLEAN_RE.search(primary)
    if m_u:
        odds_str = m_u.group(1)
        if m_u.group(2):
            try:
                units = float(m_u.group(2))
            except ValueError:
                units = 1.0
        primary = primary[: m_u.start()] + f"({odds_str})" + primary[m_u.end() :]
    primary = re.sub(r"\s+", " ", primary).strip()
    return primary, units, alt_note


def _is_nba_player_prop_text(pick_text: str) -> bool:
    low = (pick_text or "").lower()
    prop_words = (
        "points", "rebounds", "assists", "threes", "made threes", "3-pointers",
        "steals", "blocks", "pra", "pts", "reb", "ast", "double-double", "triple-double",
    )
    if any(pw in low for pw in prop_words):
        # Ensure it's not a team total like 'Knicks Team Total Over 112.5 Points'
        for aliases in NBA_TEAM_ALIASES.values():
            for a in aliases:
                if low.startswith(a + " over ") or low.startswith(a + " under ") or low.startswith(a + " team total"):
                    return False
        return True
    return False


def parse_zach_nba_article(html: str, expected_date: str) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Parses a Zach Cohen NBA blog HTML page into `(clean_markdown, official_picks_list)`.
    Skips automated `OptaAI` promo sections so ONLY Zach's official best bets, props, and
    late additions are extracted.
    """
    soup = BeautifulSoup(html, "html.parser")
    author = _extract_article_author(soup)
    if author and not ("zach" in author.lower() and "cohen" in author.lower()):
        return "", []

    body = soup.select_one(".td-post-content")
    if not body:
        return "", []

    title_el = soup.select_one("h1.entry-title, h1.tdb-title-text, h1")
    art_title = title_el.get_text(" ", strip=True) if title_el else f"Zach Cohen NBA Picks ({expected_date})"

    md_lines: List[str] = [f"# {art_title}", f"_Author: {author or 'Zachary Cohen'}_", ""]
    picks: List[Dict[str, Any]] = []

    current_section = ""
    skip_section = False
    in_late_adds = False
    active_pick: Optional[Dict[str, Any]] = None

    def _flush_active():
        nonlocal active_pick
        if active_pick and active_pick.get("core_play"):
            active_pick["commentary"] = " ".join(active_pick.pop("comm_parts", [])).strip()
            picks.append(active_pick)
        active_pick = None

    for el in body.select("h2, h3, h4, p, li"):
        txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if not txt:
            continue
        low = txt.lower()
        tag = el.name.lower()

        if tag == "h2":
            _flush_active()
            current_section = txt
            skip_section = any(
                bad in low
                for bad in ("optaai", "more nba content", "related:", "betting splits")
            )
            in_late_adds = ("late add" in low or "additional play" in low) and not skip_section
            if not skip_section:
                md_lines.append(f"## {txt}")
            continue

        if skip_section:
            continue

        if tag in ("h3", "h4"):
            _flush_active()
            if any(k in low for k in ("over ", "under ", " ml", "+", "-")):
                core_play, units, alt_note = _clean_zach_primary_pick(txt)
                is_prop = _is_nba_player_prop_text(core_play)
                active_pick = {
                    "core_play": core_play,
                    "pick_text": f"{core_play} [{units:g}u]" if units != 1.0 else core_play,
                    "units": units,
                    "alt_note": alt_note,
                    "is_prop": is_prop,
                    "matchup_hint": "",
                    "section": current_section,
                    "comm_parts": ([f"Alt ladder: {alt_note}"] if alt_note else []),
                }
                md_lines.append(f"### 🎯 {core_play}" + (f" ({units:g}u)" if units != 1.0 else ""))
            continue

        # Inside <p> or <li>
        if any( boilerplate in low for boilerplate in (
            "related: check out the pro picks",
            "subscribe to vsin pro",
            "download vsin",
            "who does the betting public like",
            "nothing yet.",
        )):
            continue

        if in_late_adds and re.search(r"\([+-]\d{3,4}", txt) and not low.startswith("show adds"):
            for sub_ln in txt.splitlines():
                sub_ln = sub_ln.strip(" •-*")
                if not re.search(r"\([+-]\d{3,4}", sub_ln):
                    continue
                core_play, units, alt_note = _clean_zach_primary_pick(sub_ln)
                is_prop = _is_nba_player_prop_text(core_play)
                picks.append({
                    "core_play": core_play,
                    "pick_text": f"{core_play} [{units:g}u Late Add]" if units != 1.0 else f"{core_play} [Late Add]",
                    "units": units,
                    "alt_note": alt_note,
                    "is_prop": is_prop,
                    "matchup_hint": "",
                    "section": current_section or "Late Additions",
                    "commentary": f"Late addition from Zach Cohen ({alt_note})" if alt_note else "Late addition from Zach Cohen's NBA blog.",
                })
                md_lines.append(f"- *Late Add:* {core_play}")
            continue

        if active_pick is not None:
            if not active_pick["matchup_hint"] and re.search(r"\b(?:at|vs\.?)\b.*?\b\d{1,2}:\d{2}\s*[ap]m\b", low):
                active_pick["matchup_hint"] = txt
                md_lines.append(f"_{txt}_")
            else:
                active_pick["comm_parts"].append(txt)
                md_lines.append(txt)

    _flush_active()
    return "\n\n".join(md_lines), picks


# ===========================================================================
# NIGEL SEELEY SOCCER / EPL BLOG PARSER (`https://vsin.com/soccer/`)
# ===========================================================================

_NIGEL_PICK_LINE_RE = re.compile(
    r"^(?:EPL\s+Best\s+Bets?|Soccer\s+Best\s+Bets?|Premier\s+League\s+Best\s+Bets?|Best\s+Bets?|Pick)\s*:\s*(.+)$",
    re.IGNORECASE,
)


def parse_nigel_soccer_article(html: str) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Parses a Nigel Seeley Soccer/EPL blog HTML page into `(clean_markdown, official_picks_list)`.
    """
    soup = BeautifulSoup(html, "html.parser")
    author = _extract_article_author(soup)
    if author and not ("nigel" in author.lower() and "seeley" in author.lower()):
        return "", []

    body = soup.select_one(".td-post-content")
    if not body:
        return "", []

    title_el = soup.select_one("h1.entry-title, h1.tdb-title-text, h1")
    art_title = title_el.get_text(" ", strip=True) if title_el else "Nigel Seeley EPL Best Bets"

    md_lines: List[str] = [f"# {art_title}", f"_Author: {author or 'Nigel Seeley'}_", ""]
    picks: List[Dict[str, Any]] = []

    current_matchup = ""
    current_kickoff = ""
    comm_buffer: List[str] = []

    for el in body.select("h2, h3, p, li"):
        txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
        if not txt:
            continue
        low = txt.lower()
        tag = el.name.lower()

        if any(bp in low for bp in (
            "for more pro picks",
            "who does the betting public like",
            "subscribe to vsin pro",
            "download vsin",
        )):
            continue

        if tag in ("h2", "h3"):
            if " vs" in low or " at " in low:
                current_matchup = txt
                current_kickoff = ""
                comm_buffer = []
                md_lines.append(f"## ⚽ {txt}")
            continue

        m_pick = _NIGEL_PICK_LINE_RE.match(txt)
        if m_pick:
            raw_sel = m_pick.group(1).strip().rstrip(".")
            # Normalize ' at -120' -> ' (-120)' if odds aren't already parenthesized
            norm_sel = re.sub(r"\s+at\s+(?:odds\s+of\s+)?([+-]\d{3,4})\b", r" (\1)", raw_sel, flags=re.IGNORECASE)
            is_prop = bool(re.search(r"\bto\s+score\b|\bassist\b|\bshots?\b|\bcards?\b", norm_sel, re.IGNORECASE))
            picks.append({
                "core_play": norm_sel,
                "pick_text": norm_sel,
                "units": 1.0,
                "is_prop": is_prop,
                "matchup_hint": current_matchup,
                "kickoff_hint": current_kickoff,
                "commentary": " ".join(comm_buffer[-5:]).strip(),
            })
            md_lines.append(f"**🎯 BEST BET: {norm_sel}**")
            md_lines.append("")
            continue

        if not current_kickoff and re.search(r"\b(?:friday|saturday|sunday|monday|tuesday|wednesday|thursday)\b.*?\b\d{1,2}:\d{2}", low):
            current_kickoff = txt
            md_lines.append(f"_{txt}_")
        elif current_matchup:
            comm_buffer.append(txt)
            md_lines.append(txt)

    return "\n\n".join(md_lines), picks


# ===========================================================================
# DB GAME LINKING, TEMP.PICKS DEDUP UPSERT, AI PIPELINE & SLACK DISPATCH
# ===========================================================================

def resolve_nba_game_id(cur, pick_info: Dict[str, Any], target_date: str) -> Optional[int]:
    cur.execute(
        """
        SELECT id, away_team, home_team
        FROM sports.data
        WHERE UPPER(sport) = 'NBA'
          AND date::date BETWEEN (%s::date - INTERVAL '1 day')::date AND (%s::date + INTERVAL '2 days')::date
        ORDER BY ABS(date::date - %s::date) ASC, date ASC
        """,
        (target_date, target_date, target_date),
    )
    games = cur.fetchall()
    if not games:
        return None

    blob = f"{pick_info.get('matchup_hint', '')} {pick_info.get('core_play', '')}".lower()
    matched_gids: List[Tuple[int, int]] = []
    for gid, aw, hm in games:
        score = 0
        for t_str in (aw or "", hm or ""):
            t_low = t_str.lower()
            tokens = [w for w in t_low.split() if len(w) >= 4]
            if t_low and t_low in blob:
                score += 3
            elif any(re.search(rf"\b{re.escape(tok)}\b", blob) for tok in tokens):
                score += 2
            else:
                for aliases in NBA_TEAM_ALIASES.values():
                    if any(a in t_low for a in aliases) and any(re.search(rf"\b{re.escape(a)}\b", blob) for a in aliases if len(a) >= 4):
                        score += 2
                        break
        if score > 0:
            matched_gids.append((score, int(gid)))

    if matched_gids:
        matched_gids.sort(key=lambda x: x[0], reverse=True)
        return matched_gids[0][1]

    # Player lookup fallback via pikkit_prop_markets
    if pick_info.get("is_prop"):
        m_pl = re.match(r"^([A-Za-z.'\-]+(?:\s+[A-Za-z.'\-]+){1,2})\s+(?:Over|Under)\b", pick_info.get("core_play", ""), re.I)
        if m_pl:
            p_name = m_pl.group(1).strip().lower()
            cur.execute(
                """
                SELECT sports_data_id
                FROM sports.pikkit_prop_markets
                WHERE sports_data_id = ANY(%s)
                  AND LOWER(COALESCE(player_name, '')) = %s
                LIMIT 1
                """,
                ([g[0] for g in games], p_name),
            )
            r = cur.fetchone()
            if r and r[0]:
                return int(r[0])
    return None


def resolve_soccer_game_id(cur, pick_info: Dict[str, Any], ref_date: str) -> Optional[int]:
    cur.execute(
        """
        SELECT id, away_team, home_team, sport, date
        FROM sports.data
        WHERE (UPPER(sport) LIKE 'SOC%%' OR UPPER(sport) IN ('EPL', 'UCL', 'MLS'))
          AND date::date BETWEEN (%s::date - INTERVAL '1 day')::date AND (%s::date + INTERVAL '6 days')::date
        ORDER BY date ASC
        """,
        (ref_date, ref_date),
    )
    games = cur.fetchall()
    blob = f"{pick_info.get('matchup_hint', '')} {pick_info.get('core_play', '')}".lower()
    best_gid = None
    best_hits = 0
    for gid, aw, hm, _, _ in games:
        hits = 0
        for team in (aw or "", hm or ""):
            clean_t = re.sub(r"\b(fc|afc|united|city|town|rovers|wanderers|hotspur)\b", "", team.lower()).strip()
            words = [w for w in clean_t.split() if len(w) >= 4] or [w for w in team.lower().split() if len(w) >= 4]
            if any(w in blob for w in words):
                hits += 1
        if hits > best_hits:
            best_hits = hits
            best_gid = int(gid)
    return best_gid if best_hits >= 1 else None


def upsert_blog_pick_and_score_ai(
    conn,
    *,
    expert_name: str,
    sport_code: str,
    prefix: str,
    date_str: str,
    pick_info: Dict[str, Any],
    sd_id: Optional[int],
    source_url: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Upserts a blog pick into `temp.picks` (deduplicating against any matching ProPicks row for the
    same expert + game/selection) and runs `run_pick_pipeline.py` with the author's blog commentary!
    """
    core_play = pick_info["core_play"]
    pick_text = pick_info["pick_text"]
    is_prop = bool(pick_info.get("is_prop"))
    gen_mid = generate_blog_mid(prefix, sport_code, core_play, date_str)
    vsingameid = f"{prefix.upper()}_{sport_code.upper()}_{date_str.replace('-', '')}_{gen_mid}"

    with conn.cursor() as cur:
        # Check if expert already has a matching pick (either from this blog or from ProPicks)
        cur.execute(
            "SELECT mid, score_openai, score_claude, score_gemini, average_score, ai_summary, pick_text "
            "FROM temp.picks WHERE vsingameid = %s LIMIT 1",
            (vsingameid,),
        )
        row = cur.fetchone()
        if not row and sd_id:
            # Check ProPicks duplicate for same expert + game + player/team prefix.
            # Prefer rows that already have AI scores and oldest created_at so we never
            # latch onto a transient un-scored duplicate row.
            lead_tok = re.sub(r"[^a-zA-Z0-9 ]", " ", core_play).split()
            lead_kw = " ".join(lead_tok[:2]).lower() if len(lead_tok) >= 2 else (lead_tok[0].lower() if lead_tok else "")
            if len(lead_kw) >= 4:
                cur.execute(
                    """
                    SELECT mid, score_openai, score_claude, score_gemini, average_score, ai_summary, pick_text
                    FROM temp.picks
                    WHERE sports_data_id = %s
                      AND LOWER(TRIM(expert_name)) = LOWER(%s)
                      AND prop IS NOT DISTINCT FROM %s
                      AND LOWER(COALESCE(pick_text, '')) LIKE %s
                    ORDER BY (score_openai IS NOT NULL OR score_claude IS NOT NULL OR score_gemini IS NOT NULL) DESC,
                             created_at ASC
                    LIMIT 1
                    """,
                    (sd_id, expert_name, is_prop, f"%{lead_kw}%"),
                )
                row = cur.fetchone()

        mid = int(row[0]) if row else gen_mid
        preserved_pick_text = (row[6] or pick_text) if row else pick_text
        if not dry_run:
            cur.execute(
                """
                INSERT INTO temp.picks (
                    mid, vsingameid, sport, expert_name, pick_text, prop, prop_source, sports_data_id, source_url
                )
                VALUES (%s, %s, %s, %s, %s, %s, 'vsin_blog', %s, %s)
                ON CONFLICT (mid) DO UPDATE SET
                    sports_data_id = COALESCE(EXCLUDED.sports_data_id, temp.picks.sports_data_id),
                    sport = COALESCE(temp.picks.sport, EXCLUDED.sport),
                    source_url = COALESCE(NULLIF(EXCLUDED.source_url, ''), temp.picks.source_url),
                    modified_at = NOW()
                """,
                (mid, vsingameid, sport_code, expert_name, preserved_pick_text, is_prop, sd_id, source_url),
            )

        game_row = None
        if sd_id:
            cur.execute("SELECT id, away_team, home_team, date, rot FROM sports.data WHERE id = %s", (sd_id,))
            game_row = cur.fetchone()

    matchup_lbl = (
        f"{game_row[1]} @ {game_row[2]}"
        if game_row
        else (pick_info.get("matchup_hint") or f"{sport_code} Slate")
    )
    eff_date = str(game_row[3])[:10] if (game_row and game_row[3]) else date_str
    providers = "openai,claude" if (is_prop and sport_code == "NBA") else "openai,gemini"

    need_ai = True
    if row:
        s_oai, s_cld, s_gem = row[1], row[2], row[3]
        if is_prop and sport_code == "NBA" and s_oai is not None and s_cld is not None:
            need_ai = False
        elif not (is_prop and sport_code == "NBA") and s_oai is not None and s_gem is not None:
            need_ai = False

    comm = (pick_info.get("commentary") or "").strip()
    enriched_pick = f"{pick_text} ({matchup_lbl})"
    if comm:
        enriched_pick += f" [{expert_name} Blog Writeup: {comm[:320]}]"

    if need_ai:
        print(f"🤖 [vsin_blogs] Scoring {expert_name} ({sport_code}) mid={mid} via {providers}: {pick_text}")
        if not dry_run:
            cmd = [
                sys.executable,
                str(REPO_DIR / "run_pick_pipeline.py"),
                "--pick", enriched_pick,
                "--expert", expert_name,
                "--game-id", vsingameid,
                "--mid", str(mid),
                "--date", eff_date,
                "--sport", "SOC" if sport_code == "EPL" else sport_code,
                "--providers", providers,
                "--skip-slack",
                "--max-age", "864000",
            ]
            if sd_id and sd_id > 0:
                cmd.extend(["--sports-data-id", str(sd_id)])
            subprocess.run(cmd, cwd=str(REPO_DIR), timeout=1200, check=False)
            with conn.cursor() as cur:
                # Restore the row's original pick_text (e.g. canonical ProPicks text) so we never
                # clobber a ProPicks pick_text with blog formatting and trigger a dedup loop.
                cur.execute("UPDATE temp.picks SET pick_text = %s WHERE mid = %s", (preserved_pick_text, mid))

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT score_openai, score_claude, score_gemini, score_50_50, average_score, ai_summary
            FROM temp.picks WHERE mid = %s
            """,
            (mid,),
        )
        sc_row = cur.fetchone() or (None, None, None, None, None, None)

    s_oai, s_cld, s_gem, s_50, s_avg, ai_sum = sc_row
    if is_prop and s_oai is not None and s_cld is not None:
        composite = round(0.5 * float(s_oai) + 0.5 * float(s_cld), 2)
    elif s_oai is not None and s_gem is not None:
        composite = round(0.5 * float(s_oai) + 0.5 * float(s_gem), 2)
    else:
        composite = float(s_50 or s_avg or s_oai or s_gem or s_cld) if any(x is not None for x in (s_50, s_avg, s_oai, s_gem, s_cld)) else None

    return {
        "mid": mid,
        "sports_data_id": sd_id,
        "rot": game_row[4] if game_row else None,
        "game_dt": game_row[3] if game_row else None,
        "matchup": matchup_lbl,
        "pick_text": pick_text,
        "is_prop": is_prop,
        "score_openai": float(s_oai) if s_oai is not None else None,
        "score_claude": float(s_cld) if s_cld is not None else None,
        "score_gemini": float(s_gem) if s_gem is not None else None,
        "composite": composite,
        "ai_summary": (ai_sum or comm[:220] or "").strip(),
        "commentary": comm,
    }


def post_blog_results_to_slack(
    *,
    icon: str,
    expert_name: str,
    sport_label: str,
    article_title: str,
    article_url: str,
    md_text: str,
    scored_picks: List[Dict[str, Any]],
    channel: str,
    state_bucket: Dict[str, Any],
    dry_run: bool = False,
) -> None:
    from monitor_chao import post_to_slack_cmd
    from monitor_jd import post_jd_slack_snippet

    if not scored_picks:
        return

    # 1. Upload full clean markdown snippet of the blog post once per article URL
    art_meta = state_bucket.setdefault("processed_articles", {}).setdefault(article_url, {})
    if not art_meta.get("snippet_ts"):
        ok_snip, snip_ts = post_jd_slack_snippet(
            content=f"{expert_name} -- {article_title}\nSource: {article_url}\n\n{md_text}",
            channel=channel,
            title=f"{icon} {expert_name} — {article_title}.md",
            reply_to=None,
            slack_provider="gemini",
            dry_run=dry_run,
        )
        if ok_snip and not dry_run:
            art_meta["snippet_ts"] = snip_ts or "posted"

    # 2. Post individual AI-scored Block Kit cards for any un-alerted pick mid
    pick_alerts = state_bucket.setdefault("pick_alerts", {})
    for item in scored_picks:
        mid_key = str(item["mid"])
        if mid_key in pick_alerts and not dry_run:
            continue

        comp = item.get("composite")
        comp_str = f"{comp:.2f}/10" if comp is not None else "Pending"
        model_parts = []
        if item.get("score_openai") is not None:
            model_parts.append(f"OpenAI: {item['score_openai']:.1f}")
        if item.get("score_claude") is not None:
            model_parts.append(f"Claude: {item['score_claude']:.1f}")
        if item.get("score_gemini") is not None:
            model_parts.append(f"Gemini: {item['score_gemini']:.1f}")

        verdict = (
            "🔥 STRONG AI ALIGNMENT"
            if (comp is not None and comp >= 7.2)
            else ("🔄 SUB-4.0 AI FADE CANDIDATE" if (comp is not None and comp < 4.0) else "⚖️ MODERATE / NEUTRAL")
        )
        analysis_url = f"{BASE_WEB_URL}/betsy/vsin/{item['mid']}/analysis/#handicap-conversation-section"
        sd_id = item.get("sports_data_id")
        bovada_url = f"{BASE_WEB_URL}/betsy/bovada-bet/{sd_id}/?stake=250" if sd_id else article_url
        underdog_url = f"{BASE_WEB_URL}/betsy/underdog-bet/{item['mid']}/"

        sport_u = (sport_label or "").strip().upper()
        board_url = f"{BASE_WEB_URL}/betsy/?sport={sport_u}" if sport_u else f"{BASE_WEB_URL}/betsy/"
        card_msg = "\n".join([
            f"{icon} {expert_name.upper()} BLOG PLAY ({sport_label}): Take {item['pick_text']} in {item['matchup']}",
            f"threshold: {expert_name} ({sport_label} Blog) • {verdict} | {' | '.join(model_parts) or 'AI Evaluated'}",
            f"comments: {item['ai_summary'][:240] or 'Blog writeup analyzed.'}",
            f"matchup: {item['matchup']}",
            f"ai_score: {comp_str}",
            f"url: {analysis_url}",
            f"board_url: {board_url}",
            f"bovada_url: {bovada_url}",
            f"underdog_url: {underdog_url}",
        ])
        print(f"\n📨 [vsin_blogs] Posting {expert_name} AI card mid={mid_key} to #{channel}: {item['pick_text']} ({comp_str})")
        ok_card, card_ts = post_to_slack_cmd(card_msg, channel=channel, is_alert=True, dry_run=dry_run)
        if ok_card and not dry_run:
            pick_alerts[mid_key] = {
                "pick_text": item["pick_text"],
                "composite": comp,
                "ts": card_ts,
                "url": article_url,
                "sent_at": datetime.now(ZoneInfo("America/New_York")).isoformat(),
            }

    # 3. Ranked Best-to-Worst AI summary message for the article
    ranked = sorted(scored_picks, key=lambda x: (x.get("composite") if x.get("composite") is not None else -1.0), reverse=True)
    sport_u_sum = (sport_label or "").strip().upper()
    board_url_sum = f"{BASE_WEB_URL}/betsy/?sport={sport_u_sum}" if sport_u_sum else f"{BASE_WEB_URL}/betsy/"
    sum_lines = [
        f"{icon}📊 *{expert_name.upper()} {sport_label} BLOG — AI RANKED BEST-TO-WORST*",
        f"• *Article*: <{article_url}|{article_title}>  |  <{board_url_sum}|📊 Full {sport_u_sum or 'All'} Board>",
    ]
    for idx, r in enumerate(ranked, start=1):
        c_val = r.get("composite")
        tag = "🟢 PLAY" if (c_val is not None and c_val >= 7.0) else ("🔴 FADE" if (c_val is not None and c_val < 4.0) else "🟡 PASS/LEAN")
        c_lbl = f"`{c_val:.2f}/10`" if c_val is not None else "`N/A`"
        sum_lines.append(f"*{idx}. {tag} {c_lbl} — {r['pick_text']}* ({r['matchup']})")
    sum_msg = "\n".join(sum_lines)
    prev_sum_ts = art_meta.get("summary_ts")
    ok_s, new_sum_ts = post_to_slack_cmd(sum_msg, channel=channel, update_ts=prev_sum_ts, is_alert=False, dry_run=dry_run)
    if ok_s and not dry_run:
        art_meta["summary_ts"] = new_sum_ts or prev_sum_ts


# ===========================================================================
# RUNNERS FOR EACH BLOG CAPPER
# ===========================================================================

def run_zach_cohen_nba_blog(
    session: requests.Session,
    state: Dict[str, Any],
    now_et: datetime,
    channel: str = DEFAULT_ZACH_CHANNEL,
    force: bool = False,
    dry_run: bool = False,
) -> int:
    if not force and not is_daily_active_hours(now_et):
        print(f"⏰ [vsin_blogs:zach] Outside active window ({now_et.strftime('%I:%M %p ET')}); skipping Zach NBA blog check.")
        return 0

    candidates = discover_category_articles(
        category_url="https://vsin.com/nba/",
        url_prefix="https://vsin.com/nba/",
        author_keywords=("zach", "cohen"),
        title_keywords=("player prop", "player props", "picks"),
        exclude_title_keywords=("three in the key", "mock draft", "power rankings"),
        session=session,
        caller="monitor_vsin_blogs.py (zach-nba-list)",
        max_candidates=4,
    )
    if not candidates:
        print("[vsin_blogs:zach] No matching Zach Cohen NBA 'player props' / 'picks' blog posts found.")
        return 0

    z_state = state.setdefault("zach_nba", {"processed_articles": {}, "pick_alerts": {}, "summaries": {}})
    today_date = now_et.date()
    total_scored = 0

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    try:
        for cand in reversed(candidates):
            url = cand["url"]
            # Check recency from listing timestamp if available (skip articles older than yesterday)
            if cand.get("pub_date"):
                try:
                    p_dt = dt.date.fromisoformat(cand["pub_date"])
                    if (today_date - p_dt).days > 1 and not force:
                        continue
                except Exception:
                    pass

            html = fetch_vsin_html(url, session, caller="monitor_vsin_blogs.py (zach-nba-article)")
            if not html:
                continue

            soup = BeautifulSoup(html, "html.parser")
            pub_dt = _parse_article_published_date(soup) or today_date
            if (today_date - pub_dt).days > 1 and not force:
                continue

            slate_date_str = pub_dt.isoformat()
            md_text, picks = parse_zach_nba_article(html, expected_date=slate_date_str)
            if not picks:
                print(f"[vsin_blogs:zach] Verified author/content on {url} — 0 official picks extracted.")
                continue

            # Hash the parsed article markdown + extracted picks (NOT raw WordPress HTML, which has
            # volatile ad/script tokens that change on every request).
            stable_payload = md_text + "\n" + json.dumps([p.get("pick_text") for p in picks], sort_keys=True)
            content_hash = hashlib.md5(stable_payload.encode("utf-8", errors="ignore")).hexdigest()
            prev_art = z_state.get("processed_articles", {}).get(url, {})
            if prev_art.get("content_hash") == content_hash and not force:
                print(f"[vsin_blogs:zach] Already processed latest revision of {url}")
                continue

            # Save markdown so #propawinnabaego & human readers have Zach's situational NBA notes
            out_md = REPO_DIR / "todays_splits" / "zach_nba_picks.md"
            out_md.parent.mkdir(parents=True, exist_ok=True)
            out_md.write_text(md_text, encoding="utf-8")

            scored_items: List[Dict[str, Any]] = []
            with conn.cursor() as cur:
                for p in picks:
                    sd_id = resolve_nba_game_id(cur, p, target_date=slate_date_str)
                    scored = upsert_blog_pick_and_score_ai(
                        conn,
                        expert_name="Zachary Cohen",
                        sport_code="NBA",
                        prefix="ZACH",
                        date_str=slate_date_str,
                        pick_info=p,
                        sd_id=sd_id,
                        source_url=url,
                        dry_run=dry_run,
                    )
                    scored_items.append(scored)

            post_blog_results_to_slack(
                icon="🏀",
                expert_name="Zachary Cohen",
                sport_label="NBA",
                article_title=cand["title"],
                article_url=url,
                md_text=md_text,
                scored_picks=scored_items,
                channel=channel,
                state_bucket=z_state,
                dry_run=dry_run,
            )

            if not dry_run:
                z_state.setdefault("processed_articles", {}).setdefault(url, {})["content_hash"] = content_hash
                z_state["processed_articles"][url]["processed_at"] = now_et.isoformat()
                save_state(state)

            total_scored += len(scored_items)
    finally:
        conn.close()

    return total_scored


def run_nigel_seeley_soccer_blog(
    session: requests.Session,
    state: Dict[str, Any],
    now_et: datetime,
    channel: str = DEFAULT_SOCCER_CHANNEL,
    force: bool = False,
    dry_run: bool = False,
) -> int:
    # Nigel Seeley's EPL blog usually drops Thursday -> check Wed (2), Thu (3), Fri (4) once every few hours
    s_state = state.setdefault("nigel_soccer", {"last_check_ts": 0.0, "processed_articles": {}, "pick_alerts": {}, "summaries": {}})
    now_ts = time.time()

    if not force:
        if now_et.weekday() not in (2, 3, 4):
            print(f"⚽ [vsin_blogs:nigel] Today is {now_et.strftime('%A')} (outside Wed–Fri EPL window); skipping.")
            return 0
        if not is_weekly_active_hours(now_et):
            print(f"⏰ [vsin_blogs:nigel] Outside daytime hours ({now_et.strftime('%I:%M %p ET')}); skipping.")
            return 0
        elapsed = now_ts - float(s_state.get("last_check_ts") or 0.0)
        if elapsed < WEEKLY_THROTTLE_SECONDS:
            mins_left = int((WEEKLY_THROTTLE_SECONDS - elapsed) / 60)
            print(f"⏳ [vsin_blogs:nigel] Throttled (checked {int(elapsed/60)}m ago; next check in ~{mins_left}m).")
            return 0

    if not dry_run:
        s_state["last_check_ts"] = now_ts
        save_state(state)

    candidates = discover_category_articles(
        category_url="https://vsin.com/soccer/",
        url_prefix="https://vsin.com/soccer/",
        author_keywords=("nigel", "seeley"),
        title_keywords=("best bet", "pick", "prediction", "epl", "premier league"),
        exclude_title_keywords=(),
        session=session,
        caller="monitor_vsin_blogs.py (nigel-soccer-list)",
        max_candidates=2,
    )
    if not candidates:
        print("[vsin_blogs:nigel] No matching Nigel Seeley Soccer/EPL blog posts found.")
        return 0

    cand = candidates[0]
    url = cand["url"]
    html = fetch_vsin_html(url, session, caller="monitor_vsin_blogs.py (nigel-soccer-article)")
    if not html:
        return 0

    soup = BeautifulSoup(html, "html.parser")
    pub_dt = _parse_article_published_date(soup) or now_et.date()
    if (now_et.date() - pub_dt).days > 6 and not force:
        print(f"[vsin_blogs:nigel] Latest Nigel article ({pub_dt}) is >6 days old; skipping.")
        return 0

    md_text, picks = parse_nigel_soccer_article(html)
    if not picks:
        print(f"[vsin_blogs:nigel] Verified {url} — 0 official EPL picks extracted.")
        return 0

    stable_payload = md_text + "\n" + json.dumps([p.get("pick_text") for p in picks], sort_keys=True)
    content_hash = hashlib.md5(stable_payload.encode("utf-8", errors="ignore")).hexdigest()
    prev_art = s_state.get("processed_articles", {}).get(url, {})
    if prev_art.get("content_hash") == content_hash and not force:
        print(f"[vsin_blogs:nigel] Already processed Nigel Seeley's latest post: {url}")
        return 0

    out_md = REPO_DIR / "todays_splits" / "nigel_soccer_picks.md"
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(md_text, encoding="utf-8")

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    scored_items: List[Dict[str, Any]] = []
    try:
        with conn.cursor() as cur:
            for p in picks:
                sd_id = resolve_soccer_game_id(cur, p, ref_date=pub_dt.isoformat())
                scored = upsert_blog_pick_and_score_ai(
                    conn,
                    expert_name="Nigel Seeley",
                    sport_code="EPL",
                    prefix="NIGEL",
                    date_str=pub_dt.isoformat(),
                    pick_info=p,
                    sd_id=sd_id,
                    source_url=url,
                    dry_run=dry_run,
                )
                scored_items.append(scored)
    finally:
        conn.close()

    post_blog_results_to_slack(
        icon="⚽",
        expert_name="Nigel Seeley",
        sport_label="EPL / Soccer",
        article_title=cand["title"],
        article_url=url,
        md_text=md_text,
        scored_picks=scored_items,
        channel=channel,
        state_bucket=s_state,
        dry_run=dry_run,
    )

    if not dry_run:
        try:
            (REPO_DIR / "last_seeley_link.txt").write_text(url.strip() + "\n", encoding="utf-8")
        except Exception:
            pass
        s_state.setdefault("processed_articles", {}).setdefault(url, {})["content_hash"] = content_hash
        s_state["processed_articles"][url]["processed_at"] = now_et.isoformat()
        save_state(state)

    return len(scored_items)


def run_mike_somich_horse_blog(
    state: Dict[str, Any],
    now_et: datetime,
    force: bool = False,
    dry_run: bool = False,
) -> int:
    # Mike Somich usually posts Friday -> check Thu (3), Fri (4), Sat (5) once every 3 hours
    h_state = state.setdefault("somich_horse", {"last_check_ts": 0.0})
    now_ts = time.time()
    if not force:
        if now_et.weekday() not in (3, 4, 5) or not is_weekly_active_hours(now_et):
            return 0
        if (now_ts - float(h_state.get("last_check_ts") or 0.0)) < WEEKLY_THROTTLE_SECONDS:
            return 0

    somich_script = REPO_DIR / "monitor_somich.py"
    if not somich_script.is_file():
        return 0
    if not dry_run:
        h_state["last_check_ts"] = now_ts
        save_state(state)
        subprocess.run([sys.executable, str(somich_script)], cwd=str(REPO_DIR), timeout=600, check=False)
    else:
        print(f"🏇 [vsin_blogs:somich] [DRY-RUN] Would run {somich_script.name}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Unified VSiN Blog Monitor (JD NHL, Zach Cohen NBA, Nigel Seeley Soccer, Mike Somich Horse Racing)")
    parser.add_argument("--only", choices=["all", "jd", "zach", "nigel", "somich"], default="all")
    parser.add_argument("--zach-channel", default=DEFAULT_ZACH_CHANNEL)
    parser.add_argument("--soccer-channel", default=DEFAULT_SOCCER_CHANNEL)
    parser.add_argument("--force", action="store_true", help="Bypass active-hour / weekday / 3h throttle guards")
    parser.add_argument("--dry-run", action="store_true", help="Parse and preview without writing DB or posting to Slack")
    args = parser.parse_args()

    now_et = datetime.now(ZoneInfo("America/New_York"))
    state = load_state()
    session = build_vsin_http_session()

    # 1. Jonathan Davis (JD) — Daily NHL Blog & Immediate Nightly Grader
    if args.only in ("all", "jd"):
        jd_cmd = [sys.executable, "-u", str(REPO_DIR / "monitor_jd.py")]
        if args.force:
            jd_cmd.append("--force")
        if args.dry_run:
            jd_cmd.append("--dry-run")
        print("\n🏒 [vsin_blogs] Checking Jonathan Davis (JD) NHL blog (`https://vsin.com/nhl/`)...")
        subprocess.run(jd_cmd, cwd=str(REPO_DIR), check=False)

    # 2. Zachary Cohen (Zach) — Daily NBA 'Player Props' / 'Picks' Blog
    if args.only in ("all", "zach"):
        print("\n🏀 [vsin_blogs] Checking Zachary Cohen NBA blog (`https://vsin.com/nba/`)...")
        try:
            run_zach_cohen_nba_blog(
                session=session,
                state=state,
                now_et=now_et,
                channel=args.zach_channel,
                force=args.force,
                dry_run=args.dry_run,
            )
        except Exception as z_exc:
            print(f"[vsin_blogs:zach] Error: {z_exc}")

    # 3. Nigel Seeley — Wed–Fri (Every 3h) Soccer / EPL Blog
    if args.only in ("all", "nigel"):
        print("\n⚽ [vsin_blogs] Checking Nigel Seeley Soccer/EPL blog (`https://vsin.com/soccer/`)...")
        try:
            run_nigel_seeley_soccer_blog(
                session=session,
                state=state,
                now_et=now_et,
                channel=args.soccer_channel,
                force=args.force,
                dry_run=args.dry_run,
            )
        except Exception as n_exc:
            print(f"[vsin_blogs:nigel] Error: {n_exc}")

    # 4. Mike Somich — Thu–Sat (Every 3h) Horse Racing Blog
    if args.only in ("all", "somich"):
        try:
            run_mike_somich_horse_blog(
                state=state,
                now_et=now_et,
                force=args.force,
                dry_run=args.dry_run,
            )
        except Exception as s_exc:
            print(f"[vsin_blogs:somich] Error: {s_exc}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
