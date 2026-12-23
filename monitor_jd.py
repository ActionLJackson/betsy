#!/usr/bin/env python3
""":"
_jd_dir="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
if [ -x "$_jd_dir/.venv/bin/python" ]; then
    "$_jd_dir/.venv/bin/python" "$_jd_dir/monitor_jd.py" "$@"
else
    python3 "$_jd_dir/monitor_jd.py" "$@"
fi
return $? 2>/dev/null || exit $?
monitor_jd.py

Monitors Jonathan Davis's (JD) VSiN NHL Picks & Props — exact same architecture as
sicscore_picks.py + monitor_chao.py:
1. Scrapes or reads JD's NHL picks article (`todays_splits/jd_picks.md`) and extracts all:
   - 1+ unit plays and player props,
   - 3-star plays (usually strong edge plays),
   - 2-unit SOG (shots on goal) parlays.
2. Links each play to `sports.data` (`sport='NHL'`) and upserts into `temp.picks`
   (`expert_name='Jonathan Davis'`, `sport='NHL'`, `prop`, `sports_data_id`, `slack_message_id`).
3. Assesses JD's picks with Gemini (Gemini 4 Neon) + OpenAI (`run_pick_pipeline.py --providers openai,gemini`).
   If there is an injured or returning player mentioned in JD's game breakdown, passes that injury
   context into the AI prompt so the AI score decides how good the play is.
4. Includes any other VSiN cappers who like another play in that same game (`sports_data_id`),
   without requiring those other cappers' plays to be graded by OpenAI.
5. Posts a summary Block Kit card for each JD pick to `#hockey` (`C0BTU2YQQ3A`) with 2 CTA buttons:
   - Button 1: `💬 Read Analysis & Continue Talking to Models` (`/betsy/vsin/<mid>/analysis/#handicap-conversation-section`)
   - Button 2: `🐶 Add to Underdog` (`/betsy/underdog-bet/<mid>/`)
6. Grades JD's picks (and VSiN specialists) immediately throughout the night as games finish
   (instead of waiting until the next morning), marking sub-4.0 AI plays (`< 4.0`) as Fades
   and celebrating when all recommended picks win or the slate is performing well.
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, time as dt_time
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2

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
TARGET_URL = "https://vsin.com/nhl"
DEFAULT_CHANNEL = os.environ.get("JD_SLACK_CHANNEL", "hockey")
GOATS_CHANNEL = os.environ.get("GOATS_SLACK_CHANNEL", "goats")
HOCKEY_CHANNEL_ID = os.environ.get("HOCKEY_CHANNEL_ID", "C0BTU2YQQ3A")
VSIN_AI_SORTED_CHANNEL_ID = "C0C5KRJ2SGK"
BETSY_CHANNEL = "betsy"
STATE_FILE = REPO_DIR / "sent_jd_pick_alerts.json"
BASE_WEB_URL = os.environ.get("BETSY_BASE_URL", "https://betsy.gpt-bet.com").rstrip("/")


# Complete 32-team NHL city/nickname/abbreviation aliases (including Utah Mammoth)
NHL_TEAM_ALIASES: dict[str, list[str]] = {
    "ANA": ["anaheim", "ducks", "anaheim ducks", "ana"],
    "BOS": ["boston", "bruins", "boston bruins", "b's", "b’s", "bos"],
    "BUF": ["buffalo", "sabres", "buffalo sabres", "buf"],
    "CAR": ["carolina", "hurricanes", "carolina hurricanes", "canes", "car"],
    "CBJ": ["columbus", "blue jackets", "columbus blue jackets", "jackets", "cbj"],
    "CGY": ["calgary", "flames", "calgary flames", "cgy"],
    "CHI": ["chicago", "blackhawks", "chicago blackhawks", "hawks", "chi"],
    "COL": ["colorado", "avalanche", "colorado avalanche", "avs", "col"],
    "DAL": ["dallas", "stars", "dallas stars", "dal"],
    "DET": ["detroit", "red wings", "detroit red wings", "redwings", "wings", "det"],
    "EDM": ["edmonton", "oilers", "edmonton oilers", "edm"],
    "FLA": ["florida", "panthers", "florida panthers", "cats", "fla"],
    "LAK": ["los angeles kings", "la kings", "los angeles", "kings", "lak"],
    "MIN": ["minnesota", "wild", "minnesota wild", "minn", "min"],
    "MTL": ["montreal", "canadiens", "montreal canadiens", "habs", "mtl"],
    "NJD": ["new jersey", "devils", "new jersey devils", "njd", "nj"],
    "NSH": ["nashville", "predators", "nashville predators", "preds", "nsh"],
    "NYI": ["new york islanders", "ny islanders", "islanders", "isles", "nyi"],
    "NYR": ["new york rangers", "ny rangers", "rangers", "nyr"],
    "OTT": ["ottawa", "senators", "ottawa senators", "sens", "ott"],
    "PHI": ["philadelphia", "flyers", "philadelphia flyers", "philly", "phi"],
    "PIT": ["pittsburgh", "penguins", "pittsburgh penguins", "pens", "pit"],
    "SEA": ["seattle", "kraken", "seattle kraken", "sea"],
    "SJS": ["san jose", "sharks", "san jose sharks", "sjs"],
    "STL": ["st. louis", "st louis", "blues", "st. louis blues", "stl"],
    "TBL": ["tampa bay", "tampa", "lightning", "tampa bay lightning", "bolts", "tbl", "tb", "tam"],
    "TOR": ["toronto", "maple leafs", "toronto maple leafs", "leafs", "tor"],
    "UTA": ["utah", "mammoth", "utah mammoth", "utah hc", "utah hockey club", "uta"],
    "VAN": ["vancouver", "canucks", "vancouver canucks", "nucks", "van"],
    "VGK": ["vegas", "golden knights", "vegas golden knights", "knights", "vgk", "veg"],
    "WPG": ["winnipeg", "jets", "winnipeg jets", "wpg"],
    "WSH": ["washington", "capitals", "washington capitals", "caps", "wsh", "was"],
}

# Known NHL star/skater team mapping for player prop game resolution when team isn't in the pick line
NHL_PLAYER_TEAM_HINTS = {
    "seth jones": ["Florida", "Chicago", "Panthers", "Blackhawks"],
    "sam reinhart": ["Florida", "Panthers"],
    "reinhart": ["Florida", "Panthers"],
    "connor bedard": ["Chicago", "Blackhawks"],
    "bedard": ["Chicago", "Blackhawks"],
    "artemi panarin": ["Los Angeles", "NY Rangers", "Kings", "Rangers"],
    "panarin": ["Los Angeles", "NY Rangers", "Kings", "Rangers"],
    "macklin celebrini": ["San Jose", "Sharks"],
    "celebrini": ["San Jose", "Sharks"],
    "kiefer sherwood": ["San Jose", "Vancouver", "Sharks", "Canucks"],
    "adrian kempe": ["Los Angeles", "Kings"],
    "linus ullmark": ["Ottawa", "Senators"],
    "tage thompson": ["Buffalo", "Sabres"],
    "rasmus dahlin": ["Buffalo", "Sabres"],
    "brady tkachuk": ["Ottawa", "Senators"],
    "tim stutzle": ["Ottawa", "Senators"],
    "jake sanderson": ["Ottawa", "Senators"],
    "matthew tkachuk": ["Florida", "Panthers"],
    "aleksander barkov": ["Florida", "Panthers"],
    "jared mccann": ["Seattle", "Kraken"],
    "matty beniers": ["Seattle", "Kraken"],
    "nazem kadri": ["Calgary", "Flames"],
    "joel farabee": ["Calgary", "Philadelphia", "Flames", "Flyers"],
    "matt coronato": ["Calgary", "Flames"],
    "coronato": ["Calgary", "Flames"],
    "ryan leonard": ["Washington", "Capitals"],
    "alex ovechkin": ["Washington", "Capitals"],
    "quinn hughes": ["Minnesota", "Vancouver", "Wild", "Canucks"],
    "kirill kaprizov": ["Minnesota", "Wild"],
    "kaprizov": ["Minnesota", "Wild"],
    "matt boldy": ["Minnesota", "Wild"],
    "cole caufield": ["Montreal", "Canadiens"],
    "caufield": ["Montreal", "Canadiens"],
    "nick suzuki": ["Montreal", "Canadiens"],
    "lane hutson": ["Montreal", "Canadiens"],
    "david pastrnak": ["Boston", "Bruins"],
    "pastrnak": ["Boston", "Bruins"],
    "connor mcdavid": ["Edmonton", "Oilers"],
    "mcdavid": ["Edmonton", "Oilers"],
    "leon draisaitl": ["Edmonton", "Oilers"],
    "draisaitl": ["Edmonton", "Oilers"],
    "evan bouchard": ["Edmonton", "Oilers"],
    "nathan mackinnon": ["Colorado", "Avalanche"],
    "mackinnon": ["Colorado", "Avalanche"],
    "cale makar": ["Colorado", "Avalanche"],
    "artturi lehkonen": ["Colorado", "Avalanche"],
    "auston matthews": ["Toronto", "Maple Leafs"],
    "william nylander": ["Toronto", "Maple Leafs"],
    "matthew knies": ["Toronto", "Maple Leafs"],
    "jack hughes": ["New Jersey", "Devils"],
    "jesper bratt": ["New Jersey", "Devils"],
    "nico hischier": ["New Jersey", "Devils"],
    "pavel buchnevich": ["St. Louis", "Blues"],
    "buchnevich": ["St. Louis", "Blues"],
    "robert thomas": ["St. Louis", "Blues"],
    "clayton keller": ["Utah", "Mammoth"],
    "nick schmaltz": ["Utah", "Mammoth"],
    "josh doan": ["Utah", "Buffalo", "Mammoth", "Sabres"],
    "jackson lacombe": ["Anaheim", "Ducks"],
    "lacombe": ["Anaheim", "Ducks"],
    "cutter gauthier": ["Anaheim", "Ducks"],
    "leo carlsson": ["Anaheim", "Ducks"],
    "nikita kucherov": ["Tampa Bay", "Lightning"],
    "kucherov": ["Tampa Bay", "Lightning"],
    "brayden point": ["Tampa Bay", "Lightning"],
    "jake guentzel": ["Tampa Bay", "Lightning"],
    "kyle connor": ["Winnipeg", "Jets"],
    "mark scheifele": ["Winnipeg", "Jets"],
    "gabriel vilardi": ["Winnipeg", "Jets"],
    "neal pionk": ["Winnipeg", "Jets"],
    "filip forsberg": ["Nashville", "Predators"],
    "zach werenski": ["Columbus", "Blue Jackets"],
    "kent johnson": ["Columbus", "Blue Jackets"],
    "brock boeser": ["Vancouver", "Canucks"],
    "elias pettersson": ["Vancouver", "Canucks"],
    "travis konecny": ["Philadelphia", "Flyers"],
    "matvei michkov": ["Philadelphia", "Flyers"],
    "owen tippett": ["Philadelphia", "Flyers"],
    "alexis lafreniere": ["NY Rangers", "Rangers"],
}


def load_state() -> dict:
    if STATE_FILE.is_file():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[monitor_jd] Warning reading {STATE_FILE}: {exc}")
    return {"pick_alerts": {}, "thread_summaries": {}, "betsy_summaries": {}, "article_threads": {}}


def save_state(state: dict) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    except Exception as exc:
        print(f"[monitor_jd] Warning saving {STATE_FILE}: {exc}")


def is_jd_active_hours(now_dt=None) -> bool:
    """
    Returns True if current time is within 11:00 AM to 11:55 PM EST/EDT (extended so
    immediate nightly grading can run as games finish).
    """
    now_est = now_dt or datetime.now(ZoneInfo("America/New_York"))
    return dt_time(11, 0) <= now_est.time() <= dt_time(23, 55)


def generate_jd_mid(sport: str, pick_text: str, date_str: str) -> int:
    """
    Deterministic positive 31-bit integer mid for `temp.picks` in the 920_000_000..989_999_999 range.
    """
    norm_pick = re.sub(r"\s+", " ", (pick_text or "").strip().lower())
    key = f"jd|{sport.upper()}|{date_str}|{norm_pick}"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return 920_000_000 + (int(digest[:12], 16) % 70_000_000)


# ---------------------------------------------------------------------------
# Browser Scraping Helpers (Preserved for Live VSiN NHL Article Detection)
# ---------------------------------------------------------------------------

def get_or_open_jd_tab(driver):
    try:
        handles = driver.window_handles
    except Exception as exc:
        print(f"Error querying window handles: {exc}")
        return None

    for handle in handles:
        try:
            driver.switch_to.window(handle)
            if "vsin.com/nhl" in (driver.current_url or ""):
                return handle
        except Exception:
            continue

    for handle in handles:
        try:
            driver.switch_to.window(handle)
            url = driver.current_url or ""
            if "betting-splits" not in url and not url.startswith("chrome://"):
                return handle
        except Exception:
            continue

    try:
        driver.switch_to.new_window("tab")
        return driver.current_window_handle
    except Exception:
        return driver.current_window_handle


def close_jd_tab(driver, jd_handle=None):
    if not driver:
        return
    try:
        handles = driver.window_handles
        if len(handles) <= 1:
            return
        if jd_handle and jd_handle in driver.window_handles:
            try:
                driver.switch_to.window(jd_handle)
                driver.close()
            except Exception:
                pass
        for handle in list(driver.window_handles):
            if len(driver.window_handles) <= 1:
                break
            try:
                driver.switch_to.window(handle)
                url = driver.current_url or ""
                if ("vsin.com/nhl" in url or ("vsin.com" in url and "betting-splits" not in url)) and not url.startswith("chrome://"):
                    driver.close()
            except Exception:
                continue
        remaining = driver.window_handles
        if remaining:
            driver.switch_to.window(remaining[0])
    except Exception as e:
        print(f"Error during JD tab cleanup: {e}")


def get_latest_blog_url(driver):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    from vsin_captcha_guard import (
        check_driver_for_vsin_captcha,
        enforce_vsin_rate_limit,
        inspect_open_vsin_tabs_passively,
        is_vsin_captcha_tripped,
    )

    if is_vsin_captcha_tripped() or inspect_open_vsin_tabs_passively(driver, caller="monitor_jd.py"):
        print("🛑 [monitor_jd] VSiN CAPTCHA tripwire is active; skipping vsin.com/nhl navigation.")
        return None

    current_url = getattr(driver, "current_url", "") or ""
    if "betting-splits" in current_url:
        get_or_open_jd_tab(driver)
    enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_jd.py (vsin.com/nhl)")
    driver.get(TARGET_URL)
    if check_driver_for_vsin_captcha(driver, caller="monitor_jd.py", context_url=TARGET_URL):
        return None
    try:
        WebDriverWait(driver, 30).until(
            EC.presence_of_element_located((By.CLASS_NAME, "td-main-content-wrap"))
        )
        if check_driver_for_vsin_captcha(driver, caller="monitor_jd.py", context_url=TARGET_URL):
            return None
        h3_elements = driver.find_elements(
            By.XPATH,
            "//h3[contains(@class, 'entry-title') or contains(@class, 'td-module-title')]/a",
        )
        for elem in h3_elements:
            try:
                href = (elem.get_attribute("href") or "").strip()
                if not href or not href.startswith("https://vsin.com/nhl/") or href in ("https://vsin.com/nhl/", "https://vsin.com/nhl"):
                    continue
                if "/page/" in href or "/category/" in href or "/tag/" in href:
                    continue
                if any(ex in href for ex in ("vegas-odds", "betting-splits", "injury-report", "power-ratings", "games")):
                    continue
                text = (elem.text or "").strip().lower()
                title = (elem.get_attribute("title") or "").strip().lower()
                keywords = ("pick", "prediction", "best bet", "preview")
                if any(kw in text or kw in title or kw in href.lower() for kw in keywords):
                    return href
            except Exception:
                continue
        return None
    except Exception as e:
        print(f"Error finding latest blog: {e}")
        return None


_UNICODE_FRACTIONS: dict[str, float] = {
    "½": 0.5,
    "¼": 0.25,
    "¾": 0.75,
    "⅓": 1.0 / 3.0,
    "⅔": 2.0 / 3.0,
    "⅛": 0.125,
    "⅜": 0.375,
    "⅝": 0.625,
    "⅞": 0.875,
}

# Matches any integer, decimal, mixed fraction (`1½`, `1 ½`, `1 1/2`), or pure fraction (`½`, `1/2`, `.25`)
_JD_AMOUNT_PATTERN = (
    r"(?:\d+\s*[½¼¾⅓⅔⅛⅜⅝⅞]|\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?|\.\d+|[½¼¾⅓⅔⅛⅜⅝⅞])"
)

_JD_DASH_UNIT_RE = re.compile(
    rf"[–—―\-]\s*({_JD_AMOUNT_PATTERN})\s*(?:units?|u)\b(.*)$",
    re.IGNORECASE,
)
_JD_PAREN_UNIT_RE = re.compile(
    rf"\(\s*(?:[+-]\d{{3,4}}\s*,\s*)?({_JD_AMOUNT_PATTERN})\s*(?:units?|u)\s*\)\s*$",
    re.IGNORECASE,
)
_JD_TRAILING_UNIT_RE = re.compile(
    rf"(?<=\))\s*({_JD_AMOUNT_PATTERN})\s*(?:units?|u)\b(.*)$",
    re.IGNORECASE,
)


def _parse_amount_token(raw_amt: str) -> float | None:
    if not raw_amt:
        return None
    s = raw_amt.strip()
    if s in _UNICODE_FRACTIONS:
        return round(_UNICODE_FRACTIONS[s], 4)
    for uf, val in _UNICODE_FRACTIONS.items():
        if uf in s:
            whole_str = s.replace(uf, "").strip()
            whole = float(whole_str) if whole_str else 0.0
            return round(whole + val, 4)
    m_mixed = re.match(r"^(\d+)\s+(\d+)/(\d+)$", s)
    if m_mixed and int(m_mixed.group(3)) != 0:
        return round(float(m_mixed.group(1)) + float(m_mixed.group(2)) / float(m_mixed.group(3)), 4)
    m_frac = re.match(r"^(\d+)/(\d+)$", s)
    if m_frac and int(m_frac.group(2)) != 0:
        return round(float(m_frac.group(1)) / float(m_frac.group(2)), 4)
    try:
        if s.startswith("."):
            s = "0" + s
        return round(float(s), 4)
    except ValueError:
        return None


def _clean_html_entities(text: str) -> str:
    if not text:
        return ""
    return (
        text.replace("&#8211;", "–")
        .replace("&#8212;", "—")
        .replace("&ndash;", "–")
        .replace("&mdash;", "—")
        .replace("&nbsp;", " ")
        .replace("\xa0", " ")
    )


def parse_jd_unit_marker(text: str) -> tuple[float | None, str, str]:
    """
    Detects JD's unit bet sizing marker in `text` across all formats:
    - `– 1 unit`, `– 1.5 units`, `– 2 units`, `– 4 units`
    - `– 1½ units`, `– 1 ½ units`, `– 1¼ units`, `– 2½ units`, `– 1 1/2 units`
    - `– ½ unit`, `– ¼ unit`, `– .10 units`
    - `— 2 units` (em-dash), `(2 units)`, `(+140, 1.5u)`, `(+140) 2u`
    - Inline trailing notes after units (`Flames TT Over 3.5 (+108) – 1 unit —Ducks given up 4+...`).
    Returns `(units_float_or_None, core_play_without_units, trailing_note)`.
    """
    clean = _clean_html_entities(text or "").strip()
    if not clean:
        return None, "", ""

    for rx in (_JD_DASH_UNIT_RE, _JD_TRAILING_UNIT_RE):
        m = rx.search(clean)
        if m:
            val = _parse_amount_token(m.group(1))
            if val is not None and 0.0 < val <= 25.0:
                before = clean[: m.start()].strip()
                before = re.sub(r"\s*[–—―\-]\s*$", "", before).strip()
                after = re.sub(r"^[\s–—―\-:;,.]+", "", (m.group(2) or "")).strip()
                return val, before, after

    m_p = _JD_PAREN_UNIT_RE.search(clean)
    if m_p:
        val = _parse_amount_token(m_p.group(1))
        if val is not None and 0.0 < val <= 25.0:
            # Preserve American odds if written as `(+140, 0.5u)`
            m_odds_inside = re.search(r"\(\s*([+-]\d{3,4})\s*,", m_p.group(0))
            before = clean[: m_p.start()].strip()
            if m_odds_inside:
                before = f"{before} ({m_odds_inside.group(1)})".strip()
            return val, before, ""

    return None, clean, ""


def extract_jd_units(pick_text: str, extra_meta: dict | None = None, default: float = 1.0) -> float:
    """
    Extracts JD's unit stake from `extra_meta['units']` or bracketed tags in `pick_text`
    (`[4u Play]`, `[4u SOG Parlay]`, `[2u Play]`, `[2u SOG Parlay]`, `[1.5u Play]`, `[1.25u]`, `[1u]`).
    """
    if extra_meta and extra_meta.get("units") is not None:
        try:
            return float(extra_meta["units"])
        except (TypeError, ValueError):
            pass
    pt = pick_text or ""
    m_br = re.search(r"\[[^\]]*?(\d+(?:\.\d+)?)u\b", pt, re.IGNORECASE)
    if m_br:
        try:
            return float(m_br.group(1))
        except ValueError:
            pass
    u_parsed, _, _ = parse_jd_unit_marker(pt)
    if u_parsed is not None:
        return u_parsed
    return default


def extract_picks_from_html(html: str, include_commentary: bool = True) -> str:
    """
    Extracts JD's structured `_Matchup:_`, `_Commentary:_`, and `*PICKS:*` markdown directly
    from raw WordPress article HTML via BeautifulSoup (works without Chrome/Playwright).
    """
    from bs4 import BeautifulSoup

    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    elements = soup.select(
        ".td-post-content h2, .td-post-content h3, .td-post-content h4, .td-post-content p, .td-post-content li"
    )
    if not elements:
        elements = soup.find_all("p")

    content_output: list[str] = []
    for el in elements:
        text = _clean_html_entities(el.get_text("\n", strip=True) or "").strip()
        if not text:
            continue
        lower_text = text.lower()
        tag = (el.name or "p").lower()
        if tag in ("h2", "h3", "h4"):
            if " at " in lower_text or " vs" in lower_text:
                content_output.append(f"_Matchup:_ {text}")
            elif include_commentary and not text.startswith("VSiN"):
                content_output.append(f"_Commentary:_ {text}")
            continue

        has_unit_marker = any(
            parse_jd_unit_marker(sub_ln.strip())[0] is not None
            for sub_ln in text.splitlines()
            if sub_ln.strip()
        )
        is_pick_item = (
            tag == "li"
            or "predictions and best bets" in lower_text
            or "predictions & best bets" in lower_text
            or "expert picks" in lower_text
            or lower_text.startswith("best bets")
            or has_unit_marker
        )
        if is_pick_item:
            content_output.append(f"*PICKS:* {text}")
        elif include_commentary:
            if (len(text) > 35 or " at " in lower_text or " vs" in lower_text) and not text.startswith("VSiN"):
                content_output.append(f"_Commentary:_ {text}")
    return "\n\n".join(content_output)


def fetch_latest_jd_article_http(include_commentary: bool = True) -> dict | None:
    """
    Fast, cookie-aware HTTP fetcher for `https://vsin.com/nhl/` + JD's latest picks article.
    Returns `{"url": str, "modified_time": str, "picks_md": str, "content_hash": str}` or None
    if plain HTTP is challenged/unavailable (so caller can fall back to Playwright/Selenium).
    """
    import pickle
    import requests
    from bs4 import BeautifulSoup
    from vsin_captcha_guard import enforce_vsin_rate_limit, is_vsin_captcha_tripped

    if is_vsin_captcha_tripped(probe_chrome=True, caller="monitor_jd.py"):
        print("🛑 [monitor_jd] VSiN CAPTCHA tripwire is active; skipping HTTP fetch.")
        return None

    sess = requests.Session()
    sess.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    loaded_via_pool = False
    try:
        from vsin_cookie_pool import apply_vsin_cookies_to_session

        loaded_via_pool = bool(
            apply_vsin_cookies_to_session(sess, REPO_DIR, rotate=True, caller="monitor_jd")
        )
    except Exception:
        loaded_via_pool = False

    if not loaded_via_pool:
        cookie_pkl = REPO_DIR / "vsin_cookies.pkl"
        if cookie_pkl.is_file():
            try:
                for c in pickle.loads(cookie_pkl.read_bytes()):
                    if isinstance(c, dict) and c.get("name") and c.get("value"):
                        sess.cookies.set(c["name"], c["value"], domain=c.get("domain", ".vsin.com"))
            except Exception:
                pass

    try:
        enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_jd.py (http-list)")
        r_idx = sess.get(TARGET_URL, timeout=20)
        if r_idx.status_code != 200 or "td-main-content-wrap" not in r_idx.text:
            return None
        soup_idx = BeautifulSoup(r_idx.text, "html.parser")
        latest_url = None
        for a_el in soup_idx.select("h3.entry-title a, h3.td-module-title a"):
            href = (a_el.get("href") or "").strip()
            if not href or not href.startswith("https://vsin.com/nhl/") or href in ("https://vsin.com/nhl/", "https://vsin.com/nhl"):
                continue
            if "/page/" in href or "/category/" in href or "/tag/" in href:
                continue
            if any(ex in href for ex in ("vegas-odds", "betting-splits", "injury-report", "power-ratings", "games")):
                continue
            txt = (a_el.get_text(" ", strip=True) or "").lower()
            ttl = (a_el.get("title") or "").lower()
            if any(kw in txt or kw in ttl or kw in href.lower() for kw in ("pick", "prediction", "best bet", "preview")):
                latest_url = href
                break
        if not latest_url:
            return None

        enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_jd.py (http-article)")
        r_art = sess.get(latest_url, timeout=20)
        if r_art.status_code != 200 or "td-post-content" not in r_art.text:
            return None
        soup_art = BeautifulSoup(r_art.text, "html.parser")
        mod_el = soup_art.select_one("meta[property='article:modified_time']") or soup_art.select_one("meta[property='article:published_time']")
        mod_time = (mod_el.get("content") or "").strip() if mod_el else ""
        picks_md = extract_picks_from_html(r_art.text, include_commentary=include_commentary)
        if not picks_md:
            return None
        c_hash = hashlib.md5(picks_md.encode("utf-8", errors="ignore")).hexdigest()
        return {
            "url": latest_url,
            "modified_time": mod_time,
            "picks_md": picks_md,
            "content_hash": c_hash,
        }
    except Exception as http_exc:
        print(f"[monitor_jd] HTTP fetch note (will fall back to browser if needed): {http_exc}")
        return None


def extract_picks(driver, include_commentary=True):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    content_output = []
    WebDriverWait(driver, 30).until(EC.presence_of_element_located((By.CLASS_NAME, "td-post-sharing-bottom")))
    elements = driver.find_elements(
        By.CSS_SELECTOR,
        ".td-post-content h2, .td-post-content h3, .td-post-content h4, .td-post-content p, .td-post-content li",
    )
    if not elements:
        elements = driver.find_elements(By.TAG_NAME, "p")
    for el in elements:
        text = _clean_html_entities(el.text or "").strip()
        if not text:
            continue
        lower_text = text.lower()
        tag = (el.tag_name or "p").lower()
        if tag in ("h2", "h3", "h4"):
            if " at " in lower_text or " vs" in lower_text:
                content_output.append(f"_Matchup:_ {text}")
            elif include_commentary and not text.startswith("VSiN"):
                content_output.append(f"_Commentary:_ {text}")
            continue

        has_unit_marker = any(
            parse_jd_unit_marker(sub_ln.strip())[0] is not None
            for sub_ln in text.splitlines()
            if sub_ln.strip()
        )
        is_pick_item = (
            tag == "li"
            or "predictions and best bets" in lower_text
            or "predictions & best bets" in lower_text
            or "expert picks" in lower_text
            or lower_text.startswith("best bets")
            or has_unit_marker
        )
        if is_pick_item:
            content_output.append(f"*PICKS:* {text}")
        elif include_commentary:
            if (len(text) > 35 or " at " in lower_text or " vs" in lower_text) and not text.startswith("VSiN"):
                content_output.append(f"_Commentary:_ {text}")
    return "\n\n".join(content_output)


# ---------------------------------------------------------------------------
# Parsing JD's 1+ Unit Plays, Props, 3-Star Plays, SOG Parlays & <1u Sprinkles
# ---------------------------------------------------------------------------

def _get_nhl_aliases_for_team(team_name: str) -> list[str]:
    low = (team_name or "").strip().lower()
    if not low:
        return []
    out = {low}
    for code, aliases in NHL_TEAM_ALIASES.items():
        if low == code.lower() or any(low == a or a in low or low in a for a in aliases if len(a) >= 4):
            out.update(aliases)
            out.add(code.lower())
    return sorted(out, key=len, reverse=True)


def _matches_any_nhl_team(text: str) -> bool:
    low = re.sub(r"\([^)]*\)", "", (text or "").lower()).strip()
    if not low:
        return False
    for aliases in NHL_TEAM_ALIASES.values():
        for a in aliases:
            if len(a) >= 4 and re.search(rf"\b{re.escape(a)}\b", low):
                return True
    return False


_MATCHUP_HEADER_RE = re.compile(
    r"^(?:_Matchup:_\s*|_Commentary:_\s*)?"
    r"(?:"
    r"([A-Za-z .'\-]+?)\s*\([+-]\d+\)\s+(?:at|vs\.?)\s+([A-Za-z .'\-]+?)\s*\([+-]\d+\)"
    r"|([A-Za-z .'\-]+?\s+(?:vs\.?|at)\s+[A-Za-z .'\-]+?)\s*[–—\-]\s*(?:Total|\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?)"
    r")",
    re.IGNORECASE,
)
_PLAIN_MATCHUP_RE = re.compile(
    r"^(?:_Matchup:_\s*|_Commentary:_\s*)?([A-Za-z .'\-]{3,35}?)\s+(?:at|vs\.?)\s+([A-Za-z .'\-]{3,35}?)\s*$",
    re.IGNORECASE,
)


def _extract_matchup_header(line: str) -> str | None:
    clean = _clean_html_entities(line or "").strip()
    if not clean or clean.startswith("*PICKS:*"):
        return None
    if parse_jd_unit_marker(clean)[0] is not None:
        return None
    m_hdr = _MATCHUP_HEADER_RE.search(clean)
    if m_hdr:
        if m_hdr.group(1) and m_hdr.group(2):
            return f"{m_hdr.group(1).strip()} at {m_hdr.group(2).strip()}"
        return re.sub(r"^(?:_Matchup:_|_Commentary:_)\s*", "", m_hdr.group(3) or "").strip()

    if len(clean) <= 95:
        m_plain = _PLAIN_MATCHUP_RE.match(clean)
        if m_plain:
            side_a = m_plain.group(1).strip()
            side_b = m_plain.group(2).strip()
            if _matches_any_nhl_team(side_a) and _matches_any_nhl_team(side_b):
                return f"{side_a} at {side_b}"
    return None


def _normalize_jd_leg(leg: str) -> str:
    s = leg.lower().replace("½", ".5").replace("¼", ".25").replace("¾", ".75")
    # Remove trailing American odds or non-odds parenthesized team hints like `(Washington)`, `(Minn)`
    s = re.sub(r"\(\s*[+-]?\d+(?:/\d+)?\s*\)", " ", s)
    s = re.sub(r"\(\s*[a-z .'\-]+\s*\)", " ", s)
    s = re.sub(r"\bshots\s+on\s+goal\b|\bshots\b", "sog", s)
    s = re.sub(r"\bmoney\s+line\b", "ml", s)
    s = re.sub(r"\bassists\b", "assist", s)
    s = re.sub(r"\bpoints\b", "point", s)
    s = re.sub(r"\bgoals\b", "goal", s)
    s = re.sub(r"(?<!\d)(?<!\+)\b(assist|point)\b", r"1+ \1", s)
    s = re.sub(r"\s+", " ", s).strip()
    # Canonicalize `<First> <Last> <N+ stat>` -> `<last> <N+ stat>` so `Leonard 2+ SOG` == `Ryan Leonard 2+ SOG`
    m_skater = re.match(r"^([a-z.'\-]+(?:\s+[a-z.'\-]+)+?)\s+(\d+\+\s*(?:sog|assist|point|goal).*)$", s)
    if m_skater:
        name_part = m_skater.group(1).strip()
        if not _matches_any_nhl_team(name_part) and " and " not in name_part:
            last_tok = name_part.split()[-1]
            s = f"{last_tok} {m_skater.group(2).strip()}"
    return s


def _normalize_jd_play_key(core_play: str, current_matchup: str = "") -> str:
    base = _clean_html_entities(core_play or "").strip()
    if "/" in base and not re.search(r"\b1st\s+goal/1st\s+period\b", base, re.IGNORECASE):
        raw_legs = [lg.strip() for lg in base.split("/") if lg.strip()]
        if len(raw_legs) >= 2:
            norm_legs = sorted(_normalize_jd_leg(lg) for lg in raw_legs)
            return " // ".join(norm_legs)

    norm_single = _normalize_jd_leg(base)
    # Disambiguate bare game/period totals (`Over 6 (-120)`, `1st period Over 1.5`) across different games
    if current_matchup and re.match(
        r"^(?:(?:1st|first|2nd|second|3rd|third)[-\s]+period\s+)?(?:over|under|regulation\s+draw)\b",
        norm_single,
        re.IGNORECASE,
    ):
        return f"{current_matchup.lower().strip()} :: {norm_single}"
    return norm_single


def _format_jd_unit_tags(units: float, is_three_star: bool, is_sog_parlay: bool) -> list[str]:
    tags: list[str] = []
    if is_three_star:
        tags.append("3 Stars")
    if is_sog_parlay:
        tags.append(f"{units:g}u SOG Parlay")
    elif units > 1.0:
        tags.append(f"{units:g}u Play")
    else:
        tags.append(f"{units:g}u")
    return tags


def extract_injury_notes(commentary: str) -> str:
    """
    Scans JD's game commentary for injured or returning player notes
    (e.g., '(injured) Linus Ullmark', 'Adrian Kempe back in the lineup').
    """
    if not commentary:
        return ""
    notes = []
    sentences = re.split(r"(?<=[.!?])\s+|\n+", commentary)
    injury_pattern = re.compile(
        r"\b(?:injur\w*|back in the lineup|out of the lineup|day-to-day|questionable|ir\b|ltir\b|game-time decision|hurt|absence|missing)\b",
        re.IGNORECASE,
    )
    for sent in sentences:
        clean_s = re.sub(r"^(?:_Commentary:_|_Matchup:_)\s*", "", sent).strip()
        if injury_pattern.search(clean_s):
            notes.append(clean_s)
    return " | ".join(notes[:2])


def _parse_all_jd_markdown_entries(md_text: str) -> tuple[list[dict], list[dict]]:
    """
    Internal single-pass parser over `jd_picks.md` returning `(official_1u_plus_picks, sub_1u_picks)`.
    - `official_1u_plus_picks`: ALL plays with `units >= 1.0` (`1u`, `1.25u`, `1.5u`, `2u`, `3u`, `4u`, etc.)
      plus any 3-star plays.
    - `sub_1u_picks`: ALL sprinkle plays with `0 < units < 1.0` (`0.5u`, `0.25u`, `0.10u`, `0.75u`)
      not already in `official_1u_plus_picks`.
    """
    if not md_text:
        return [], []

    raw_lines = [_clean_html_entities(ln).strip() for ln in md_text.splitlines() if ln.strip()]
    current_matchup = ""
    current_commentary: list[str] = []
    in_picks_block = False
    official_by_key: dict[str, dict] = {}
    sub_1u_by_key: dict[str, dict] = {}

    stars_re = re.compile(r"(?:\b(\d+)\s*[-\s]?stars?\b|\*{3})", re.IGNORECASE)

    for line in raw_lines:
        hdr = _extract_matchup_header(line)
        if hdr:
            current_matchup = hdr
            current_commentary = [line]
            in_picks_block = False
            continue

        stripped_check = re.sub(r"^(?:\*PICKS:\*|_Commentary:_|_Matchup:_)\s*", "", line).strip()
        line_units, core_candidate, trailing_note = parse_jd_unit_marker(stripped_check)
        m_s_probe = stars_re.search(stripped_check)
        looks_like_pick_with_units = (
            line_units is not None
            and len(core_candidate) <= 165
            and not stripped_check.lower().startswith(("for more pro picks", "who does the betting public", "subscribe to vsin"))
        )

        if (
            (line.startswith("_Commentary:_") and not looks_like_pick_with_units)
            or (not line.startswith("*PICKS:*") and not looks_like_pick_with_units and not m_s_probe and len(line) > 65)
        ):
            if in_picks_block:
                current_commentary = []
                in_picks_block = False
            current_commentary.append(line)
            continue

        if line.startswith("*PICKS:*"):
            in_picks_block = True
        clean_line = stripped_check
        low_clean = clean_line.lower()
        if (
            low_clean.startswith("nhl predictions and best bets")
            or low_clean.startswith("nhl predictions & best bets")
            or low_clean.startswith("here are tonight")
            or low_clean in ("best bets:", "best bets")
        ):
            in_picks_block = True
            continue

        m_s = m_s_probe
        if line_units is None and not m_s:
            continue

        units = line_units if line_units is not None else 1.0
        stars = (
            3
            if (m_s and (m_s.group(0) == "***" or m_s.group(1) == "3"))
            else (int(m_s.group(1)) if (m_s and m_s.group(1)) else 0)
        )

        core_play = core_candidate.strip() if line_units is not None else clean_line.strip()
        core_play = re.sub(r"\s*[–—―\-]\s*$", "", core_play).strip()
        if not core_play:
            continue

        # If bare total like `Over 6 (-120)` has no team/player name, attach short matchup label when available
        if (
            current_matchup
            and not _matches_any_nhl_team(core_play)
            and re.match(
                r"^(?:(?:1st|first|2nd|second|3rd|third)[-\s]+period\s+)?(?:over|under)\s+\d",
                core_play,
                re.IGNORECASE,
            )
        ):
            m_sides = re.split(r"\s+(?:at|vs\.?)\s+", current_matchup, maxsplit=1, flags=re.IGNORECASE)
            if len(m_sides) == 2:
                core_play = f"{m_sides[0].strip()}/{m_sides[1].strip()} {core_play}"

        is_sog_parlay = bool(
            "/" in core_play
            and re.search(r"\bshots\b|\bsog\b", core_play, re.IGNORECASE)
            and units >= 1.5
        )
        is_three_star = (stars >= 3) or ("3 star" in clean_line.lower()) or ("3-star" in clean_line.lower())
        is_qualifying_official = (units >= 1.0) or is_three_star

        norm_key = _normalize_jd_play_key(core_play, current_matchup=current_matchup)
        lower_core = core_play.lower()
        is_prop = bool(
            is_sog_parlay
            or re.search(
                r"\b(?:assist|assists|point|points|shot|shots|sog|saves|goal|goals|blocked|anytime)\b",
                lower_core,
            )
        ) and not bool(
            re.search(r"\bteam\s+total\b|\bgame\s+goal\b|\b1st\s+goal/1st\s+period\b|\ball\s+teams\s+to\s+score\b", lower_core)
        )

        comm_parts = [re.sub(r"^(?:_Commentary:_|_Matchup:_)\s*", "", c).strip() for c in current_commentary]
        if trailing_note:
            comm_parts.append(trailing_note)
        comm_text = " ".join(p for p in comm_parts if p)
        inj_note = extract_injury_notes(comm_text)

        target_dict = official_by_key if is_qualifying_official else sub_1u_by_key

        if norm_key in target_dict:
            existing = target_dict[norm_key]
            if current_matchup and not existing.get("matchup_hint"):
                existing["matchup_hint"] = current_matchup
            if comm_text and len(comm_text) > len(existing.get("commentary", "")):
                existing["commentary"] = comm_text
            if inj_note and not existing.get("injury_note"):
                existing["injury_note"] = inj_note
            has_odds_new = bool(re.search(r"\([+-]\d{3,4}\)", core_play))
            has_odds_old = bool(re.search(r"\([+-]\d{3,4}\)", existing["core_play"]))
            upgraded_units = units > existing["units"]
            if upgraded_units or (has_odds_new and not has_odds_old):
                if has_odds_new or not has_odds_old:
                    existing["core_play"] = core_play
                existing["units"] = max(existing["units"], units)
                existing["is_sog_parlay"] = existing["is_sog_parlay"] or is_sog_parlay
                existing["is_three_star"] = existing["is_three_star"] or is_three_star
                tags = _format_jd_unit_tags(
                    existing["units"], existing["is_three_star"], existing["is_sog_parlay"]
                )
                existing["pick_text"] = f"{existing['core_play']} [{', '.join(tags)}]"
        else:
            tags = _format_jd_unit_tags(units, is_three_star, is_sog_parlay)
            target_dict[norm_key] = {
                "raw_line": clean_line,
                "core_play": core_play,
                "pick_text": f"{core_play} [{', '.join(tags)}]",
                "units": units,
                "stars": stars,
                "is_three_star": is_three_star,
                "is_sog_parlay": is_sog_parlay,
                "is_prop": is_prop,
                "matchup_hint": current_matchup,
                "commentary": comm_text,
                "injury_note": inj_note,
            }

    # Ensure no sub-1u entry duplicates an official >=1u play
    for k in list(sub_1u_by_key.keys()):
        if k in official_by_key:
            del sub_1u_by_key[k]

    return list(official_by_key.values()), list(sub_1u_by_key.values())


def parse_jd_markdown_picks(md_text: str) -> list[dict]:
    """
    Parses JD's markdown article (`todays_splits/jd_picks.md`) and extracts ALL qualifying plays:
    - All 1+ unit plays and props (`>= 1.0` units: `1u`, `1.25u`, `1.5u`, `2u`, `2.5u`, `3u`, `4u`, etc.),
    - 3-star plays (`3 star`, `3-star`, `***`),
    - Multi-unit SOG parlays (`2+ shots/... – 2 units`, `4 units`, etc.).
    Deduplicates plays while attaching the matchup header, game commentary, and injury notes.
    """
    official, _ = _parse_all_jd_markdown_entries(md_text)
    return official


def parse_jd_sub_1u_picks(md_text: str) -> list[dict]:
    """
    Extracts JD's sub-1-unit (`0 < units < 1.0`, e.g. `0.5u`, `0.25u`, `0.10u`) plays
    for evaluating Betsy's favorite market-aligned `<1u` sprinkles.
    """
    _, sub_1u = _parse_all_jd_markdown_entries(md_text)
    return sub_1u


def resolve_jd_nhl_side(
    pick_text: str,
    away_team: str,
    home_team: str,
    commentary: str = "",
) -> str | None:
    """
    Determines whether a JD NHL pick or skater prop belongs to `'away'` or `'home'`
    in `away_team @ home_team` using:
    1. Direct NHL team/city/nickname aliases in `pick_text` (including `(Minn)`, `(Washington)`, `Habs`, `B's`, `Mammoth`),
    2. `NHL_PLAYER_TEAM_HINTS` for known NHL skaters,
    3. JD's own game `commentary` sentences mentioning the skater (both direct affiliation
       like `"Boston's David Pastrnak"` / `"the Habs Cole Caufield"` AND opponent inversion
       like `"Robert Thomas has an assist in five of the last six games against Utah"` -> `away`).
    Returns `'away'`, `'home'`, or `None` if ambiguous.
    """
    aw_aliases = _get_nhl_aliases_for_team(away_team)
    hm_aliases = _get_nhl_aliases_for_team(home_team)
    if not aw_aliases and not hm_aliases:
        return None

    clean_pt = re.sub(r"\s*\[.*?\]\s*$", "", pick_text or "").strip().lower()

    def _alias_in_text(aliases: list[str], txt: str) -> bool:
        for a in aliases:
            if len(a) <= 2:
                continue
            if re.search(rf"(?<![a-z]){re.escape(a)}(?![a-z])", txt):
                return True
        return False

    # 1. Direct team mention in pick_text (only if single side mentioned, not `Sharks/Kings Over 6`)
    aw_in_pt = _alias_in_text(aw_aliases, clean_pt)
    hm_in_pt = _alias_in_text(hm_aliases, clean_pt)
    if aw_in_pt and not hm_in_pt:
        return "away"
    if hm_in_pt and not aw_in_pt:
        return "home"

    # 2. Known NHL skater lookup
    for player_key, team_hints in NHL_PLAYER_TEAM_HINTS.items():
        if re.search(rf"\b{re.escape(player_key)}\b", clean_pt):
            th_low = " ".join(team_hints).lower()
            aw_match = _alias_in_text(aw_aliases, th_low)
            hm_match = _alias_in_text(hm_aliases, th_low)
            if aw_match and not hm_match:
                return "away"
            if hm_match and not aw_match:
                return "home"

    # 3. Parse JD's game commentary sentences mentioning the skater's last name
    if commentary:
        m_name = re.match(r"^([A-Za-z.'\-]+(?:\s+[A-Za-z.'\-]+)?)", clean_pt)
        if m_name:
            cand_tokens = [t.lower() for t in m_name.group(1).split() if len(t) >= 4]
            last_tok = cand_tokens[-1] if cand_tokens else ""
            if last_tok and last_tok not in ("over", "under", "first", "period", "team", "total"):
                opp_prep_re = re.compile(
                    r"\b(?:against|versus|vs\.?|facing|faced|visits?\s+to|meetings?\s+with)\s+(?:the\s+)?([A-Za-z .'\-]{3,28})",
                    re.IGNORECASE,
                )
                for sent in re.split(r"(?<=[.!?])\s+|\n+", commentary):
                    s_low = sent.lower()
                    if last_tok not in s_low:
                        continue
                    # Check opponent inversion (`against Utah`, `versus Boston`, `faced the Canadiens`)
                    for m_opp in opp_prep_re.finditer(s_low):
                        opp_frag = m_opp.group(1).lower()
                        opp_is_aw = _alias_in_text(aw_aliases, opp_frag)
                        opp_is_hm = _alias_in_text(hm_aliases, opp_frag)
                        if opp_is_hm and not opp_is_aw:
                            return "away"
                        if opp_is_aw and not opp_is_hm:
                            return "home"
                    # Strip opponent clauses and check direct team mention in same sentence
                    stripped_sent = opp_prep_re.sub("", s_low)
                    s_aw = _alias_in_text(aw_aliases, stripped_sent)
                    s_hm = _alias_in_text(hm_aliases, stripped_sent)
                    if s_aw and not s_hm:
                        return "away"
                    if s_hm and not s_aw:
                        return "home"

    return None


def resolve_jd_game_link(cur, pick_info: dict, target_date: str | None = None) -> int | None:
    """
    Resolves `sports.data.id` for a JD NHL pick using:
    1. Exact `target_date` NHL games in `sports.data` matched against `matchup_hint`,
       parenthesized team hints `(Washington)` / `(Minn)`, `NHL_TEAM_ALIASES`, `NHL_PLAYER_TEAM_HINTS`, or `core_play`,
    2. `sicscore_picks.resolve_game_link` fallback.
    """
    from sicscore_picks import resolve_game_link

    core_play = pick_info.get("core_play") or ""
    matchup_hint = pick_info.get("matchup_hint") or ""
    lower_play = core_play.lower()

    def _game_matches_text(aw: str, hm: str, txt: str) -> bool:
        t_low = (txt or "").lower()
        for alias in _get_nhl_aliases_for_team(aw) + _get_nhl_aliases_for_team(hm):
            if len(alias) >= 3 and re.search(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", t_low):
                return True
        return False

    if target_date:
        cur.execute(
            """
            SELECT id, away_team, home_team
            FROM sports.data
            WHERE sport = 'NHL'
              AND date::date = %s::date
            ORDER BY date ASC
            """,
            (target_date,),
        )
        same_day_games = cur.fetchall()
        if same_day_games:
            # 1a. Check matchup_hint against same-day games
            if matchup_hint:
                for gid, aw, hm in same_day_games:
                    if _game_matches_text(aw or "", hm or "", matchup_hint):
                        return gid
            # 1b. Check explicit team / parenthesized hint in core_play (e.g. `(Washington)`, `(Minn)`, `Blues`)
            for gid, aw, hm in same_day_games:
                if _game_matches_text(aw or "", hm or "", lower_play):
                    return gid
            # 1c. Check NHL_PLAYER_TEAM_HINTS against same-day games
            for player_key, team_hints in NHL_PLAYER_TEAM_HINTS.items():
                if re.search(rf"\b{re.escape(player_key)}\b", lower_play):
                    th_joined = " ".join(team_hints)
                    for gid, aw, hm in same_day_games:
                        if _game_matches_text(aw or "", hm or "", th_joined):
                            return gid

    # 2. Try matchup_hint via resolve_game_link
    if matchup_hint:
        sd_id = resolve_game_link(cur, "NHL", matchup_hint, target_date=target_date)
        if sd_id and sd_id > 0:
            return sd_id

    # 3. Check NHL player team hints via resolve_game_link
    for player_key, team_hints in NHL_PLAYER_TEAM_HINTS.items():
        if re.search(rf"\b{re.escape(player_key)}\b", lower_play):
            for th in team_hints:
                sd_id = resolve_game_link(cur, "NHL", th, target_date=target_date)
                if sd_id and sd_id > 0:
                    return sd_id

    # 4. Try core_play directly
    sd_id = resolve_game_link(cur, "NHL", core_play, target_date=target_date)
    if sd_id and sd_id > 0:
        return sd_id

    # 5. Fallback: query NHL games within +/- 1 day of target_date
    if target_date:
        cur.execute(
            """
            SELECT id, away_team, home_team
            FROM sports.data
            WHERE sport = 'NHL'
              AND date::date BETWEEN %s::date - INTERVAL '1 day' AND %s::date + INTERVAL '1 day'
            ORDER BY date ASC
            """,
            (target_date, target_date),
        )
        nhl_games = cur.fetchall()
        combined_text = f"{core_play} {matchup_hint} {pick_info.get('commentary', '')}".lower()
        for gid, aw, hm in nhl_games:
            if _game_matches_text(aw or "", hm or "", combined_text):
                return gid

    return None


def upsert_jd_picks_to_db(
    cur,
    parsed_picks: list[dict],
    target_date: str,
    slack_ts: float | None = None,
    source_url: str | None = None,
) -> list[int]:
    """
    Upserts all of JD's qualifying 1+ unit plays & props into `temp.picks` (`expert_name='Jonathan Davis'`,
    `sport='NHL'`, linked `sports_data_id`, `slack_message_id`, `source_url`).
    Reuses existing `mid` when `vsingameid` already exists so `mid` links remain stable.
    """
    try:
        cur.execute("ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS source_url TEXT;")
    except Exception:
        pass
    upserted_mids: list[int] = []
    for p in parsed_picks:
        sd_id = resolve_jd_game_link(cur, p, target_date=target_date)
        pick_text = p["pick_text"]
        gen_mid = generate_jd_mid("NHL", p["core_play"], target_date)
        vsingameid = f"JD_NHL_{target_date.replace('-', '')}_{gen_mid}"
        is_prop = bool(p["is_prop"])

        cur.execute("SELECT mid FROM temp.picks WHERE vsingameid = %s LIMIT 1", (vsingameid,))
        existing_row = cur.fetchone()
        mid = int(existing_row[0]) if existing_row and existing_row[0] is not None else gen_mid

        cur.execute(
            """
            INSERT INTO temp.picks (
                mid, vsingameid, sport, expert_name, pick_text, prop,
                sports_data_id, slack_message_id, source_url
            )
            VALUES (%s, %s, 'NHL', 'Jonathan Davis', %s, %s, %s, %s, %s)
            ON CONFLICT (mid) DO UPDATE SET
                vsingameid = COALESCE(NULLIF(temp.picks.vsingameid, ''), EXCLUDED.vsingameid),
                pick_text = EXCLUDED.pick_text,
                prop = EXCLUDED.prop,
                sports_data_id = COALESCE(EXCLUDED.sports_data_id, temp.picks.sports_data_id),
                slack_message_id = COALESCE(EXCLUDED.slack_message_id, temp.picks.slack_message_id),
                source_url = COALESCE(NULLIF(EXCLUDED.source_url, ''), temp.picks.source_url),
                modified_at = NOW()
            """,
            (mid, vsingameid, pick_text, is_prop, sd_id, slack_ts, source_url),
        )
        p["mid"] = mid
        p["vsingameid"] = vsingameid
        p["sports_data_id"] = sd_id
        upserted_mids.append(mid)
        print(
            f"[monitor_jd] Upserted JD pick mid={mid} (sports_data_id={sd_id}, units={p.get('units')}, prop={is_prop}): "
            f"{pick_text}"
        )
    return upserted_mids


# ---------------------------------------------------------------------------
# Immediate Live & Post-Game Grading for JD Picks (Props, SOG Parlays & Totals)
# ---------------------------------------------------------------------------

def _fetch_nhl_player_stats_for_date(date_obj: dt.date) -> dict[str, dict]:
    """
    Fetches ESPN NHL boxscores across `date_obj` (and +/- 1 day if needed) and builds
    a normalized player lookup `{norm_name: {'G': float, 'A': float, 'PTS': float, 'S': float}}`.
    """
    from monitor_chao import _get_espn_scoreboard, _get_espn_summary, _norm_player_name

    stats_by_player: dict[str, dict] = {}
    d_str = date_obj.strftime("%Y%m%d")
    events = _get_espn_scoreboard("NHL", d_str)
    for ev in events:
        ev_done = bool(ev.get("status", {}).get("type", {}).get("completed", False))
        summ = _get_espn_summary("NHL", ev.get("id"))
        for t_grp in summ.get("boxscore", {}).get("players", []):
            for st_blk in t_grp.get("statistics", []):
                labels = [l.upper() for l in st_blk.get("labels", [])]
                for ath in st_blk.get("athletes", []):
                    disp = ath.get("athlete", {}).get("displayName", "")
                    if not disp:
                        continue
                    s_vals = ath.get("stats", [])
                    if not s_vals:
                        continue
                    smap = dict(zip(labels, s_vals))
                    def _to_f(k):
                        try:
                            return float(smap.get(k, 0))
                        except Exception:
                            return 0.0
                    g_val = _to_f("G")
                    a_val = _to_f("A")
                    pts_val = float(smap.get("PTS")) if "PTS" in smap else (g_val + a_val)
                    sog_val = _to_f("S") if "S" in smap else _to_f("SOG")
                    rec = {"G": g_val, "A": a_val, "PTS": pts_val, "S": sog_val, "display": disp, "completed": ev_done}
                    full_norm = _norm_player_name(disp)
                    stats_by_player[full_norm] = rec
                    last_tok = _norm_player_name(disp.split()[-1])
                    if last_tok and last_tok not in stats_by_player:
                        stats_by_player[last_tok] = rec
    return stats_by_player


def _check_nhl_first_10_min_goal(date_obj: dt.date, team_keyword: str) -> bool | None:
    """
    Checks ESPN NHL summary scoring plays for the game matching `team_keyword` on `date_obj`
    to determine whether a goal was scored in the first 10:00 of Period 1.
    """
    from monitor_chao import _get_espn_scoreboard, _get_espn_summary

    d_str = date_obj.strftime("%Y%m%d")
    events = _get_espn_scoreboard("NHL", d_str)
    kw = team_keyword.strip().lower()
    for ev in events:
        ev_name = (ev.get("name") or "").lower()
        if kw not in ev_name:
            continue
        status_done = ev.get("status", {}).get("type", {}).get("completed", False)
        summ = _get_espn_summary("NHL", ev.get("id"))
        plays = summ.get("plays") or summ.get("scoringPlays") or []
        for pl in plays:
            if not pl.get("scoringPlay"):
                continue
            period_num = (pl.get("period") or {}).get("number", 0)
            clock_disp = (pl.get("clock") or {}).get("displayValue", "")
            if period_num == 1 and ":" in clock_disp:
                try:
                    mins, secs = [int(x) for x in clock_disp.split(":")[:2]]
                    # ESPN NHL play clock is elapsed time (or remaining time); check both conventions via text
                    elapsed_sec = mins * 60 + secs
                    if elapsed_sec <= 600:
                        return True
                except Exception:
                    pass
        if status_done:
            # Also check linescores: if Period 1 total goals == 0, definitely False
            comp = (ev.get("competitions") or [{}])[0]
            p1_goals = 0
            for c in comp.get("competitors", []):
                ls = c.get("linescores") or []
                if ls:
                    try:
                        p1_goals += int(float(ls[0].get("value", 0)))
                    except Exception:
                        pass
            if p1_goals == 0:
                return False
    return None


def grade_single_jd_pick(
    cur,
    pick_text: str,
    is_prop: bool,
    g_date: dt.date,
    away_team: str,
    home_team: str,
    away_score,
    home_score,
    is_final: bool,
) -> tuple[str, bool | None, str]:
    """
    Grades a single JD NHL pick (Team Total, Game Total, Single Player Prop, 2u SOG Parlay, or Multi-Game Combo).
    Returns `(outcome_str, db_result_bool_or_none, detail_str)`.
    """
    from monitor_chao import _match_team_side, _norm_player_name, grade_single_chao_pick

    if not is_final or away_score is None or home_score is None:
        return "PENDING", None, ""

    a_sc = float(away_score)
    h_sc = float(home_score)
    base_date = g_date if isinstance(g_date, dt.date) else dt.date.fromisoformat(str(g_date)[:10])

    clean = re.sub(r"\s*\[.*?\]\s*$", "", pick_text or "").strip()
    _, clean_no_u, _ = parse_jd_unit_marker(clean)
    if clean_no_u:
        clean = clean_no_u
    clean = re.sub(r"\s*\([+-]?\d+(?:/\d+)?\)\s*$", "", clean).strip()
    clean = clean.replace("½", ".5").replace("¼", ".25").replace("¾", ".75")

    def _strip_team_parens(name_str: str) -> str:
        return re.sub(r"\s*\([^)]*\)\s*", " ", name_str or "").strip()

    def _lookup_player_stat(p_stats: dict, raw_player: str, stat_k: str):
        p_name = _norm_player_name(_strip_team_parens(raw_player))
        if not p_name:
            return None, "empty player"
        rec = p_stats.get(p_name) or next((v for k, v in p_stats.items() if p_name in k or k in p_name), None)
        if not rec:
            return None, f"{raw_player.strip()} not found"
        actual = (
            rec["S"]
            if ("shot" in stat_k or "sog" in stat_k)
            else (rec["PTS"] if "point" in stat_k else (rec["A"] if "assist" in stat_k else rec["G"]))
        )
        return actual, rec.get("completed", True)

    # 0. Shared-stat multi-player combo: "Horvat and Leonard (Wash) 2+ shots on goal each",
    #    "Point/Jarvis 2+ shots each", "Kaprizov and Celebrini each 2+ points", "Kempe/Panarin point parlay"
    m_each = re.match(
        r"^(.+?)\s+(?:each\s+)?(?:(\d+)\+\s*)?(shots?(?:\s+on\s+goal)?|sog|points?|assists?|goals?)(?:\s+on\s+goal)?(?:\s+(?:each|parlay))*\s*$",
        clean,
        re.IGNORECASE,
    )
    if m_each and ("/" in m_each.group(1) or re.search(r"\band\b", m_each.group(1), re.IGNORECASE)):
        raw_players = [
            p.strip()
            for p in re.split(r"\s*(?:/|\band\b)\s*", m_each.group(1), flags=re.IGNORECASE)
            if p.strip()
        ]
        if len(raw_players) >= 2 and all(not re.search(r"\d+\+", rp) for rp in raw_players):
            p_stats = _fetch_nhl_player_stats_for_date(base_date)
            if not p_stats:
                return "PENDING", None, "Boxscore pending"
            req_val = int(m_each.group(2)) if m_each.group(2) else 1
            stat_k = m_each.group(3).lower()
            details = []
            any_pending = False
            for rp in raw_players:
                actual, ev_done = _lookup_player_stat(p_stats, rp, stat_k)
                if actual is None:
                    return "PENDING", None, str(ev_done)
                if actual < req_val:
                    if not ev_done:
                        any_pending = True
                    else:
                        details.append(f"{_strip_team_parens(rp)} {actual:.0f}/{req_val}+")
                        return "LOSS", False, ", ".join(details)
                details.append(f"{_strip_team_parens(rp)} {actual:.0f}/{req_val}+")
            if any_pending:
                return "PENDING", None, "In progress"
            return "WIN", True, ", ".join(details)

    # 1. Multi-leg SOG / player prop / game-total parlay (e.g. "Ryan Leonard 2+ shots on goal/Over 6", "Reinhart 2+ shots/Bedard 2+ shots")
    if "/" in clean and re.search(r"\d+\+\s*(?:shots?(?:\s+on\s+goal)?|sog|points?|assists?|goals?)", clean, re.IGNORECASE):
        legs = [lg.strip() for lg in clean.split("/") if lg.strip()]
        p_stats = _fetch_nhl_player_stats_for_date(base_date)
        if not p_stats:
            return "PENDING", None, "Boxscore pending"
        leg_details = []
        all_won = True
        all_parsed = True
        any_pending = False
        for leg in legs:
            leg_clean = re.sub(r"\s+parlay\s*$", "", _strip_team_parens(leg), flags=re.IGNORECASE).strip()
            m_tot_leg = re.match(r"^(?:Over|Under|O|U)\s*(\d+(?:\.\d+)?)(?:\s*goals?)?$", leg_clean, re.IGNORECASE)
            if m_tot_leg and "period" not in leg_clean.lower():
                ou_c = leg_clean[0].upper()
                t_line = float(m_tot_leg.group(1))
                tot_g = a_sc + h_sc
                if tot_g == t_line:
                    leg_details.append(f"Total Push {tot_g:.0f}")
                    continue
                t_ok = (tot_g > t_line) if ou_c == "O" else (tot_g < t_line)
                if not t_ok:
                    all_won = False
                leg_details.append(f"Tot {tot_g:.0f} vs {ou_c}{t_line:g}")
                continue
            m_leg = re.match(
                r"^([A-Za-z.\s'\-]+?)\s+(?:(\d+)\+\s*)?(shots?(?:\s+on\s+goal)?|sog|points?|assists?|goals?)\b",
                leg_clean,
                re.IGNORECASE,
            )
            if not m_leg or " and " in m_leg.group(1).lower():
                all_parsed = False
                break
            req_val = int(m_leg.group(2)) if m_leg.group(2) else 1
            stat_k = m_leg.group(3).lower()
            actual, ev_done = _lookup_player_stat(p_stats, m_leg.group(1), stat_k)
            if actual is None:
                return "PENDING", None, f"{m_leg.group(1)} not found"
            if actual < req_val:
                if not ev_done:
                    any_pending = True
                else:
                    all_won = False
            leg_details.append(f"{m_leg.group(1).strip()} {actual:.0f}/{req_val}+")
        if all_parsed and leg_details:
            if not all_won:
                return "LOSS", False, ", ".join(leg_details)
            if any_pending:
                return "PENDING", None, "In progress"
            return "WIN", True, ", ".join(leg_details)

    # 2. Combo Team Total + 1st 10 min goal parlay (e.g. "Sabres TT Over 3.5/Kraken game Goal 1st 10 mins")
    if "/" in clean and ("tt" in clean.lower() or "team total" in clean.lower()):
        legs = [lg.strip() for lg in clean.split("/") if lg.strip()]
        m_tt = re.search(r"^(.+?)\s+(?:TT|Team\s+Total)\s+(Over|Under|O|U)\s*(\d+(?:\.\d+)?)", legs[0], re.IGNORECASE)
        if m_tt:
            side = resolve_jd_nhl_side(m_tt.group(1), away_team, home_team) or _match_team_side(m_tt.group(1), away_team, home_team)
            ou = m_tt.group(2)[0].upper()
            line = float(m_tt.group(3))
            tm_sc = a_sc if side == "away" else h_sc
            leg1_won = (tm_sc > line) if ou == "O" else (tm_sc < line)
            if not leg1_won:
                return "LOSS", False, f"{m_tt.group(1)} TT {tm_sc:.0f} (Leg 1 Lost)"
            if len(legs) > 1 and "1st 10" in legs[1].lower():
                m_tm2 = re.match(r"^([A-Za-z]+)", legs[1])
                tm2_kw = m_tm2.group(1) if m_tm2 else "Kraken"
                g10_ok = _check_nhl_first_10_min_goal(base_date, tm2_kw)
                if g10_ok is False:
                    return "LOSS", False, f"{tm2_kw} 1st 10m No Goal"
                if g10_ok is True:
                    return "WIN", True, f"TT {tm_sc:.0f} + {tm2_kw} 1st 10m Goal"
        return "PENDING", None, ""

    # 3. Team Total (e.g. "Buffalo Sabres Team Total Over 3.5")
    m_tt_jd = re.search(
        r"^(.+?)\s+(?:Team\s+Total|TT)\s+(Over|Under|O|U)\s*(\d+(?:\.\d+)?)",
        clean,
        re.IGNORECASE,
    )
    if m_tt_jd:
        side = resolve_jd_nhl_side(m_tt_jd.group(1), away_team, home_team) or _match_team_side(m_tt_jd.group(1), away_team, home_team)
        ou = m_tt_jd.group(2)[0].upper()
        line = float(m_tt_jd.group(3))
        tm_sc = a_sc if side == "away" else h_sc
        if tm_sc == line:
            return "PUSH", None, f"TT {tm_sc:.0f}"
        win = (tm_sc > line) if ou == "O" else (tm_sc < line)
        return ("WIN" if win else "LOSS"), win, f"TT {tm_sc:.0f} ({a_sc:.0f}-{h_sc:.0f})"

    # 4. Game Total (e.g. "Sharks/Kings Over 6")
    m_gt_jd = re.search(r"\b(Over|Under|O|U)\s*(\d+(?:\.\d+)?)\s*$", clean, re.IGNORECASE)
    if m_gt_jd and not is_prop and "period" not in clean.lower():
        ou = m_gt_jd.group(1)[0].upper()
        line = float(m_gt_jd.group(2))
        tot = a_sc + h_sc
        if tot == line:
            return "PUSH", None, f"{a_sc:.0f}-{h_sc:.0f} (Push {tot:.0f})"
        win = (tot > line) if ou == "O" else (tot < line)
        return ("WIN" if win else "LOSS"), win, f"{a_sc:.0f}-{h_sc:.0f} (Tot {tot:.0f})"

    # 5. Single NHL Player Prop (e.g. "Seth Jones Over .5 assist", "David Pastrnak 1+ assist", "Cole Caufield anytime goal")
    if is_prop and "/" not in clean:
        p_stats = _fetch_nhl_player_stats_for_date(base_date)
        clean_skater = _strip_team_parens(clean)

        m_atg = re.match(r"^([A-Za-z.\s'\-]+?)\s+anytime\s+goal\b", clean_skater, re.IGNORECASE)
        if m_atg and p_stats:
            p_norm = _norm_player_name(m_atg.group(1))
            rec = p_stats.get(p_norm) or next((v for k, v in p_stats.items() if p_norm in k or k in p_norm), None)
            if rec:
                actual = rec["G"]
                win = actual >= 1
                return ("WIN" if win else "LOSS"), win, f"{actual:.0f} G"

        m_plus = re.match(
            r"^([A-Za-z.\s'\-]+?)\s+(?:(\d+)\+\s*)(points?|assists?|shots?(?:\s+on\s+goal)?|sog|goals?)\b",
            clean_skater,
            re.IGNORECASE,
        )
        if not m_plus:
            m_bare = re.match(r"^([A-Za-z.\s'\-]+?)\s+(assist|point)\s*$", clean_skater, re.IGNORECASE)
            if m_bare:
                p_norm = _norm_player_name(m_bare.group(1))
                stat_k = m_bare.group(2).lower()
                rec = (p_stats.get(p_norm) or next((v for k, v in p_stats.items() if p_norm in k or k in p_norm), None)) if p_stats else None
                if rec:
                    actual = rec["A"] if "assist" in stat_k else rec["PTS"]
                    win = actual >= 1
                    return ("WIN" if win else "LOSS"), win, f"{actual:.0f} {stat_k.upper()}"
        if m_plus and p_stats:
            p_norm = _norm_player_name(m_plus.group(1))
            req_val = int(m_plus.group(2))
            stat_k = m_plus.group(3).lower()
            rec = p_stats.get(p_norm) or next((v for k, v in p_stats.items() if p_norm in k or k in p_norm), None)
            if rec:
                actual = (
                    rec["PTS"]
                    if "point" in stat_k
                    else (rec["A"] if "assist" in stat_k else (rec["S"] if ("shot" in stat_k or "sog" in stat_k) else rec["G"]))
                )
                win = actual >= req_val
                return ("WIN" if win else "LOSS"), win, f"{actual:.0f} {stat_k.split()[0].upper()}"

        m_ou = re.match(
            r"^([A-Za-z.\s'\-]+?)\s+(Over|Under|O|U)\s*(\d+(?:\.\d+)?|\.\d+)\s*(assist|assists|point|points|shot|shots|sog|goal|goals)",
            clean_skater,
            re.IGNORECASE,
        )
        if m_ou and p_stats:
            p_norm = _norm_player_name(m_ou.group(1))
            ou = m_ou.group(2)[0].upper()
            line = float("0" + m_ou.group(3) if m_ou.group(3).startswith(".") else m_ou.group(3))
            stat_k = m_ou.group(4).lower()
            rec = p_stats.get(p_norm) or next((v for k, v in p_stats.items() if p_norm in k or k in p_norm), None)
            if rec:
                actual = (
                    rec["A"]
                    if "assist" in stat_k
                    else (rec["PTS"] if "point" in stat_k else (rec["S"] if ("shot" in stat_k or "sog" in stat_k) else rec["G"]))
                )
                if actual == line:
                    return "PUSH", None, f"{actual:.0f} {stat_k.upper()}"
                win = (actual > line) if ou == "O" else (actual < line)
                return ("WIN" if win else "LOSS"), win, f"{actual:.0f} {stat_k.upper()}"

    # 6. Fallback to standard Chao grader
    return grade_single_chao_pick(
        "NHL", pick_text, is_prop, base_date, away_team, home_team, away_score, home_score, is_final
    )


def grade_jd_picks(cur, lookback_days: int = 14, force: bool = False) -> int:
    """
    Immediately grades finished Jonathan Davis picks in `temp.picks` and updates `result = True/False`.
    """
    from monitor_chao import DISTINCT_FROM_BOOL

    cur.execute(
        """
        SELECT p.mid, p.pick_text, p.prop, p.result,
               d.date::date, d.away_team, d.home_team, d.away_score, d.home_score,
               (d.is_final IS TRUE OR LOWER(COALESCE(d.status, '')) IN ('finished', 'closed', 'final', 'complete')) AS is_done
        FROM temp.picks p
        JOIN sports.data d ON p.sports_data_id = d.id
        WHERE p.expert_name IN ('Jonathan Davis', 'JD')
          AND d.date >= NOW() - (%s || ' days')::interval
        ORDER BY d.date DESC, p.mid ASC
        """,
        (str(lookback_days),),
    )
    rows = cur.fetchall()
    updated = 0
    for mid, pick_text, is_prop, curr_res, g_date, aw, hm, a_sc, h_sc, is_done in rows:
        if not is_done:
            continue
        if curr_res is not None and not force:
            continue
        outcome, db_bool, detail = grade_single_jd_pick(
            cur, pick_text, bool(is_prop), g_date, aw, hm, a_sc, h_sc, bool(is_done)
        )
        if db_bool is not None and DISTINCT_FROM_BOOL(curr_res, db_bool):
            cur.execute("UPDATE temp.picks SET result = %s, modified_at = NOW() WHERE mid = %s", (db_bool, mid))
            updated += 1
            print(f"🏁 [monitor_jd] Graded JD pick mid={mid} ('{pick_text}'): {outcome} ({detail})")
    return updated


# ---------------------------------------------------------------------------
# Fetching JD Picks, NHL Betsy Alignment & Favorite Sub-1u (<1u) Sprinkles
# ---------------------------------------------------------------------------

def parse_other_vsin_capper_row(expert_name: str, pick_text: str) -> tuple[str, str]:
    raw_exp = (expert_name or "").strip()
    raw_pt = (pick_text or "").strip()
    m = re.match(
        r"^[A-Z]+\s+#\d+\s+([^–\-]+?)[–\-]\s*[^–\-]+?[–\-].*?[–\-]\s*(?:Final|Live|In Progress|Scheduled|Upcoming|\d{1,2}:\d{2}\s*[AP]M\s*[A-Z]*)\s*(?:[–\-]\s*)?(?:[A-Za-z0-9 .'\-]+?\s+(?:at|vs\.?|@)\s+[A-Za-z0-9 .'\-]+?\s+)?(.+?)(?:PP)?$",
        raw_pt,
        re.IGNORECASE,
    )
    if m:
        capper = m.group(1).strip()
        clean_play = re.sub(r"PP$", "", m.group(2).strip()).strip()
        clean_play = re.sub(
            r"^[A-Za-z0-9 .'\-]+?\s+(?:at|vs\.?)\s+[A-Za-z0-9 .'\-]+?\s*(?:[–\-]\s*)?(?=[A-Z(])",
            "",
            clean_play,
        ).strip()
        return (capper or "VSiN Capper"), clean_play
    clean_play = re.sub(r"PP$", "", raw_pt).strip()
    if raw_exp.startswith("#") or "–" in raw_exp or len(raw_exp) > 35:
        m2 = re.match(r"^[A-Z]+\s+#\d+\s+([^–\-]+)", raw_pt)
        if m2:
            raw_exp = m2.group(1).strip()
    return (raw_exp or "VSiN Capper"), clean_play


def fetch_other_vsin_cappers_for_game(cur, sports_data_id: int | None, exclude_mid: int | None = None) -> list[dict]:
    """
    Returns other VSiN cappers who have a play in `sports_data_id` (without requiring
    those other cappers' plays to be graded by OpenAI).
    """
    if not sports_data_id or sports_data_id <= 0:
        return []

    cur.execute(
        """
        SELECT mid, expert_name, pick_text, prop, average_score, score_gemini, score_openai, result
        FROM temp.picks
        WHERE sports_data_id = %s
        ORDER BY average_score DESC NULLS LAST, mid DESC
        """,
        (sports_data_id,),
    )
    other_plays = []
    seen = set()
    for r_mid, r_exp, r_pt, r_prop, r_avg, r_gem, r_oai, r_res in cur.fetchall():
        if exclude_mid is not None and r_mid == exclude_mid:
            continue
        capper, clean_play = parse_other_vsin_capper_row(r_exp, r_pt)
        if capper.lower() in ("jonathan davis", "jd"):
            continue
        key = (capper.lower(), clean_play.lower())
        if key in seen:
            continue
        seen.add(key)
        other_plays.append({
            "mid": r_mid,
            "capper": capper,
            "pick_text": clean_play,
            "prop": bool(r_prop),
            "average_score": float(r_avg) if r_avg is not None else None,
            "result": r_res,
        })
    return other_plays


def fetch_jd_picks_with_games(cur, target_date: str | None = None) -> list[dict]:
    """
    Fetches ALL qualifying JD picks (`>= 1.0u` & 3-star plays) for `target_date`.
    Uses a LEFT JOIN on `sports.data` + `vsingameid` date prefix so even multi-game `>1u`
    parlays or props without a single `sports_data_id` are never excluded.
    """
    from splits_helper import CONTEXT_COLUMNS, row_to_context

    effective_date = target_date or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    vs_prefix = f"JD_NHL_{effective_date.replace('-', '')}_%"
    cur.execute(
        """
        SELECT p.mid, p.vsingameid, p.sport, p.pick_text, p.prop, p.sports_data_id,
               p.slack_message_id, p.score_openai, p.score_gemini, p.score_gpt_oss,
               p.score_claude, p.average_score, p.ai_summary,
               p.prediction_openai_text, p.prediction_gemini_text,
               p.result, p.created_at
        FROM temp.picks p
        LEFT JOIN sports.data d ON p.sports_data_id = d.id
        WHERE p.expert_name IN ('Jonathan Davis', 'JD')
          AND (
              (p.sports_data_id IS NOT NULL AND p.sports_data_id > 0 AND d.date::date = %s::date)
              OR p.vsingameid LIKE %s
          )
        ORDER BY COALESCE(d.date, p.created_at) ASC, p.mid ASC
        """,
        (effective_date, vs_prefix),
    )
    rows = cur.fetchall()
    cols = [
        "mid", "vsingameid", "sport", "pick_text", "prop", "sports_data_id",
        "slack_message_id", "score_openai", "score_gemini", "score_gpt_oss",
        "score_claude", "average_score", "ai_summary",
        "prediction_openai_text", "prediction_gemini_text",
        "result", "created_at",
    ]
    q_cols = ", ".join(CONTEXT_COLUMNS)
    results = []
    for r in rows:
        item = dict(zip(cols, r))
        sd_id = item.get("sports_data_id")
        if sd_id and int(sd_id) > 0:
            cur.execute(f"SELECT {q_cols} FROM sports.data WHERE id = %s", (sd_id,))
            g_row = cur.fetchone()
            item["game"] = row_to_context(g_row) if g_row else {}
            cur.execute("SELECT rot, is_final, status FROM sports.data WHERE id = %s", (sd_id,))
            r_meta = cur.fetchone()
            item["rot"] = r_meta[0] if r_meta else None
            item["is_final"] = (
                bool(r_meta[1] or str(r_meta[2] or "").lower() in ("finished", "closed", "final", "complete"))
                if r_meta
                else False
            )
            item["other_vsin_cappers"] = fetch_other_vsin_cappers_for_game(cur, sd_id, exclude_mid=item["mid"])
        else:
            item["game"] = {}
            item["rot"] = None
            item["is_final"] = False
            item["other_vsin_cappers"] = []
        results.append(item)
    return results


def evaluate_jd_nhl_alignment(pick_item: dict, commentary: str = "") -> dict:
    """
    NHL-aware Betsy market & splits alignment evaluator across DraftKings, Circa, Pikkit,
    SBD, and PlayerProps:
    - Uses NHL Moneyline (`_ml`) splits as primary for Moneyline plays, Puck Line splits for
      `+/-1.5` plays, Total (`_t`) splits for Over/Under plays, and Skater Team ML/PL + Game Total
      for NHL player props (goals, assists, points, SOG).
    - Computes both alert summary strings (`sharp_dir_summary`, `lm_rlm_summary`, `matches_most`)
      and a numerical `alignment_score` + concise `blurb_reason` for ranking JD's `<1u` plays.
    """
    from splits_helper import inverse_percentage, split_values

    game = pick_item.get("game") or {}
    pick_text = (pick_item.get("pick_text") or pick_item.get("core_play") or "").strip()
    clean_pt = re.sub(r"\s*\[.*?\]\s*$", "", pick_text).strip()
    pt_low = clean_pt.lower()
    is_prop = bool(pick_item.get("prop") or pick_item.get("is_prop"))
    away = (game.get("away_team") or "").strip()
    home = (game.get("home_team") or "").strip()

    if not away or not home:
        return {
            "matches_most": False,
            "alignment_score": 0.0,
            "sharp_dir_summary": "Multi-game / unlinked NHL market",
            "lm_rlm_summary": "",
            "blurb_reason": "",
        }

    # Away Puck Line (`_dk`), Away Moneyline (`_ml`), and Over Total (`_t`) sources
    raw_pl_sources = [
        ("DK", split_values(game.get("tickets_dk"), game.get("cash_dk"))),
        ("Circa", split_values(game.get("tickets_circa"), game.get("cash_circa"))),
        ("PK", split_values(inverse_percentage(game.get("tickets_pk")), inverse_percentage(game.get("cash_pk")))),
        ("SBD", split_values(game.get("tickets_sbd"), game.get("cash_sbd"))),
        ("PP", split_values(game.get("tickets_pp"), game.get("cash_pp"))),
    ]
    raw_ml_sources = [
        ("DK", split_values(game.get("tickets_dk_ml"), game.get("cash_dk_ml"))),
        ("Circa", split_values(game.get("tickets_circa_ml"), game.get("cash_circa_ml"))),
        ("PK", split_values(inverse_percentage(game.get("tickets_pk_ml")), inverse_percentage(game.get("cash_pk_ml")))),
        ("SBD", split_values(game.get("tickets_sbd_ml"), game.get("cash_sbd_ml"))),
        ("PP", split_values(game.get("tickets_pp_ml"), game.get("cash_pp_ml"))),
    ]
    raw_tot_sources = [
        ("DK", split_values(game.get("tickets_dk_t"), game.get("cash_dk_t"))),
        ("Circa", split_values(game.get("tickets_circa_t"), game.get("cash_circa_t"))),
        ("PK", split_values(game.get("tickets_pk_t"), game.get("cash_pk_t"))),
        ("SBD", split_values(game.get("tickets_sbd_t"), game.get("cash_sbd_t"))),
        ("PP", split_values(game.get("tickets_pp_t"), game.get("cash_pp_t"))),
    ]

    def _stats_for_dir(sources, favor_away_or_over: bool) -> dict:
        active = []
        matching = []
        gaps = []
        t_list = []
        for src_name, tup in sources:
            if tup is None:
                continue
            t_raw, c_raw, g_raw = float(tup[0]), float(tup[1]), float(tup[2])
            if t_raw == 0.0 and c_raw == 0.0:
                continue
            # Ignore degenerate 100%/100% 1-ticket Circa placeholders
            if t_raw in (0.0, 100.0) and c_raw in (0.0, 100.0) and g_raw == 0.0:
                continue
            if favor_away_or_over:
                t_d, c_d, g_d = t_raw, c_raw, g_raw
            else:
                t_d, c_d, g_d = 100.0 - t_raw, 100.0 - c_raw, -g_raw
            active.append((src_name, t_d, c_d, g_d))
            gaps.append(g_d)
            t_list.append(t_d)
            if g_d > 0:
                matching.append((src_name, t_d, c_d, g_d))
        matching.sort(key=lambda x: x[3], reverse=True)
        comb_gap = round(sum(gaps), 1) if gaps else 0.0
        avg_t = round(sum(t_list) / len(t_list), 1) if t_list else None
        matches_maj = len(active) > 0 and (
            (len(matching) > len(active) / 2.0 and comb_gap >= 5.0)
            or (len(matching) >= 2 and comb_gap >= 15.0)
            or (len(matching) >= 1 and comb_gap >= 18.0)
        )
        return {
            "active_count": len(active),
            "match_count": len(matching),
            "combined_gap": comb_gap,
            "avg_tickets": avg_t,
            "matching_details": matching,
            "top_sources": [f"{n} {g:+.0f}%" for n, _, _, g in matching[:3]],
            "matches_majority": matches_maj,
        }

    def _fmt_best_source(st: dict, market_tag: str) -> str:
        if not st["matching_details"]:
            return ""
        if st["match_count"] >= 2 and st["active_count"] >= 2:
            chips = ", ".join(f"{n} `{g:+.0f}%`" for n, _, _, g in st["matching_details"][:3])
            return f"*{st['match_count']}/{st['active_count']} {market_tag} sources* ({chips})"
        n, t_d, c_d, g_d = st["matching_details"][0]
        book_lbl = "Pikkit" if n == "PK" else n
        return f"{book_lbl} *{g_d:+.0f}% {market_tag} cash gap* (`{c_d:.0f}%` cash on `{t_d:.0f}%` tix)"

    is_over_total = bool(re.search(r"\b(?:over|o)\s*\d+(?:\.\d+)?", pt_low)) and not bool(
        re.search(r"\b(?:team\s+total|tt)\b", pt_low)
    )
    is_under_total = bool(re.search(r"\b(?:under|u)\s*\d+(?:\.\d+)?", pt_low)) and not bool(
        re.search(r"\b(?:team\s+total|tt)\b", pt_low)
    )
    is_puck_line = bool(re.search(r"[+-]\s*1\.5\b|puck\s+line", pt_low))
    is_team_total_over = bool(re.search(r"\b(?:team\s+total|tt)\s+(?:over|o)\b", pt_low))
    is_team_total_under = bool(re.search(r"\b(?:team\s+total|tt)\s+(?:under|u)\b", pt_low))

    side = resolve_jd_nhl_side(clean_pt, away, home, commentary=commentary)
    lm_sp = game.get("lm_spread_change_pk")
    lm_ml = game.get("lm_ml_change_pk")
    lm_tot = game.get("lm_total_change_pk")

    positive_signs: list[str] = []
    reason_clauses: list[str] = []
    alignment_score = 0.0

    if not is_prop and (is_over_total or is_under_total):
        favor_over = is_over_total
        tot_st = _stats_for_dir(raw_tot_sources, favor_away_or_over=favor_over)
        dir_word = "OVER" if favor_over else "UNDER"
        if tot_st["matches_majority"] or tot_st["combined_gap"] >= 10.0:
            alignment_score += max(0.0, tot_st["combined_gap"]) * 0.45 + tot_st["match_count"] * 4.0
            src_txt = _fmt_best_source(tot_st, dir_word)
            if src_txt:
                reason_clauses.append(src_txt)
        else:
            alignment_score += min(0.0, tot_st["combined_gap"]) * 0.35

        if lm_tot is not None:
            lm_f = float(lm_tot)
            if (favor_over and lm_f >= 3.0) or (not favor_over and lm_f <= -3.0):
                alignment_score += min(10.0, abs(lm_f) * 0.4)
                positive_signs.append(f"Total LM {lm_f:+.1f}% toward {dir_word}")
                reason_clauses.append(f"`{lm_f:+.1f}%` Total line move")
                if tot_st["avg_tickets"] is not None and tot_st["avg_tickets"] < 50.0:
                    alignment_score += 5.0
                    positive_signs.append(f"Total RLM ({tot_st['avg_tickets']:.0f}% {dir_word} tickets)")

        verdict = "✅ YES" if tot_st["matches_majority"] else "❌ NO"
        top_s = ", ".join(tot_st["top_sources"]) or "none"
        sharp_summary = (
            f"{verdict} — {tot_st['match_count']}/{tot_st['active_count']} sources favor Total {dir_word} "
            f"(Combined gap: {tot_st['combined_gap']:+.1f}%; {top_s})"
        )
        matches_most = tot_st["matches_majority"]

    elif not is_prop and side in ("away", "home") and not is_team_total_over and not is_team_total_under:
        favor_away = side == "away"
        team_name = away if favor_away else home
        ml_st = _stats_for_dir(raw_ml_sources, favor_away_or_over=favor_away)
        pl_st = _stats_for_dir(raw_pl_sources, favor_away_or_over=favor_away)
        primary_st = pl_st if (is_puck_line and pl_st["active_count"] > 0) else (ml_st if ml_st["active_count"] > 0 else pl_st)
        mkt_lbl = "PL" if (primary_st is pl_st and is_puck_line) else "ML"

        if primary_st["matches_majority"] or primary_st["combined_gap"] >= 10.0:
            alignment_score += max(0.0, primary_st["combined_gap"]) * 0.50 + primary_st["match_count"] * 4.5
            src_txt = _fmt_best_source(primary_st, f"{team_name} {mkt_lbl}")
            if src_txt:
                reason_clauses.append(src_txt)
        else:
            alignment_score += min(0.0, primary_st["combined_gap"]) * 0.40

        if lm_ml is not None:
            ml_f = float(lm_ml)
            if ((not favor_away and ml_f >= 4.0) or (favor_away and ml_f <= -4.0)):
                alignment_score += min(12.0, abs(ml_f) * 0.35)
                positive_signs.append(f"ML LM ({ml_f:+.1f}% toward {team_name})")
                reason_clauses.append(f"`{ml_f:+.1f}%` ML move toward {team_name}")
                if primary_st["avg_tickets"] is not None and primary_st["avg_tickets"] < 50.0:
                    alignment_score += 5.0
                    positive_signs.append(f"ML RLM ({primary_st['avg_tickets']:.0f}% tickets)")
        if lm_sp is not None:
            sp_f = float(lm_sp)
            if ((not favor_away and sp_f >= 4.0) or (favor_away and sp_f <= -4.0)):
                positive_signs.append(f"PL LM ({sp_f:+.1f}% toward {team_name})")

        verdict = "✅ YES" if primary_st["matches_majority"] else "❌ NO"
        top_s = ", ".join(primary_st["top_sources"]) or "none"
        sharp_summary = (
            f"{verdict} — {primary_st['match_count']}/{primary_st['active_count']} sources favor {team_name} {mkt_lbl} "
            f"(Combined gap: {primary_st['combined_gap']:+.1f}%; {top_s})"
        )
        matches_most = primary_st["matches_majority"]

    else:
        # NHL Skater Prop, Team Total, or Combo: check Skater's Team ML/PL support + Game Total Over support
        favor_over = not is_under_total and not is_team_total_under
        tot_st = _stats_for_dir(raw_tot_sources, favor_away_or_over=favor_over)
        tot_word = "Over" if favor_over else "Under"

        side_st = None
        side_mkt = "ML"
        team_name = ""
        if side in ("away", "home"):
            favor_away = (side == "away") if favor_over else (side == "home")
            team_name = away if favor_away else home
            ml_st = _stats_for_dir(raw_ml_sources, favor_away_or_over=favor_away)
            pl_st = _stats_for_dir(raw_pl_sources, favor_away_or_over=favor_away)
            if ml_st["combined_gap"] >= pl_st["combined_gap"] and ml_st["active_count"] > 0:
                side_st = ml_st
                side_mkt = "ML"
            else:
                side_st = pl_st
                side_mkt = "PL"

        tot_strong = tot_st["matches_majority"] or (tot_st["match_count"] >= 1 and tot_st["combined_gap"] >= 12.0)
        side_strong = bool(side_st) and (
            side_st["matches_majority"] or (side_st["match_count"] >= 1 and side_st["combined_gap"] >= 12.0)
        )

        if side_strong and side_st:
            alignment_score += max(0.0, side_st["combined_gap"]) * 0.42 + side_st["match_count"] * 4.0
            s_txt = _fmt_best_source(side_st, f"{team_name} {side_mkt}")
            if s_txt:
                reason_clauses.append(s_txt)
        if tot_strong:
            alignment_score += max(0.0, tot_st["combined_gap"]) * 0.38 + tot_st["match_count"] * 3.5
            t_txt = _fmt_best_source(tot_st, tot_word)
            if t_txt:
                reason_clauses.append(t_txt)

        if not side_strong and not tot_strong:
            # Penalize when both team ML and game total oppose
            neg_gap = min(0.0, tot_st["combined_gap"]) + (min(0.0, side_st["combined_gap"]) if side_st else 0.0)
            alignment_score += neg_gap * 0.25

        if side in ("away", "home") and lm_ml is not None and favor_over:
            ml_f = float(lm_ml)
            favor_away = side == "away"
            if (not favor_away and ml_f >= 5.0) or (favor_away and ml_f <= -5.0):
                alignment_score += min(8.0, abs(ml_f) * 0.25)
                positive_signs.append(f"ML LM ({ml_f:+.1f}% toward {team_name})")
                if len(reason_clauses) < 2:
                    reason_clauses.append(f"`{ml_f:+.1f}%` ML move toward {team_name}")
        if lm_tot is not None:
            lt_f = float(lm_tot)
            if (favor_over and lt_f >= 4.0) or (not favor_over and lt_f <= -4.0):
                alignment_score += min(7.0, abs(lt_f) * 0.25)
                positive_signs.append(f"Total LM ({lt_f:+.1f}% toward {tot_word.upper()})")
                if len(reason_clauses) < 2:
                    reason_clauses.append(f"`{lt_f:+.1f}%` Total move toward {tot_word}")

        matches_most = bool(
            (tot_st["matches_majority"] and (not side_st or side_st["combined_gap"] >= -5.0))
            or (side_st and side_st["matches_majority"])
        )
        verdict = (
            "✅ YES (Team & Total)"
            if (tot_st["matches_majority"] and side_st and side_st["matches_majority"])
            else ("✅ YES (Team Side)" if (side_st and side_st["matches_majority"]) else ("✅ YES (Game Total)" if tot_st["matches_majority"] else "❌ NO"))
        )
        tot_top = ", ".join(tot_st["top_sources"]) or "none"
        if side_st:
            side_top = ", ".join(side_st["top_sources"]) or "none"
            sharp_summary = (
                f"{verdict} — {team_name} {side_mkt}: {side_st['match_count']}/{side_st['active_count']} "
                f"({side_st['combined_gap']:+.1f}%; {side_top}) | "
                f"Total {tot_word.upper()}: {tot_st['match_count']}/{tot_st['active_count']} "
                f"({tot_st['combined_gap']:+.1f}%; {tot_top})"
            )
        else:
            sharp_summary = (
                f"{verdict} — Total {tot_word.upper()}: {tot_st['match_count']}/{tot_st['active_count']} "
                f"({tot_st['combined_gap']:+.1f}%; {tot_top})"
            )

    other_cappers = pick_item.get("other_vsin_cappers") or []
    if other_cappers and alignment_score > 0:
        alignment_score += min(4.0, len(other_cappers) * 1.5)

    blurb_reason = ""
    if reason_clauses:
        blurb_reason = "Backed by " + " & ".join(reason_clauses[:2])

    return {
        "matches_most": matches_most,
        "alignment_score": round(alignment_score, 2),
        "sharp_dir_summary": sharp_summary,
        "lm_rlm_summary": " | ".join(positive_signs) if positive_signs else "None (opposes/flat)",
        "blurb_reason": blurb_reason,
    }


def select_favorite_sub_1u_plays(
    cur,
    sub_1u_picks: list[dict],
    target_date: str | None = None,
    max_plays: int = 3,
) -> list[dict]:
    """
    Evaluates JD's `<1u` (`0.5u`, `0.25u`, `0.10u`) sprinkle plays against Betsy's NHL
    market splits & line movement, grades any already-finished games, and returns the top
    market-aligned favorites (`alignment_score > 0`) for the Ranked Summary blurb.
    """
    from splits_helper import CONTEXT_COLUMNS, row_to_context

    if not sub_1u_picks:
        return []

    q_cols = ", ".join(CONTEXT_COLUMNS)
    candidates: list[dict] = []

    for sp in sub_1u_picks:
        sd_id = sp.get("sports_data_id") or resolve_jd_game_link(cur, sp, target_date=target_date)
        if not sd_id or int(sd_id) <= 0:
            continue
        cur.execute(f"SELECT {q_cols} FROM sports.data WHERE id = %s", (sd_id,))
        g_row = cur.fetchone()
        if not g_row:
            continue
        game = row_to_context(g_row)
        cur.execute("SELECT is_final, status FROM sports.data WHERE id = %s", (sd_id,))
        r_meta = cur.fetchone()
        is_done = bool(r_meta[0] or str(r_meta[1] or "").lower() in ("finished", "closed", "final", "complete")) if r_meta else False

        item = {
            "core_play": sp["core_play"],
            "pick_text": sp["pick_text"],
            "units": float(sp["units"]),
            "is_prop": bool(sp["is_prop"]),
            "sports_data_id": int(sd_id),
            "game": game,
            "other_vsin_cappers": fetch_other_vsin_cappers_for_game(cur, int(sd_id)),
        }
        align = evaluate_jd_nhl_alignment(item, commentary=sp.get("commentary") or "")
        if align["alignment_score"] <= 0 or not align.get("blurb_reason"):
            continue

        result_bool = None
        if is_done:
            _, result_bool, _ = grade_single_jd_pick(
                cur,
                sp["core_play"],
                bool(sp["is_prop"]),
                game.get("date"),
                game.get("away_team") or "",
                game.get("home_team") or "",
                game.get("away_score"),
                game.get("home_score"),
                True,
            )

        # Favor stronger Betsy alignment + practical 0.5u/0.25u sprinkles ahead of 0.10u longshots when close
        unit_pref = float(sp["units"]) * 8.0
        rank_val = align["alignment_score"] + unit_pref
        candidates.append({
            "core_play": sp["core_play"],
            "units": float(sp["units"]),
            "is_prop": bool(sp["is_prop"]),
            "sports_data_id": int(sd_id),
            "away_team": game.get("away_team") or "Away",
            "home_team": game.get("home_team") or "Home",
            "alignment_score": align["alignment_score"],
            "rank_val": round(rank_val, 2),
            "blurb_reason": align["blurb_reason"],
            "result": result_bool,
        })

    candidates.sort(key=lambda x: (x["rank_val"], x["units"]), reverse=True)

    # Prefer diversity across matchups first (at most 1 per game on pass 1, then fill up to max_plays)
    selected: list[dict] = []
    seen_games: set[int] = set()
    overflow: list[dict] = []
    for c in candidates:
        if c["sports_data_id"] not in seen_games:
            selected.append(c)
            seen_games.add(c["sports_data_id"])
            if len(selected) >= max_plays:
                break
        else:
            overflow.append(c)
    for c in overflow:
        if len(selected) >= max_plays:
            break
        selected.append(c)

    selected.sort(key=lambda x: (x["rank_val"], x["units"]), reverse=True)
    return selected


def refresh_sub_1u_live_results(cur, sub_1u_favorites: list[dict]) -> list[dict]:
    """
    Updates live `result` (`True`/`False`/`None`) on saved `sub_1u_favorites` as NHL games finish.
    """
    if not sub_1u_favorites:
        return []
    refreshed = []
    for fav in sub_1u_favorites:
        fav_copy = dict(fav)
        sd_id = fav_copy.get("sports_data_id")
        if sd_id and fav_copy.get("result") is None:
            cur.execute(
                """
                SELECT date::date, away_team, home_team, away_score, home_score,
                       (is_final IS TRUE OR LOWER(COALESCE(status, '')) IN ('finished', 'closed', 'final', 'complete')) AS is_done
                FROM sports.data
                WHERE id = %s
                """,
                (sd_id,),
            )
            r = cur.fetchone()
            if r and r[5]:
                _, res_bool, _ = grade_single_jd_pick(
                    cur,
                    fav_copy.get("core_play") or "",
                    bool(fav_copy.get("is_prop")),
                    r[0],
                    r[1] or "",
                    r[2] or "",
                    r[3],
                    r[4],
                    True,
                )
                fav_copy["result"] = res_bool
        refreshed.append(fav_copy)
    return refreshed


def run_pipeline_for_jd_pick(
    pick_item: dict,
    extra_meta: dict | None = None,
    providers: str = "openai,gemini",
    dry_run: bool = False,
) -> bool:
    """
    Runs `run_pick_pipeline.py --providers openai,gemini` for a JD pick.
    If there is an injured or returning player noted in `extra_meta['injury_note']`,
    includes it in the prompt context so Gemini 4 Neon + OpenAI let the AI score decide
    how good the play is!
    """
    mid = pick_item["mid"]
    sd_id = pick_item.get("sports_data_id")
    pick_text = pick_item["pick_text"]
    vsingameid = pick_item["vsingameid"] or f"JD_NHL_{mid}"
    game = pick_item.get("game") or {}
    away = game.get("away_team") or ""
    home = game.get("home_team") or ""
    game_date = str(game.get("date") or "")[:10]
    if not game_date:
        m_vs_dt = re.match(r"^JD_NHL_(\d{4})(\d{2})(\d{2})_", vsingameid)
        if m_vs_dt:
            game_date = f"{m_vs_dt.group(1)}-{m_vs_dt.group(2)}-{m_vs_dt.group(3)}"
        else:
            game_date = dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    extra_meta = extra_meta or {}
    inj_note = (extra_meta.get("injury_note") or "").strip()
    comm = (extra_meta.get("commentary") or "").strip()
    matchup_lbl = f"{away} @ {home}" if (away and home) else (extra_meta.get("matchup_hint") or "NHL Slate")

    enriched_pick = f"{pick_text} ({matchup_lbl})"
    if inj_note:
        enriched_pick += f" [INJURY / LINEUP FACTOR — Let AI Score Decide: {inj_note[:240]}]"
    elif comm:
        enriched_pick += f" [JD Context: {comm[:200]}]"

    print(f"\n🤖 [monitor_jd] Running Gemini + OpenAI pick pipeline for mid={mid} (id={sd_id}): {enriched_pick}")
    if dry_run:
        print(f"[monitor_jd] Dry-run: would run run_pick_pipeline.py for mid={mid}")
        return True

    cmd = [
        sys.executable,
        str(REPO_DIR / "run_pick_pipeline.py"),
        "--pick", enriched_pick,
        "--expert", "Jonathan Davis",
        "--game-id", vsingameid,
        "--mid", str(mid),
    ]
    if sd_id and int(sd_id) > 0:
        cmd.extend(["--sports-data-id", str(sd_id)])
    cmd.extend([
        "--date", game_date,
        "--sport", "NHL",
        "--providers", providers,
        "--legacy-splits",
        "--skip-slack",
        "--overwrite-scores",
        "--max-age", "864000",
    ])
    res = subprocess.run(cmd, cwd=str(REPO_DIR), check=False)

    # Restore clean pick_text in temp.picks
    try:
        conn = psycopg2.connect(DB_DSN)
        conn.autocommit = True
        with conn.cursor() as c:
            c.execute("UPDATE temp.picks SET pick_text = %s WHERE mid = %s", (pick_text, mid))
        conn.close()
    except Exception:
        pass
    return res.returncode == 0


# ---------------------------------------------------------------------------
# Building JD Slack Summary Blocks (3 CTA Buttons) & Ranked Best-to-Worst Post
# ---------------------------------------------------------------------------

def build_jd_pick_alert_message(
    pick_item: dict,
    alignment: dict,
    extra_meta: dict | None = None,
    base_url: str = BASE_WEB_URL,
) -> str:
    """
    Formats a single JD pick as a Betsy Block Kit alert payload string for
    `post_slack.py --alert` with the 3 CTA buttons:
    1. Read Analysis & Continue Talking to Models (`url:`)
    2. Bet $250 on Bovada (`bovada_url:`)
    3. Add to Underdog (`underdog_url:`)
    Plus includes any other VSiN cappers who like another play in that game (`vsin:`).
    """
    extra_meta = extra_meta or {}
    game = pick_item.get("game") or {}
    away = game.get("away_team") or ""
    home = game.get("home_team") or ""
    matchup_display = f"{away} @ {home}" if (away and home) else (extra_meta.get("matchup_hint") or "NHL Multi-Game Slate")
    rot = pick_item.get("rot") or ""
    g_date = game.get("date")
    time_lbl = ""
    if isinstance(g_date, dt.datetime):
        time_lbl = g_date.strftime("%I:%M %p ET").lstrip("0")
    elif isinstance(g_date, str) and g_date.strip():
        try:
            dt_parsed = dt.datetime.fromisoformat(g_date.strip()[:19])
            time_lbl = dt_parsed.strftime("%I:%M %p ET").lstrip("0")
        except Exception:
            time_lbl = ""

    pick_text = (pick_item.get("pick_text") or "").strip()
    clean_play = re.sub(r"\s*\[.*?\]\s*$", "", pick_text).strip()
    units = extract_jd_units(pick_text, extra_meta, default=1.0)

    gem_score = pick_item.get("score_gemini")
    openai_score = pick_item.get("score_openai")
    avg_score = pick_item.get("average_score")
    eff_score = float(avg_score) if avg_score is not None else (float(gem_score) if gem_score is not None else None)
    is_sub_4_fade = bool(eff_score is not None and eff_score < 4.0)

    badge_parts = ["Jonathan Davis (NHL)"]
    if "3 Stars" in pick_text or extra_meta.get("is_three_star"):
        badge_parts.append("⭐⭐⭐ 3-Star Play")
    if "SOG Parlay" in pick_text or extra_meta.get("is_sog_parlay"):
        badge_parts.append(f"🏒 {units:g}-Unit SOG Parlay")
    elif units >= 3.0:
        badge_parts.append(f"🔥 {units:g}-Unit Whale Play")
    elif units > 1.0:
        badge_parts.append(f"🔥 {units:g}-Unit High-Conviction Play")
    else:
        badge_parts.append(f"{units:g}u Play")
    if extra_meta.get("injury_note"):
        badge_parts.append("🏥 Injury Factor (AI Scored)")
    if is_sub_4_fade:
        badge_parts.append("🔄 SUB-4.0 AI FADE CANDIDATE")

    model_breakdown = []
    if gem_score is not None:
        model_breakdown.append(f"Gemini 4 Neon: {float(gem_score):.1f}/10")
    if openai_score is not None:
        model_breakdown.append(f"OpenAI: {float(openai_score):.1f}/10")

    score_display = f"{eff_score:.1f}/10" if eff_score is not None else ""
    if is_sub_4_fade and score_display:
        score_display += " (FADE < 4.0)"

    # Live result tag if already finished
    res_val = pick_item.get("result")
    if res_val is True:
        badge_parts.insert(0, "✅ WON")
    elif res_val is False:
        badge_parts.insert(0, "🔄 FADE WON (Pick Lost)" if is_sub_4_fade else "❌ LOST")

    instruction = f"Take {clean_play} ({units:g}u) in {matchup_display}"
    rot_str = f"rotation number: {rot}" if rot else ""

    other_cappers = pick_item.get("other_vsin_cappers") or []
    other_vsin_str = ""
    if other_cappers:
        other_vsin_str = " | ".join(
            f"{c['capper']}: {c['pick_text']}" + (f" (AI {c['average_score']:.1f})" if c.get("average_score") is not None else "")
            for c in other_cappers[:4]
        )

    comments_parts = [f"Sharp Cash-Tickets: {alignment.get('sharp_dir_summary', 'N/A')}"]
    if alignment.get("lm_rlm_summary"):
        comments_parts.append(f"LM/RLM: {alignment['lm_rlm_summary']}")
    if extra_meta.get("injury_note"):
        comments_parts.append(f"Injury Note: {extra_meta['injury_note'][:160]}")

    mid = pick_item["mid"]
    sports_data_id = game.get("id") or pick_item.get("sports_data_id")
    analysis_url = f"{base_url}/betsy/vsin/{mid}/analysis/#handicap-conversation-section"
    bovada_url = (
        f"{base_url}/betsy/bovada-bet/{sports_data_id}/?stake=250"
        if sports_data_id
        else "https://www.bovada.lv/sports/hockey/nhl?stake=250"
    )
    underdog_url = f"{base_url}/betsy/underdog-bet/{mid}/"

    head_parts = ["🏒 JD OFFICIAL PLAY:"]
    if time_lbl:
        head_parts.append(time_lbl)
    head_parts.append("NHL")
    head_parts.append(instruction)
    if rot_str:
        head_parts.append(rot_str)

    msg_parts = [
        " ".join(head_parts).strip(),
        f"threshold: {' • '.join(badge_parts)} | {' | '.join(model_breakdown) if model_breakdown else 'Gemini + OpenAI'}",
        f"comments: {' | '.join(comments_parts)}",
        f"matchup: {matchup_display}",
    ]
    if other_vsin_str:
        msg_parts.append(f"vsin: {other_vsin_str}")
    if score_display:
        msg_parts.append(f"ai_score: {score_display}")
    if pick_item.get("ai_summary"):
        msg_parts.append(f"ai_summary: {pick_item['ai_summary'].strip()}")
    msg_parts.append(f"url: {analysis_url}")
    msg_parts.append(f"board_url: {base_url}/betsy/?sport=NHL")
    msg_parts.append(f"bovada_url: {bovada_url}")
    msg_parts.append(f"underdog_url: {underdog_url}")

    return " ".join(part for part in msg_parts if part).strip()


def _compute_prop_ai_score(pick_item: dict) -> float:
    oai = pick_item.get("score_openai")
    cld = pick_item.get("score_claude")
    o_val = float(oai) if oai is not None else None
    c_val = float(cld) if cld is not None else None
    if o_val is not None and c_val is not None:
        return round(0.50 * o_val + 0.50 * c_val, 3)
    if o_val is not None:
        return o_val
    if c_val is not None:
        return c_val
    return float(pick_item.get("average_score") or pick_item.get("score_gemini") or 0.0)


def compute_jd_rank_key(pick_item: dict) -> tuple:
    gem = float(pick_item.get("score_gemini") or 0.0)
    avg = float(pick_item.get("average_score") or gem)
    align = pick_item.get("alignment") or {}
    matches_most = 1.0 if align.get("matches_most") else 0.0
    pt = pick_item.get("pick_text") or ""
    units = extract_jd_units(pt, pick_item.get("extra_meta"), default=1.0)
    is_3star = 1.0 if "3 Stars" in pt else 0.0
    # Weight >1u conviction proportionally (+0.45 per unit above 1u, up to +1.35 for 4u+ plays)
    extra_unit_boost = min(1.35, max(0.0, units - 1.0) * 0.45)
    if pick_item.get("prop"):
        prop_ai = _compute_prop_ai_score(pick_item)
        composite = prop_ai * 0.85 + is_3star * 0.60 + extra_unit_boost + matches_most * 0.50
        return (round(composite, 3), round(units, 2), prop_ai, prop_ai, matches_most)
    composite = gem * 0.50 + avg * 0.35 + is_3star * 0.60 + extra_unit_boost + matches_most * 0.50
    return (round(composite, 3), round(units, 2), avg, gem, matches_most)


def _format_sub_1u_blurb_lines(sub_1u_favorites: list[dict], markdown_mode: bool = False) -> list[str]:
    if not sub_1u_favorites:
        return []
    out: list[str] = []
    if markdown_mode:
        out.append("## 💎 Betsy's Favorite Sub-1u (<1u) JD Sprinkles (Market & Splits Aligned)")
        for fav in sub_1u_favorites:
            u_str = f"{float(fav['units']):g}u"
            res = fav.get("result")
            res_tag = " — ✅ **WON**" if res is True else (" — ❌ **LOST**" if res is False else "")
            out.append(
                f"* **{fav['core_play']} ({u_str})** _({fav['away_team']} @ {fav['home_team']})_: "
                f"{fav['blurb_reason']}{res_tag}"
            )
    else:
        out.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        out.append("💎 *Betsy's Favorite Sub-1u (<1u) JD Sprinkles (Market & Splits Aligned)*")
        for fav in sub_1u_favorites:
            u_str = f"{float(fav['units']):g}u"
            res = fav.get("result")
            res_tag = " — ✅ *WON*" if res is True else (" — ❌ *LOST*" if res is False else "")
            out.append(
                f"• *{fav['core_play']}* `[{u_str}]` _({fav['away_team']} @ {fav['home_team']})_ — "
                f"{fav['blurb_reason']}{res_tag}"
            )
    return out


def format_jd_ranked_summary_message(
    picks: list[dict],
    date_label: str,
    extra_by_mid: dict[int, dict] | None = None,
    sub_1u_favorites: list[dict] | None = None,
    base_url: str = BASE_WEB_URL,
) -> str:
    """
    Formats the ranked Best-to-Worst summary of ALL JD NHL plays `>= 1u` (`1u`, `1.25u`, `1.5u`,
    `2u`, `3u`, `4u`, etc.), plus Betsy's Favorite Sub-1u (`<1u`) Market-Aligned Sprinkles blurb.
    """
    extra_by_mid = extra_by_mid or {}
    for p in picks:
        if p.get("mid") in extra_by_mid:
            p["extra_meta"] = extra_by_mid[p["mid"]]
    ranked = sorted(picks, key=compute_jd_rank_key, reverse=True)

    rec_wins = rec_losses = 0
    fade_wins = fade_losses = 0
    gt_1u_count = 0
    for p in ranked:
        if extract_jd_units(p.get("pick_text") or "", p.get("extra_meta"), default=1.0) > 1.0:
            gt_1u_count += 1
        eff = p.get("average_score") if p.get("average_score") is not None else p.get("score_gemini")
        res = p.get("result")
        if eff is None or res is None:
            continue
        eff_f = float(eff)
        if eff_f >= 6.0:
            if res is True:
                rec_wins += 1
            elif res is False:
                rec_losses += 1
        elif eff_f < 4.0:
            if res is False:
                fade_wins += 1
            elif res is True:
                fade_losses += 1

    unit_Mix = (
        f"{len(ranked)} Official Plays ≥1u ({gt_1u_count} Multi-Unit >1u)"
        if gt_1u_count > 0
        else f"{len(ranked)} Official Plays (1u+)"
    )
    lines = [
        "🏒 *Jonathan Davis (JD) & Betsy AI — Ranked NHL Best Bets (1u+ Plays, Props & SOG Parlays)*",
        f"📅 _Slate Date: {date_label} | {unit_Mix} | Graded Live (Gemini 4 Neon + OpenAI)_",
    ]
    if rec_wins > 0 and rec_losses == 0:
        lines.append(
            f"🔥 *CONFIDENCE BOOSTER — ALL RECOMMENDED JD PLAYS WON TONIGHT ({rec_wins}-0)!* "
            f"{f'Plus Sub-4.0 AI Fades: {fade_wins}-{fade_losses}!' if (fade_wins + fade_losses) > 0 else ''}"
        )
    elif (rec_wins + fade_wins) > (rec_losses + fade_losses):
        lines.append(
            f"🚀 *LIVE NIGHTLY RECORD:* Recommended (AI ≥ 6.0): *{rec_wins}-{rec_losses}* | "
            f"Sub-4.0 AI Fades (AI < 4.0): *{fade_wins}-{fade_losses}*"
        )
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    for idx, p in enumerate(ranked, start=1):
        mid = p["mid"]
        meta = extra_by_mid.get(mid) or p.get("extra_meta") or {}
        game = p.get("game") or {}
        away = game.get("away_team") or ""
        home = game.get("home_team") or ""
        matchup_lbl = f"{away} @ {home}" if (away and home) else (meta.get("matchup_hint") or "NHL Multi-Game")
        pick_text = (p.get("pick_text") or "").strip()
        units = extract_jd_units(pick_text, meta, default=1.0)
        unit_callout = f"🔥 " if units > 1.0 else ""

        gem_sc = p.get("score_gemini")
        oai_sc = p.get("score_openai")
        avg_sc = p.get("average_score")
        eff_sc = float(avg_sc) if avg_sc is not None else (float(gem_sc) if gem_sc is not None else None)
        is_sub_4 = bool(eff_sc is not None and eff_sc < 4.0)

        res = p.get("result")
        if res is True:
            status_badge = "✅ *WON*" if not is_sub_4 else "⚠️ *PICK WON (Fade Lost)*"
        elif res is False:
            status_badge = "🔄✅ *FADE WON (Pick Lost)*" if is_sub_4 else "❌ *LOST*"
        else:
            status_badge = "🔄 *FADE CANDIDATE (AI < 4.0)*" if is_sub_4 else "⏳ *ACTIVE*"

        medal = "🥇" if idx == 1 else ("🥈" if idx == 2 else ("🥉" if idx == 3 else f"*{idx}.*"))
        gem_str = f"*{float(gem_sc):.1f}/10*" if gem_sc is not None else "N/A"
        oai_str = f"{float(oai_sc):.1f}/10" if oai_sc is not None else "N/A"
        avg_str = f"{eff_sc:.2f}/10" if eff_sc is not None else "N/A"

        inj_str = f" | 🏥 _Injury Factor (AI Scored): {meta['injury_note'][:95]}_" if meta.get("injury_note") else ""

        other_cappers = p.get("other_vsin_cappers") or []
        other_line = ""
        if other_cappers:
            c_list = ", ".join(f"*{c['capper']}* ({c['pick_text']})" for c in other_cappers[:3])
            other_line = f"\n   • 🎯 *Other VSiN Cappers in Game:* {c_list}"

        sports_data_id = game.get("id") or p.get("sports_data_id")
        analysis_link = f"{base_url}/betsy/vsin/{mid}/analysis/#handicap-conversation-section"
        bovada_link = (
            f"{base_url}/betsy/bovada-bet/{sports_data_id}/?stake=250"
            if sports_data_id
            else "https://www.bovada.lv/sports/hockey/nhl?stake=250"
        )
        underdog_link = f"{base_url}/betsy/underdog-bet/{mid}/"

        lines.append(f"{medal} *#{idx}: {unit_callout}{pick_text}* _({matchup_lbl})_ — {status_badge}")
        lines.append(
            f"   • 🤖 *Gemini 4 Neon:* {gem_str} | *OpenAI:* `{oai_str}` | *Composite:* `{avg_str}`{inj_str}"
        )
        lines.append(
            f"   • 🔗 <{analysis_link}|💬 Read Analysis & Continue Talking to Models>  |  <{base_url}/betsy/?sport=NHL|📊 Full NHL Board>  |  <{bovada_link}|🎰 Bet $250 on Bovada>  |  <{underdog_link}|🐶 Add to Underdog>{other_line}"
        )
        lines.append("")

    if sub_1u_favorites:
        lines.extend(_format_sub_1u_blurb_lines(sub_1u_favorites, markdown_mode=False))

    return "\n".join(lines).strip()


def refresh_jd_live_grading_summary(target_date: str | None = None, channel: str = DEFAULT_CHANNEL, dry_run: bool = False) -> int:
    """
    Called immediately by `update_live_scores.py` whenever an NHL game finishes during the night:
    grades JD's picks in `temp.picks`, updates live results on any `<1u` favorite sprinkles,
    and updates the live Slack summary & cards.
    """
    from monitor_chao import post_to_slack_cmd

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    updated = grade_jd_picks(cur, lookback_days=7, force=False)
    picks = fetch_jd_picks_with_games(cur, target_date=target_date)
    if not picks:
        conn.close()
        return updated

    state = load_state()
    state.setdefault("thread_summaries", {})
    date_label = (
        target_date
        or str((picks[0].get("game") or {}).get("date") or "")[:10]
        or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    )
    summary_entry = state["thread_summaries"].get(date_label) or {}
    if not isinstance(summary_entry, dict):
        summary_entry = {}
    existing_summary_ts = summary_entry.get("summary_ts")

    saved_extra_raw = summary_entry.get("extra_by_mid") or {}
    extra_by_mid: dict[int, dict] = {}
    for k, v in saved_extra_raw.items():
        try:
            extra_by_mid[int(k)] = v
        except (TypeError, ValueError):
            pass

    for p in picks:
        comm = (extra_by_mid.get(p["mid"]) or {}).get("commentary") or ""
        p["alignment"] = evaluate_jd_nhl_alignment(p, commentary=comm)

    saved_sub_1u = summary_entry.get("sub_1u_favorites") or []
    if saved_sub_1u:
        sub_1u_favorites = refresh_sub_1u_live_results(cur, saved_sub_1u)
    else:
        sub_1u_favorites = []
        default_md = REPO_DIR / "todays_splits" / "jd_picks.md"
        if default_md.is_file():
            try:
                sub_raw = parse_jd_sub_1u_picks(default_md.read_text(encoding="utf-8"))
                sub_1u_favorites = select_favorite_sub_1u_plays(cur, sub_raw, target_date=date_label)
            except Exception:
                sub_1u_favorites = []

    conn.close()

    if existing_summary_ts or updated > 0:
        msg = format_jd_ranked_summary_message(
            picks,
            date_label=date_label,
            extra_by_mid=extra_by_mid,
            sub_1u_favorites=sub_1u_favorites,
            base_url=BASE_WEB_URL,
        )
        ok, new_ts = post_to_slack_cmd(
            msg,
            channel=channel,
            update_ts=existing_summary_ts,
            is_alert=False,
            dry_run=dry_run,
        )
        if ok and not dry_run:
            summary_entry["summary_ts"] = new_ts or existing_summary_ts
            summary_entry["sub_1u_favorites"] = sub_1u_favorites
            summary_entry["updated_at"] = dt.datetime.now(ZoneInfo("America/New_York")).isoformat()
            state["thread_summaries"][date_label] = summary_entry
            save_state(state)
    return updated


def post_jd_slack_snippet(
    content: str,
    channel: str,
    title: str,
    reply_to: str | None = None,
    slack_provider: str | None = None,
    dry_run: bool = False,
) -> tuple[bool, str | None]:
    """
    Uploads `content` as a collapsible Slack file/snippet (`post_slack.py --snippet`)
    either at top-level or inside a thread (`--reply-to`).
    """
    cmd = [
        sys.executable,
        str(REPO_DIR / "post_slack.py"),
        "--snippet",
        "--snippet-title",
        title,
    ]
    if slack_provider:
        cmd.extend(["--slack-provider", slack_provider])
    if reply_to:
        cmd.extend(["--reply-to", str(reply_to)])
    if dry_run:
        cmd.append("--dry-run")
    cmd.extend([content, channel])

    res = subprocess.run(cmd, cwd=str(REPO_DIR), capture_output=True, text=True, check=False)
    if res.returncode != 0:
        print(f"[monitor_jd] Error uploading snippet '{title}' to {channel} (reply_to={reply_to}): {res.stderr or res.stdout}")
        return False, None
    out = res.stdout.strip()
    print(out)
    ts_matches = re.findall(r"at ts (\d+\.\d+)", out)
    posted_ts = ts_matches[-1] if ts_matches else reply_to
    return True, posted_ts


def build_jd_model_reviews_markdown(
    picks: list[dict],
    provider: str,
    date_label: str,
    extra_by_mid: dict[int, dict] | None = None,
    sub_1u_favorites: list[dict] | None = None,
) -> str:
    """
    Builds a single consolidated markdown file containing all 1+ unit pick reviews
    for a single model type (`provider` in `('openai', 'gemini')`) to post as one file
    in the thread of JD's original picks post.
    """
    extra_by_mid = extra_by_mid or {}
    is_gemini = provider.lower() == "gemini"
    score_col = "score_gemini" if is_gemini else "score_openai"
    text_col = "prediction_gemini_text" if is_gemini else "prediction_openai_text"
    model_title = "Gemini 4 Neon" if is_gemini else "OpenAI"

    def _sort_key(p: dict):
        sc = p.get(score_col)
        avg = p.get("average_score")
        units = extract_jd_units(p.get("pick_text") or "", extra_by_mid.get(p["mid"]), default=1.0)
        return (
            float(sc) if sc is not None else -1.0,
            units,
            float(avg) if avg is not None else -1.0,
        )

    ordered = sorted(picks, key=_sort_key, reverse=True)
    header = [
        f"*== {model_title}: JD's 1+ Unit NHL Picks Analysis ({date_label}) ===*",
        f"# {model_title} Full Reviews — Jonathan Davis (JD) 1+ Unit NHL Plays & Props",
        f"**Slate Date:** {date_label} | **Total Qualifying Plays Reviewed (≥1u):** {len(ordered)}",
        "",
        "---",
        "",
    ]
    sections: list[str] = []
    for idx, p in enumerate(ordered, start=1):
        mid = p["mid"]
        meta = extra_by_mid.get(mid) or {}
        game = p.get("game") or {}
        away = game.get("away_team") or ""
        home = game.get("home_team") or ""
        matchup_lbl = f"{away} @ {home}" if (away and home) else (meta.get("matchup_hint") or "NHL Slate")
        pick_text = (p.get("pick_text") or "").strip()
        sc = p.get(score_col)
        avg = p.get("average_score")
        sc_str = f"{float(sc):.1f}/10" if sc is not None else "N/A"
        avg_str = f"{float(avg):.2f}/10" if avg is not None else "N/A"
        inj_note = (meta.get("injury_note") or "").strip()
        body = (p.get(text_col) or "").strip()
        if not body:
            body = (p.get("ai_summary") or "No review text recorded.").strip()

        sec_lines = [
            f"## {idx}. {pick_text} ({matchup_lbl})",
            f"* **{model_title} Score:** **{sc_str}** | **Composite AI Score:** {avg_str}",
        ]
        if inj_note:
            sec_lines.append(f"* **Injury / Lineup Context:** {inj_note}")
        sec_lines.append("")
        sec_lines.append(body)
        sec_lines.append("")
        sec_lines.append("---")
        sec_lines.append("")
        sections.append("\n".join(sec_lines))

    if sub_1u_favorites:
        sections.append("\n".join(_format_sub_1u_blurb_lines(sub_1u_favorites, markdown_mode=True)))

    return "\n".join(header + sections).strip()


def run_jd_monitor(
    md_path: Path | None = None,
    target_date: str | None = None,
    channel: str = DEFAULT_CHANNEL,
    providers: str = "openai,gemini",
    force_reanalyze: bool = False,
    force_post: bool = False,
    dry_run: bool = False,
    source_url: str | None = None,
) -> int:
    """
    End-to-end JD pipeline (identical flow to sicscore_picks.py + monitor_chao.py):
    1. Posts the original markdown of JD's picks (`jd_picks.md`) as a collapsible file (`--snippet`) to declutter.
    2. Parses ALL JD 1+ unit plays/props (`1u`, `1.25u`, `1.5u`, `2u`, `3u`, `4u`, etc.) and 3-star plays,
       plus JD's `<1u` sprinkle plays for Betsy's market-alignment blurb.
    3. Links each `>=1u` play to `sports.data` (`NHL`) and upserts into `temp.picks`.
    4. Grades any finished games right away (`grade_jd_picks`).
    5. Runs Gemini + OpenAI (`run_pick_pipeline.py --providers openai,gemini`) with injury context.
    6. Posts ONE consolidated file post for OpenAI and ONE consolidated file post for Gemini
       containing their reviews of the 1+ unit picks inside the thread of JD's original picks file post.
    7. Posts a summary Block Kit card for each play with the 3 CTA buttons + other VSiN cappers in that game.
    8. Posts/updates the Ranked Best-to-Worst JD summary (including all `>=1u` plays + favorite `<1u` plays blurb).
    """
    from monitor_chao import is_pick_analysis_valid, post_to_slack_cmd

    md_file = md_path or (REPO_DIR / "todays_splits" / "jd_picks.md")
    if not md_file.is_file():
        print(f"[monitor_jd] Markdown file not found at {md_file}")
        return 0

    md_text = md_file.read_text(encoding="utf-8")
    parsed_picks, sub_1u_raw = _parse_all_jd_markdown_entries(md_text)
    if not parsed_picks:
        print(f"[monitor_jd] No qualifying 1+ unit / 3-star picks found in {md_file}")
        return 0

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    # Determine target slate date from the matched NHL games (or default to today/most recent NHL slate)
    if not target_date:
        for p in parsed_picks:
            sd_id = resolve_jd_game_link(cur, p, target_date=None)
            if sd_id:
                cur.execute("SELECT date::date FROM sports.data WHERE id = %s", (sd_id,))
                r_dt = cur.fetchone()
                if r_dt and r_dt[0]:
                    target_date = str(r_dt[0])
                    break
    if not target_date:
        target_date = dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    state = load_state()
    state.setdefault("pick_alerts", {})
    state.setdefault("thread_summaries", {})
    state.setdefault("article_threads", {})

    # 1. Post the original markdown of JD's picks post as a file to declutter
    article_entry = state["article_threads"].get(target_date)
    if not isinstance(article_entry, dict):
        article_entry = {}
    article_ts = article_entry.get("article_ts")
    article_already_posted = bool(article_ts or article_entry.get("posted_at"))

    if force_post or not article_already_posted:
        article_title = f"🏒 JD NHL Picks & Commentary ({target_date}).md"
        print(f"\n📄 [monitor_jd] Uploading original JD picks markdown as a file to #{channel} ({article_title})...")
        ok_art, posted_art_ts = post_jd_slack_snippet(
            content=md_text,
            channel=channel,
            title=article_title,
            reply_to=None,
            slack_provider="pickalerts",
            dry_run=dry_run,
        )
        if ok_art and not dry_run:
            article_ts = posted_art_ts or "posted"
            article_entry["article_ts"] = article_ts
            article_entry["posted_at"] = dt.datetime.now(ZoneInfo("America/New_York")).isoformat()
            state["article_threads"][target_date] = article_entry
            save_state(state)

    valid_thread_ts = (
        str(article_ts)
        if (article_ts and re.match(r"^\d+\.\d+$", str(article_ts).strip()))
        else None
    )
    slack_ts_float = float(valid_thread_ts) if valid_thread_ts else None

    print(
        f"[monitor_jd] Extracted {len(parsed_picks)} qualifying ≥1u JD pick(s) "
        f"(and {len(sub_1u_raw)} sub-1u sprinkle(s)) for slate date {target_date}."
    )
    eff_source_url = (source_url or "").strip() or None
    if not eff_source_url:
        try:
            jd_link_p = REPO_DIR / "last_jd_link.html"
            if jd_link_p.is_file():
                cand_u = jd_link_p.read_text(encoding="utf-8").strip()
                if cand_u.startswith(("http://", "https://")):
                    eff_source_url = cand_u
        except Exception:
            pass
    upsert_jd_picks_to_db(cur, parsed_picks, target_date=target_date, slack_ts=slack_ts_float, source_url=eff_source_url)
    extra_by_mid = {p["mid"]: p for p in parsed_picks if p.get("mid")}

    try:
        from splits_helper import generate_nhl_only_jd_splits_and_props_markdown
        nhl_ctx_path = REPO_DIR / "todays_splits" / "nhl_jd_splits_and_props.md"
        generate_nhl_only_jd_splits_and_props_markdown(cur, target_date=target_date, output_path=str(nhl_ctx_path))
        print(f"[monitor_jd] Generated NHL-only splits + Pikkit prop context at {nhl_ctx_path}")
    except Exception as ctx_exc:
        print(f"[monitor_jd] Warning generating nhl_jd_splits_and_props.md: {ctx_exc}")

    # Immediately grade any finished games right away
    grade_jd_picks(cur, lookback_days=14, force=True)

    picks = fetch_jd_picks_with_games(cur, target_date=target_date)
    if not picks:
        print(f"[monitor_jd] No JD picks found in temp.picks for {target_date}.")
        conn.close()
        return 0

    # Assess JD's picks with Gemini + OpenAI (and OpenAI + Claude 50/50 composite for props)
    reanalyzed_any = False
    for p in picks:
        if p.get("prop"):
            # Props are graded 50/50 OpenAI + Claude; do not infinitely re-run if Gemini timed out
            has_valid_prop_scores = (
                p.get("score_openai") is not None
                and p.get("score_claude") is not None
                and p.get("average_score") is not None
                and bool((p.get("ai_summary") or "").strip())
            )
            need_analysis = force_reanalyze or (not has_valid_prop_scores)
        else:
            need_analysis = (
                force_reanalyze
                or p.get("score_gemini") is None
                or p.get("score_openai") is None
                or not is_pick_analysis_valid(p)
            )
        if need_analysis:
            run_pipeline_for_jd_pick(
                p,
                extra_meta=extra_by_mid.get(p["mid"]),
                providers=providers,
                dry_run=dry_run,
            )
            reanalyzed_any = True

    # Re-fetch after AI pipeline, re-run immediate grading, and evaluate favorite <1u sprinkles
    grade_jd_picks(cur, lookback_days=14, force=False)
    picks = fetch_jd_picks_with_games(cur, target_date=target_date)
    sub_1u_favorites = select_favorite_sub_1u_plays(cur, sub_1u_raw, target_date=target_date)
    conn.close()

    for p in picks:
        meta_p = extra_by_mid.get(p["mid"]) or {}
        p["extra_meta"] = meta_p
        p["alignment"] = evaluate_jd_nhl_alignment(p, commentary=meta_p.get("commentary") or "")

    # 2. Post ONE file post for OpenAI and ONE file post for Gemini in the thread of JD's original picks file post
    prov_set = {pr.strip().lower() for pr in (providers or "").split(",") if pr.strip()}
    if "openai" in prov_set and (force_post or reanalyzed_any or not article_entry.get("openai_file_ts")):
        openai_md = build_jd_model_reviews_markdown(
            picks,
            provider="openai",
            date_label=target_date,
            extra_by_mid=extra_by_mid,
            sub_1u_favorites=sub_1u_favorites,
        )
        openai_title = f"🤖 OpenAI Review — JD 1+ Unit NHL Picks ({target_date}).md"
        print(f"\n📎 [monitor_jd] Uploading consolidated OpenAI review file in thread {valid_thread_ts} of #{channel}...")
        ok_oai, oai_ts = post_jd_slack_snippet(
            content=openai_md,
            channel=channel,
            title=openai_title,
            reply_to=valid_thread_ts,
            slack_provider="pickalerts",
            dry_run=dry_run,
        )
        if ok_oai and not dry_run:
            article_entry["openai_file_ts"] = oai_ts or valid_thread_ts or "posted"
            state["article_threads"][target_date] = article_entry
            save_state(state)

    if "gemini" in prov_set and (force_post or reanalyzed_any or not article_entry.get("gemini_file_ts")):
        gemini_md = build_jd_model_reviews_markdown(
            picks,
            provider="gemini",
            date_label=target_date,
            extra_by_mid=extra_by_mid,
            sub_1u_favorites=sub_1u_favorites,
        )
        gemini_title = f"♊ Gemini 4 Neon Review — JD 1+ Unit NHL Picks ({target_date}).md"
        print(f"\n📎 [monitor_jd] Uploading consolidated Gemini 4 Neon review file in thread {valid_thread_ts} of #{channel}...")
        ok_gem, gem_ts = post_jd_slack_snippet(
            content=gemini_md,
            channel=channel,
            title=gemini_title,
            reply_to=valid_thread_ts,
            slack_provider="pickalerts",
            dry_run=dry_run,
        )
        if ok_gem and not dry_run:
            article_entry["gemini_file_ts"] = gem_ts or valid_thread_ts or "posted"
            state["article_threads"][target_date] = article_entry
            save_state(state)

    # Post summary Block Kit card for each JD pick with the 3 CTA buttons
    for p in picks:
        mid_key = str(p["mid"])
        existing_entry = state["pick_alerts"].get(mid_key) or {}
        existing_reply_ts = existing_entry.get("reply_ts") if isinstance(existing_entry, dict) else None
        if not force_post and mid_key in state["pick_alerts"] and not dry_run:
            # Update existing card if game finished and result changed
            if p.get("result") is not None and existing_entry.get("result") != p.get("result") and existing_reply_ts:
                pass
            else:
                print(f"[monitor_jd] JD pick mid={mid_key} ({p['pick_text']}) already posted; skipping.")
                continue

        alert_msg = build_jd_pick_alert_message(
            p,
            p["alignment"],
            extra_meta=extra_by_mid.get(p["mid"]),
            base_url=BASE_WEB_URL,
        )
        print(f"\n📨 [monitor_jd] Posting JD summary block + 3 CTA buttons for mid={mid_key} to #{channel}:")
        ok, posted_ts = post_to_slack_cmd(
            alert_msg,
            channel=channel,
            update_ts=existing_reply_ts,
            is_alert=True,
            dry_run=dry_run,
        )
        if ok and not dry_run:
            state["pick_alerts"][mid_key] = {
                "pick_text": p["pick_text"],
                "units": extract_jd_units(p["pick_text"], extra_by_mid.get(p["mid"]), default=1.0),
                "reply_ts": posted_ts or existing_reply_ts,
                "score_gemini": p.get("score_gemini"),
                "score_openai": p.get("score_openai"),
                "average_score": p.get("average_score"),
                "result": p.get("result"),
                "sent_at": dt.datetime.now(ZoneInfo("America/New_York")).isoformat(),
            }
            save_state(state)

    # Post / update the Ranked Best-to-Worst JD summary (including favorite <1u plays blurb)
    summary_entry = state["thread_summaries"].get(target_date) or {}
    if not isinstance(summary_entry, dict):
        summary_entry = {}
    existing_summary_ts = summary_entry.get("summary_ts")
    summary_msg = format_jd_ranked_summary_message(
        picks,
        date_label=target_date,
        extra_by_mid=extra_by_mid,
        sub_1u_favorites=sub_1u_favorites,
        base_url=BASE_WEB_URL,
    )
    print(f"\n📊 [monitor_jd] Posting ranked JD Best-to-Worst summary to #{channel}:")
    ok, sum_ts = post_to_slack_cmd(
        summary_msg,
        channel=channel,
        update_ts=existing_summary_ts,
        is_alert=False,
        dry_run=dry_run,
    )
    if ok and not dry_run:
        compact_extra = {
            str(m): {
                "units": meta.get("units"),
                "is_three_star": meta.get("is_three_star"),
                "is_sog_parlay": meta.get("is_sog_parlay"),
                "matchup_hint": meta.get("matchup_hint"),
                "injury_note": meta.get("injury_note"),
                "commentary": (meta.get("commentary") or "")[:400],
            }
            for m, meta in extra_by_mid.items()
        }
        state["thread_summaries"][target_date] = {
            "summary_ts": sum_ts or existing_summary_ts,
            "sub_1u_favorites": sub_1u_favorites,
            "extra_by_mid": compact_extra,
            "updated_at": dt.datetime.now(ZoneInfo("America/New_York")).isoformat(),
        }
        save_state(state)

    # Discreet divider + jump-over link to hockey inside private #goats channel when JD drops picks
    if picks:
        state.setdefault("goats_crossposts", {})
        goats_key = f"{target_date}:{len(picks)}"
        existing_goats_ts = state["goats_crossposts"].get(goats_key)
        if not existing_goats_ts or force_post:
            goats_msg = "\n".join([
                "──────────────────────────────",
                f"🏒 *JD NHL Picks are LIVE* ({len(picks)} play(s) — {target_date})",
                f"• Jump over to hockey: <#{HOCKEY_CHANNEL_ID}|hockey>",
                f"• Full NHL Board: <{BASE_WEB_URL}/betsy/?sport=NHL|📊 View Full NHL Board>",
                "──────────────────────────────",
            ])
            ok_g, goats_ts = post_to_slack_cmd(
                goats_msg,
                channel=GOATS_CHANNEL,
                is_alert=False,
                dry_run=dry_run,
            )
            if ok_g and not dry_run:
                state["goats_crossposts"][goats_key] = goats_ts or "posted"
                save_state(state)

    return len(picks)


def main():
    parser = argparse.ArgumentParser(description="VSiN NHL JD Picks Scraper, AI Grader & Immediate Nightly Scorer")
    parser.add_argument("--channel", type=str, default=DEFAULT_CHANNEL, help="Slack channel to post picks to (default: hockey)")
    parser.add_argument("--date", type=str, default=None, help="Target slate date YYYY-MM-DD")
    parser.add_argument("--md-file", type=str, default=None, help="Process local markdown file (e.g. todays_splits/jd_picks.md) without Chrome")
    parser.add_argument("--providers", type=str, default="openai,gemini", help="AI providers to assess JD picks (default: openai,gemini)")
    parser.add_argument("--skip-pikkit", action="store_true", help="Skip refreshing Pikkit NHL data before analysis")
    parser.add_argument("--commentary", action="store_true", default=True, help="Include game commentary")
    parser.add_argument("--force", action="store_true", help="Bypass active hours / last URL check")
    parser.add_argument("--force-reanalyze", action="store_true", help="Force re-running Gemini + OpenAI pick pipeline")
    parser.add_argument("--force-post", action="store_true", help="Force re-posting Slack cards and ranked summary")
    parser.add_argument("--grade-only", action="store_true", help="Grade finished JD picks and update live summary immediately")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions without posting to Slack")
    parser.add_argument("--last_blog", type=str, default=str(REPO_DIR / "last_jd_link.html"), help="Filename to store/read the last processed URL")
    args = parser.parse_args()

    if args.grade_only:
        refresh_jd_live_grading_summary(target_date=args.date, channel=args.channel, dry_run=args.dry_run)
        return

    # Single-instance process lock so overlapping cron / watchdog triggers can never stack or double-post
    jd_lock_fd = None
    if not args.dry_run:
        try:
            import fcntl
            jd_lock_fd = open("/tmp/betsy_monitor_jd.lock", "w", encoding="utf-8")
            os.set_inheritable(jd_lock_fd.fileno(), False)
            fcntl.flock(jd_lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            jd_lock_fd.write(f"{os.getpid()}:{datetime.now(ZoneInfo('America/New_York')).isoformat()}\n")
            jd_lock_fd.flush()
        except BlockingIOError:
            print("⚡ [monitor_jd] Another monitor_jd.py instance is already active (/tmp/betsy_monitor_jd.lock held); skipping duplicate run.")
            return
        except Exception as lock_exc:
            print(f"[monitor_jd] Warning acquiring /tmp/betsy_monitor_jd.lock: {lock_exc}")

    # If --md-file is passed (or --force with existing todays_splits/jd_picks.md when Chrome is not needed)
    if args.md_file:
        run_jd_monitor(
            md_path=Path(args.md_file),
            target_date=args.date,
            channel=args.channel,
            providers=args.providers,
            force_reanalyze=args.force_reanalyze,
            force_post=args.force_post,
            dry_run=args.dry_run,
        )
        return

    now_est = datetime.now(ZoneInfo("America/New_York"))
    if not args.force and not is_jd_active_hours(now_est):
        print(f"⏰ [monitor-jd] Current time {now_est.strftime('%I:%M %p %Z')} is outside active window. Skipping cleanly.")
        sys.exit(0)

    last_url = None
    if os.path.exists(args.last_blog):
        with open(args.last_blog, "r", encoding="utf-8") as f:
            last_url = f.read().strip()

    state_meta = load_state().get("last_article_meta") or {}
    prev_hash = state_meta.get("content_hash") if state_meta.get("url") == last_url else None

    # 1. Primary HTTP + Revision-Aware Scraper: detects BOTH brand-new JD blog URLs AND
    #    mid-day / evening edits on the SAME URL (e.g. when JD posts 1 early game the night
    #    before and adds the evening NHL slate the next afternoon).
    http_art = fetch_latest_jd_article_http(include_commentary=args.commentary)
    if http_art and http_art.get("url") and http_art.get("picks_md"):
        current_url = http_art["url"]
        new_hash = http_art["content_hash"]
        mod_time = http_art.get("modified_time") or ""
        url_or_revision_changed = (current_url != last_url) or (new_hash != prev_hash)
        if url_or_revision_changed or args.force:
            reason = "forced run" if (args.force and not url_or_revision_changed) else (
                "new blog URL" if current_url != last_url else f"updated article revision (modified={mod_time or 'changed'})"
            )
            print(f"🏒 [monitor_jd] Processing JD blog ({reason}): {current_url}")
            todays_jd_path = REPO_DIR / "todays_splits" / "jd_picks.md"
            todays_jd_path.parent.mkdir(parents=True, exist_ok=True)
            todays_jd_path.write_text(http_art["picks_md"], encoding="utf-8")

            if not args.skip_pikkit and not args.dry_run:
                subprocess.run(
                    [sys.executable, str(REPO_DIR / "pikkit_get_league.py"), "--sport", "nhl", "--refresh-events", "--force"],
                    cwd=str(REPO_DIR),
                    check=False,
                )

            processed_cnt = run_jd_monitor(
                md_path=todays_jd_path,
                target_date=args.date,
                channel=args.channel,
                providers=args.providers,
                force_reanalyze=args.force_reanalyze,
                force_post=args.force_post,
                dry_run=args.dry_run,
            )
            if not args.dry_run:
                with open(args.last_blog, "w", encoding="utf-8") as f:
                    f.write(current_url)
                st_now = load_state()
                st_now["last_article_meta"] = {
                    "url": current_url,
                    "modified_time": mod_time,
                    "content_hash": new_hash,
                    "pick_count": processed_cnt,
                    "checked_at": datetime.now(ZoneInfo("America/New_York")).isoformat(),
                }
                save_state(st_now)
        else:
            st_now = load_state()
            st_now.setdefault("last_article_meta", {})["checked_at"] = datetime.now(ZoneInfo("America/New_York")).isoformat()
            save_state(st_now)
            refresh_jd_live_grading_summary(target_date=args.date, channel=args.channel, dry_run=args.dry_run)
        return

    from playwright_mcp_driver import connect_playwright_mcp

    driver = None
    try:
        driver = connect_playwright_mcp(role="jd")
    except Exception as e:
        print(f"⚠️ [monitor-jd] Could not connect to Playwright MCP VSiN pool 8935/8932 ({e}); trying Chrome 9222 fallback...")
        try:
            from test5 import connect_selenium_chrome
            driver = connect_selenium_chrome("9222")
        except Exception as e2:
            fallback_md = REPO_DIR / "todays_splits" / "jd_picks.md"
            fallback_hash = (
                hashlib.md5(fallback_md.read_bytes()).hexdigest()
                if fallback_md.is_file()
                else ""
            )
            if fallback_hash and (fallback_hash != prev_hash or args.force):
                print(f"⚠️ [monitor-jd] Chrome 9222 fallback also unavailable ({e2}); processing updated todays_splits/jd_picks.md...")
                processed_cnt = run_jd_monitor(
                    md_path=fallback_md,
                    target_date=args.date,
                    channel=args.channel,
                    providers=args.providers,
                    force_reanalyze=args.force_reanalyze,
                    force_post=args.force_post,
                    dry_run=args.dry_run,
                )
                if not args.dry_run:
                    st_now = load_state()
                    st_now["last_article_meta"] = {
                        "url": last_url or "",
                        "modified_time": "",
                        "content_hash": fallback_hash,
                        "pick_count": processed_cnt,
                        "checked_at": datetime.now(ZoneInfo("America/New_York")).isoformat(),
                    }
                    save_state(st_now)
            else:
                print(f"⚠️ [monitor-jd] Chrome 9222 fallback unavailable ({e2}) and todays_splits/jd_picks.md unchanged; running live grading refresh only.")
                refresh_jd_live_grading_summary(target_date=args.date, channel=args.channel, dry_run=args.dry_run)
            return

    jd_handle = None
    try:
        jd_handle = get_or_open_jd_tab(driver)
        current_url = get_latest_blog_url(driver)
        if current_url:
            from vsin_captcha_guard import (
                check_driver_for_vsin_captcha,
                enforce_vsin_rate_limit,
                is_vsin_captcha_tripped,
            )
            if is_vsin_captcha_tripped():
                print("🛑 [monitor_jd] VSiN CAPTCHA tripwire is active; aborting article load.")
                return
            enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_jd.py (article)")
            driver.get(current_url)
            if check_driver_for_vsin_captcha(driver, caller="monitor_jd.py", context_url=current_url):
                return
            picks_data = extract_picks(driver, args.commentary)
            new_hash = hashlib.md5((picks_data or "").encode("utf-8", errors="ignore")).hexdigest() if picks_data else ""
            if picks_data and (current_url != last_url or new_hash != prev_hash or args.force):
                print(f"🏒 [monitor_jd] New or updated JD blog detected: {current_url}")
                todays_jd_path = REPO_DIR / "todays_splits" / "jd_picks.md"
                todays_jd_path.parent.mkdir(parents=True, exist_ok=True)
                todays_jd_path.write_text(picks_data, encoding="utf-8")

                if not args.skip_pikkit and not args.dry_run:
                    subprocess.run(
                        [sys.executable, str(REPO_DIR / "pikkit_get_league.py"), "--sport", "nhl", "--refresh-events", "--force"],
                        cwd=str(REPO_DIR),
                        check=False,
                    )

                processed_cnt = run_jd_monitor(
                    md_path=todays_jd_path,
                    target_date=args.date,
                    channel=args.channel,
                    providers=args.providers,
                    force_reanalyze=args.force_reanalyze,
                    force_post=args.force_post,
                    dry_run=args.dry_run,
                    source_url=current_url,
                )

                if not args.dry_run:
                    with open(args.last_blog, "w", encoding="utf-8") as f:
                        f.write(current_url)
                    st_now = load_state()
                    st_now["last_article_meta"] = {
                        "url": current_url,
                        "modified_time": "",
                        "content_hash": new_hash,
                        "pick_count": processed_cnt,
                        "checked_at": datetime.now(ZoneInfo("America/New_York")).isoformat(),
                    }
                    save_state(st_now)
            else:
                refresh_jd_live_grading_summary(target_date=args.date, channel=args.channel, dry_run=args.dry_run)
        else:
            refresh_jd_live_grading_summary(target_date=args.date, channel=args.channel, dry_run=args.dry_run)
    finally:
        close_jd_tab(driver, jd_handle)


if __name__ == "__main__":
    main()
