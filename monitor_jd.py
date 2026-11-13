#!/usr/bin/env python3
"""
monitor_jd.py

Monitors Jonathan Davis's (JD) VSiN NHL Picks & Props — exact same architecture as
sicscore_picks.py + monitor_chao.py:
1. Scrapes or reads JD's NHL picks article (`todays_splits/jd_picks.md`) and extracts all:
   - 1+ unit plays and player props,
   - 3-star plays (usually strong edge plays),
   - 2-unit SOG (shots on goal) parlays.
2. Links each play to `sports.data` (`sport='NHL'`) and upserts into `temp.picks`
   (`expert_name='Jonathan Davis'`, `sport='NHL'`, `prop`, `sports_data_id`, `slack_message_id`).
3. Assesses JD's picks with Gemini (Gemini 4 Carbon) + OpenAI (`run_pick_pipeline.py --providers openai,gemini`).
   If there is an injured or returning player mentioned in JD's game breakdown, passes that injury
   context into the AI prompt so the AI score decides how good the play is.
4. Includes any other VSiN cappers who like another play in that same game (`sports_data_id`),
   without requiring those other cappers' plays to be graded by OpenAI.
5. Posts a summary Block Kit card for each JD pick to `#vsin-nhl-ai-sorted` (`C0C5KRJ2SGK`) with 2 CTA buttons:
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
DEFAULT_CHANNEL = "vsin-nhl-ai-sorted"
VSIN_AI_SORTED_CHANNEL_ID = "C0C5KRJ2SGK"
BETSY_CHANNEL = "betsy"
STATE_FILE = REPO_DIR / "sent_jd_pick_alerts.json"
BASE_WEB_URL = os.environ.get("BETSY_BASE_URL", "https://betsy.vegas").rstrip("/")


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
    "matthew tkachuk": ["Florida", "Panthers"],
    "aleksander barkov": ["Florida", "Panthers"],
    "jared mccann": ["Seattle", "Kraken"],
    "matty beniers": ["Seattle", "Kraken"],
    "nazem kadri": ["Calgary", "Flames"],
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

    current_url = getattr(driver, "current_url", "") or ""
    if "betting-splits" in current_url:
        get_or_open_jd_tab(driver)
    driver.get(TARGET_URL)
    try:
        WebDriverWait(driver, 30).until(
            EC.presence_of_element_located((By.CLASS_NAME, "td-main-content-wrap"))
        )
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


def extract_picks(driver, include_commentary=True):
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    content_output = []
    WebDriverWait(driver, 30).until(EC.presence_of_element_located((By.CLASS_NAME, "td-post-sharing-bottom")))
    elements = driver.find_elements(By.CSS_SELECTOR, ".td-post-content p, .td-post-content li")
    if not elements:
        elements = driver.find_elements(By.TAG_NAME, "p")
    for el in elements:
        text = (el.text or "").strip()
        if not text:
            continue
        lower_text = text.lower()
        tag = (el.tag_name or "p").lower()
        is_pick_item = (
            tag == "li"
            or "predictions and best bets" in lower_text
            or "predictions & best bets" in lower_text
            or "expert picks" in lower_text
            or lower_text.startswith("best bets")
            or bool(re.search(r"[–\-]\s*(?:\d+(?:\.\d+)?|[½¼¾])\s*units?\b", lower_text))
        )
        if is_pick_item:
            content_output.append(f"*PICKS:* {text}")
        elif include_commentary:
            if (len(text) > 35 or " at " in lower_text or " vs" in lower_text) and not text.startswith("VSiN"):
                content_output.append(f"_Commentary:_ {text}")
    return "\n\n".join(content_output)


# ---------------------------------------------------------------------------
# Parsing JD's 1+ Unit Plays, Props, 3-Star Plays & 2-Unit SOG Parlays
# ---------------------------------------------------------------------------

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
        clean_s = sent.replace("_Commentary:_", "").strip()
        if injury_pattern.search(clean_s):
            notes.append(clean_s)
    return " | ".join(notes[:2])


def parse_jd_markdown_picks(md_text: str) -> list[dict]:
    """
    Parses JD's markdown article (`todays_splits/jd_picks.md`) and extracts all:
    - 1+ unit plays and props (`>= 1.0` units),
    - 3-star plays (`3 star`, `3-star`, `***`),
    - 2-unit SOG parlays (`2+ shots/... – 2 units`).
    Deduplicates plays while attaching the matchup header, game commentary, and injury notes.
    """
    if not md_text:
        return []

    raw_lines = [ln.strip() for ln in md_text.splitlines() if ln.strip()]
    current_matchup = ""
    current_commentary: list[str] = []
    in_picks_block = False
    extracted_by_key: dict[str, dict] = {}

    matchup_re = re.compile(
        r"(?:_Commentary:_\s*)?(?:([A-Za-z .'\-]+?)\s*\([+-]\d+\)\s+(?:at|vs\.?)\s+([A-Za-z .'\-]+?)\s*\([+-]\d+\)|([A-Za-z .'\-]+?\s+(?:vs\.?|at)\s+[A-Za-z .'\-]+?)\s*[–\-]\s*(?:Total|\d{1,2}(?::\d{2})?\s*[ap]\.?m\.?))",
        re.IGNORECASE,
    )
    units_re = re.compile(r"[–\-]\s*(\d+(?:\.\d+)?)\s*units?\b", re.IGNORECASE)
    stars_re = re.compile(r"(?:\b(\d+)\s*[-\s]?stars?\b|\*{3})", re.IGNORECASE)

    for idx, line in enumerate(raw_lines):
        m_hdr = matchup_re.search(line)
        if m_hdr:
            if m_hdr.group(1) and m_hdr.group(2):
                current_matchup = f"{m_hdr.group(1).strip()} at {m_hdr.group(2).strip()}"
            else:
                current_matchup = re.sub(r"^_Commentary:_\s*", "", m_hdr.group(3) or "").strip()
            current_commentary = [line]
            in_picks_block = False
            continue

        if line.startswith("_Commentary:_") or (not line.startswith("*PICKS:*") and not units_re.search(line) and len(line) > 65):
            if in_picks_block:
                current_commentary = []
                in_picks_block = False
            current_commentary.append(line)
            continue

        # Check if this line is a pick line or inside a *PICKS:* block
        if line.startswith("*PICKS:*"):
            in_picks_block = True
        clean_line = re.sub(r"^\*PICKS:\*\s*", "", line).strip()
        if clean_line.lower().startswith("nhl predictions and best bets") or clean_line.lower().startswith("here are tonight"):
            in_picks_block = True
            continue

        m_u = units_re.search(clean_line)
        m_s = stars_re.search(clean_line)
        if not m_u and not m_s:
            continue

        units = float(m_u.group(1)) if m_u else 1.0
        stars = 3 if (m_s and (m_s.group(0) == "***" or m_s.group(1) == "3")) else (int(m_s.group(1)) if (m_s and m_s.group(1)) else 0)

        is_sog_parlay = bool(
            "/" in clean_line
            and re.search(r"\bshots\b|\bsog\b", clean_line, re.IGNORECASE)
            and units >= 2.0
        )
        is_three_star = (stars >= 3) or ("3 star" in clean_line.lower()) or ("3-star" in clean_line.lower())

        # Qualify if >= 1.0 unit OR 3-star play OR 2-unit SOG parlay
        if units < 1.0 and not is_three_star and not is_sog_parlay:
            continue

        # Core play text (without trailing `– X units`)
        core_play = units_re.sub("", clean_line).strip()
        core_play = re.sub(r"\s*[–\-]\s*$", "", core_play).strip()
        norm_key = re.sub(r"\s+", " ", core_play.lower().replace("½", ".5"))

        # Classify prop vs game/team play
        lower_core = core_play.lower()
        is_prop = bool(
            is_sog_parlay
            or re.search(r"\b(?:assist|assists|point|points|shots|sog|saves|goal|goals|blocked|anytime)\b", lower_core)
        ) and not bool(re.search(r"\bteam\s+total\b|\bgame\s+goal\b", lower_core))

        comm_text = " ".join(c.replace("_Commentary:_", "").strip() for c in current_commentary)
        inj_note = extract_injury_notes(comm_text)

        if norm_key in extracted_by_key:
            existing = extracted_by_key[norm_key]
            if current_matchup and not existing.get("matchup_hint"):
                existing["matchup_hint"] = current_matchup
            if comm_text and len(comm_text) > len(existing.get("commentary", "")):
                existing["commentary"] = comm_text
            if inj_note and not existing.get("injury_note"):
                existing["injury_note"] = inj_note
        else:
            tags = []
            if is_three_star:
                tags.append("3 Stars")
            if is_sog_parlay:
                tags.append("2u SOG Parlay")
            elif units >= 1.5:
                tags.append(f"{units:g}u Play")
            else:
                tags.append(f"{units:g}u")

            extracted_by_key[norm_key] = {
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

    return list(extracted_by_key.values())


def resolve_jd_game_link(cur, pick_info: dict, target_date: str | None = None) -> int | None:
    """
    Resolves `sports.data.id` for a JD NHL pick using:
    1. Exact `target_date` NHL games in `sports.data` matched against `matchup_hint`, `NHL_PLAYER_TEAM_HINTS`, or `core_play`,
    2. `sicscore_picks.resolve_game_link` fallback.
    """
    from sicscore_picks import resolve_game_link

    core_play = pick_info.get("core_play") or ""
    matchup_hint = pick_info.get("matchup_hint") or ""
    lower_play = core_play.lower()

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
                mh_low = matchup_hint.lower()
                for gid, aw, hm in same_day_games:
                    if (aw and aw.lower() in mh_low) or (hm and hm.lower() in mh_low):
                        return gid
            # 1b. Check NHL_PLAYER_TEAM_HINTS against same-day games
            for player_key, team_hints in NHL_PLAYER_TEAM_HINTS.items():
                if player_key in lower_play:
                    for gid, aw, hm in same_day_games:
                        g_str = f"{aw} {hm}".lower()
                        if any(th.lower() in g_str for th in team_hints):
                            return gid
            # 1c. Check core_play / commentary against same-day games
            for gid, aw, hm in same_day_games:
                if (aw and aw.lower() in lower_play) or (hm and hm.lower() in lower_play):
                    return gid

    # 2. Try matchup_hint via resolve_game_link
    if matchup_hint:
        sd_id = resolve_game_link(cur, "NHL", matchup_hint, target_date=target_date)
        if sd_id and sd_id > 0:
            return sd_id

    # 3. Check NHL player team hints via resolve_game_link
    for player_key, team_hints in NHL_PLAYER_TEAM_HINTS.items():
        if player_key in lower_play:
            for th in team_hints:
                sd_id = resolve_game_link(cur, "NHL", th, target_date=target_date)
                if sd_id and sd_id > 0:
                    return sd_id

    # 4. Try core_play directly
    sd_id = resolve_game_link(cur, "NHL", core_play, target_date=target_date)
    if sd_id and sd_id > 0:
        return sd_id

    # 4. Fallback: query NHL games on target_date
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
            aw_nick = (aw or "").split()[-1].lower()
            hm_nick = (hm or "").split()[-1].lower()
            if (aw_nick and aw_nick in combined_text) or (hm_nick and hm_nick in combined_text):
                return gid

    return None


def upsert_jd_picks_to_db(
    cur,
    parsed_picks: list[dict],
    target_date: str,
    slack_ts: float | None = None,
) -> list[int]:
    """
    Upserts all of JD's qualifying plays & props into `temp.picks` (`expert_name='Jonathan Davis'`,
    `sport='NHL'`, linked `sports_data_id`, `slack_message_id`).
    """
    upserted_mids: list[int] = []
    for p in parsed_picks:
        sd_id = resolve_jd_game_link(cur, p, target_date=target_date)
        pick_text = p["pick_text"]
        mid = generate_jd_mid("NHL", p["core_play"], target_date)
        vsingameid = f"JD_NHL_{target_date.replace('-', '')}_{mid}"
        is_prop = bool(p["is_prop"])

        cur.execute(
            """
            INSERT INTO temp.picks (
                mid, vsingameid, sport, expert_name, pick_text, prop,
                sports_data_id, slack_message_id
            )
            VALUES (%s, %s, 'NHL', 'Jonathan Davis', %s, %s, %s, %s)
            ON CONFLICT (mid) DO UPDATE SET
                pick_text = EXCLUDED.pick_text,
                prop = EXCLUDED.prop,
                sports_data_id = COALESCE(EXCLUDED.sports_data_id, temp.picks.sports_data_id),
                slack_message_id = COALESCE(EXCLUDED.slack_message_id, temp.picks.slack_message_id),
                modified_at = NOW()
            """,
            (mid, vsingameid, pick_text, is_prop, sd_id, slack_ts),
        )
        p["mid"] = mid
        p["sports_data_id"] = sd_id
        upserted_mids.append(mid)
        print(
            f"[monitor_jd] Upserted JD pick mid={mid} (sports_data_id={sd_id}, prop={is_prop}): "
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
                    rec = {"G": g_val, "A": a_val, "PTS": pts_val, "S": sog_val, "display": disp}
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
    clean = re.sub(r"\s*[–\-]\s*\d+(?:\.\d+)?\s*units?.*$", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r"\s*\([+-]?\d+\)\s*$", "", clean).strip()
    clean = clean.replace("½", ".5")

    # 1. Multi-leg SOG / player prop parlay (e.g. "Reinhart 2+ shots/Bedard 2+ shots/Panarin 3+ shots")
    if "/" in clean and re.search(r"\d+\+\s*shots", clean, re.IGNORECASE):
        legs = [lg.strip() for lg in clean.split("/") if lg.strip()]
        p_stats = _fetch_nhl_player_stats_for_date(base_date)
        if not p_stats:
            return "PENDING", None, "Boxscore pending"
        leg_details = []
        all_won = True
        for leg in legs:
            m_leg = re.match(r"^([A-Za-z.\s'\-]+?)\s+(\d+)\+\s*(shots|points|assists|goals)", leg, re.IGNORECASE)
            if not m_leg:
                return "PENDING", None, f"Unparsed leg: {leg}"
            p_name = _norm_player_name(m_leg.group(1))
            req_val = int(m_leg.group(2))
            stat_k = m_leg.group(3).lower()
            rec = p_stats.get(p_name)
            if not rec:
                # Substring fallback
                rec = next((v for k, v in p_stats.items() if p_name in k or k in p_name), None)
            if not rec:
                return "PENDING", None, f"{m_leg.group(1)} not found"
            actual = rec["S"] if "shot" in stat_k else (rec["PTS"] if "point" in stat_k else (rec["A"] if "assist" in stat_k else rec["G"]))
            leg_ok = actual >= req_val
            if not leg_ok:
                all_won = False
            leg_details.append(f"{m_leg.group(1).strip()} {actual:.0f}/{req_val}+")
        return ("WIN" if all_won else "LOSS"), all_won, ", ".join(leg_details)

    # 2. Combo Team Total + 1st 10 min goal parlay (e.g. "Sabres TT Over 3.5/Kraken game Goal 1st 10 mins")
    if "/" in clean and ("tt" in clean.lower() or "team total" in clean.lower()):
        legs = [lg.strip() for lg in clean.split("/") if lg.strip()]
        m_tt = re.search(r"^(.+?)\s+(?:TT|Team\s+Total)\s+(Over|Under|O|U)\s*(\d+(?:\.\d+)?)", legs[0], re.IGNORECASE)
        if m_tt:
            side = _match_team_side(m_tt.group(1), away_team, home_team)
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
        side = _match_team_side(m_tt_jd.group(1), away_team, home_team)
        ou = m_tt_jd.group(2)[0].upper()
        line = float(m_tt_jd.group(3))
        tm_sc = a_sc if side == "away" else h_sc
        if tm_sc == line:
            return "PUSH", None, f"TT {tm_sc:.0f}"
        win = (tm_sc > line) if ou == "O" else (tm_sc < line)
        return ("WIN" if win else "LOSS"), win, f"TT {tm_sc:.0f} ({a_sc:.0f}-{h_sc:.0f})"

    # 4. Game Total (e.g. "Sharks/Kings Over 6")
    m_gt_jd = re.search(r"\b(Over|Under|O|U)\s*(\d+(?:\.\d+)?)\s*$", clean, re.IGNORECASE)
    if m_gt_jd and not is_prop:
        ou = m_gt_jd.group(1)[0].upper()
        line = float(m_gt_jd.group(2))
        tot = a_sc + h_sc
        if tot == line:
            return "PUSH", None, f"{a_sc:.0f}-{h_sc:.0f} (Push {tot:.0f})"
        win = (tot > line) if ou == "O" else (tot < line)
        return ("WIN" if win else "LOSS"), win, f"{a_sc:.0f}-{h_sc:.0f} (Tot {tot:.0f})"

    # 5. Single NHL Player Prop (e.g. "Seth Jones Over .5 assist" or "Macklin Celebrini 2+ points")
    if is_prop:
        p_stats = _fetch_nhl_player_stats_for_date(base_date)
        m_plus = re.match(r"^([A-Za-z.\s'\-]+?)\s+(\d+)\+\s*(points|assists|shots|goals)", clean, re.IGNORECASE)
        if m_plus and p_stats:
            p_norm = _norm_player_name(m_plus.group(1))
            req_val = int(m_plus.group(2))
            stat_k = m_plus.group(3).lower()
            rec = p_stats.get(p_norm) or next((v for k, v in p_stats.items() if p_norm in k or k in p_norm), None)
            if rec:
                actual = rec["PTS"] if "point" in stat_k else (rec["A"] if "assist" in stat_k else (rec["S"] if "shot" in stat_k else rec["G"]))
                win = actual >= req_val
                return ("WIN" if win else "LOSS"), win, f"{actual:.0f} {stat_k.upper()}"

        m_ou = re.match(
            r"^([A-Za-z.\s'\-]+?)(?:\s*\([^)]+\))?\s+(Over|Under|O|U)\s*(\d+(?:\.\d+)?|\.\d+)\s*(assist|assists|point|points|shot|shots|goal|goals)",
            clean,
            re.IGNORECASE,
        )
        if m_ou and p_stats:
            p_norm = _norm_player_name(m_ou.group(1))
            ou = m_ou.group(2)[0].upper()
            line = float("0" + m_ou.group(3) if m_ou.group(3).startswith(".") else m_ou.group(3))
            stat_k = m_ou.group(4).lower()
            rec = p_stats.get(p_norm) or next((v for k, v in p_stats.items() if p_norm in k or k in p_norm), None)
            if rec:
                actual = rec["A"] if "assist" in stat_k else (rec["PTS"] if "point" in stat_k else (rec["S"] if "shot" in stat_k else rec["G"]))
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
# Fetching JD Picks, Other VSiN Cappers in Same Game & Running AI Pipeline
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
    from splits_helper import CONTEXT_COLUMNS, row_to_context

    effective_date = target_date or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    cur.execute(
        """
        SELECT p.mid, p.vsingameid, p.sport, p.pick_text, p.prop, p.sports_data_id,
               p.slack_message_id, p.score_openai, p.score_gemini, p.score_gpt_oss,
               p.score_claude, p.average_score, p.ai_summary,
               p.prediction_openai_text, p.prediction_gemini_text,
               p.result, p.created_at
        FROM temp.picks p
        JOIN sports.data d ON p.sports_data_id = d.id
        WHERE p.expert_name IN ('Jonathan Davis', 'JD')
          AND p.sports_data_id IS NOT NULL
          AND p.sports_data_id > 0
          AND d.date::date = %s::date
        ORDER BY d.date ASC, p.mid ASC
        """,
        (effective_date,),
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
        cur.execute(f"SELECT {q_cols} FROM sports.data WHERE id = %s", (item["sports_data_id"],))
        g_row = cur.fetchone()
        item["game"] = row_to_context(g_row) if g_row else {}
        cur.execute("SELECT rot, is_final, status FROM sports.data WHERE id = %s", (item["sports_data_id"],))
        r_meta = cur.fetchone()
        item["rot"] = r_meta[0] if r_meta else None
        item["is_final"] = bool(r_meta[1] or str(r_meta[2] or "").lower() in ("finished", "closed", "final", "complete")) if r_meta else False
        item["other_vsin_cappers"] = fetch_other_vsin_cappers_for_game(cur, item["sports_data_id"], exclude_mid=item["mid"])
        results.append(item)
    return results


def run_pipeline_for_jd_pick(
    pick_item: dict,
    extra_meta: dict | None = None,
    providers: str = "openai,gemini",
    dry_run: bool = False,
) -> bool:
    """
    Runs `run_pick_pipeline.py --providers openai,gemini` for a JD pick.
    If there is an injured or returning player noted in `extra_meta['injury_note']`,
    includes it in the prompt context so Gemini 4 Carbon + OpenAI let the AI score decide
    how good the play is!
    """
    mid = pick_item["mid"]
    sd_id = pick_item["sports_data_id"]
    pick_text = pick_item["pick_text"]
    vsingameid = pick_item["vsingameid"] or f"JD_NHL_{mid}"
    game = pick_item.get("game") or {}
    away = game.get("away_team") or ""
    home = game.get("home_team") or ""
    game_date = str(game.get("date") or "")[:10] or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    extra_meta = extra_meta or {}
    inj_note = (extra_meta.get("injury_note") or "").strip()
    comm = (extra_meta.get("commentary") or "").strip()

    enriched_pick = f"{pick_text} ({away} @ {home})"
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
        "--sports-data-id", str(sd_id),
        "--date", game_date,
        "--sport", "NHL",
        "--providers", providers,
        "--skip-slack",
        "--overwrite-scores",
        "--max-age", "864000",
    ]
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
    `post_slack.py --alert` with the 2 required CTA buttons:
    1. Read Analysis & Continue Talking to Models (`url:`)
    2. Add to Underdog (`underdog_url:`)
    Plus includes any other VSiN cappers who like another play in that game (`vsin:`).
    """
    game = pick_item.get("game") or {}
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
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
    extra_meta = extra_meta or {}

    gem_score = pick_item.get("score_gemini")
    openai_score = pick_item.get("score_openai")
    avg_score = pick_item.get("average_score")
    eff_score = float(avg_score) if avg_score is not None else (float(gem_score) if gem_score is not None else None)
    is_sub_4_fade = bool(eff_score is not None and eff_score < 4.0)

    badge_parts = ["Jonathan Davis (NHL)"]
    if "3 Stars" in pick_text or extra_meta.get("is_three_star"):
        badge_parts.append("⭐⭐⭐ 3-Star Play")
    if "2u SOG Parlay" in pick_text or extra_meta.get("is_sog_parlay"):
        badge_parts.append("🏒 2-Unit SOG Parlay")
    if extra_meta.get("injury_note"):
        badge_parts.append("🏥 Injury Factor (AI Scored)")
    if is_sub_4_fade:
        badge_parts.append("🔄 SUB-4.0 AI FADE CANDIDATE")

    model_breakdown = []
    if gem_score is not None:
        model_breakdown.append(f"Gemini 4 Carbon: {float(gem_score):.1f}/10")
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

    instruction = f"Take {clean_play} in {away} @ {home}"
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
        f"matchup: {away} @ {home}",
    ]
    if other_vsin_str:
        msg_parts.append(f"vsin: {other_vsin_str}")
    if score_display:
        msg_parts.append(f"ai_score: {score_display}")
    if pick_item.get("ai_summary"):
        msg_parts.append(f"ai_summary: {pick_item['ai_summary'].strip()}")
    msg_parts.append(f"url: {analysis_url}")
    msg_parts.append(f"bovada_url: {bovada_url}")
    msg_parts.append(f"underdog_url: {underdog_url}")

    return " ".join(part for part in msg_parts if part).strip()


def compute_jd_rank_key(pick_item: dict) -> tuple:
    gem = float(pick_item.get("score_gemini") or 0.0)
    avg = float(pick_item.get("average_score") or gem)
    align = pick_item.get("alignment") or {}
    matches_most = 1.0 if align.get("matches_most") else 0.0
    pt = pick_item.get("pick_text") or ""
    is_3star = 1.0 if "3 Stars" in pt else 0.0
    is_sog_2u = 1.0 if "2u SOG Parlay" in pt else 0.0
    composite = gem * 0.50 + avg * 0.35 + is_3star * 0.60 + is_sog_2u * 0.45 + matches_most * 0.50
    return (round(composite, 3), avg, gem, matches_most)


def format_jd_ranked_summary_message(
    picks: list[dict],
    date_label: str,
    extra_by_mid: dict[int, dict] | None = None,
    base_url: str = BASE_WEB_URL,
) -> str:
    """
    Formats the ranked Best-to-Worst summary of JD's NHL plays & props, including:
    - Live immediate nightly grading (`✅ WON`, `❌ LOST`, `🔄 SUB-4.0 FADE WON`),
    - Confidence Booster banner when all recommended picks won or when Recommended + Sub-4.0 Fades are performing well,
    - Other VSiN cappers in each game,
    - 3-Star, 2u SOG Parlay, and Injury-Adjusted AI tags,
    - Direct links for Read Analysis & Continue Talking to Models and Add to Underdog.
    """
    extra_by_mid = extra_by_mid or {}
    ranked = sorted(picks, key=compute_jd_rank_key, reverse=True)

    rec_wins = rec_losses = 0
    fade_wins = fade_losses = 0
    for p in ranked:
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

    lines = [
        "🏒 *Jonathan Davis (JD) & Betsy AI — Ranked NHL Best Bets, Props & SOG Parlays*",
        f"📅 _Slate Date: {date_label} | Graded Live Throughout the Night (Gemini 4 Carbon + OpenAI)_",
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
        game = p.get("game") or {}
        away = game.get("away_team") or "Away"
        home = game.get("home_team") or "Home"
        pick_text = (p.get("pick_text") or "").strip()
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

        meta = extra_by_mid.get(mid) or {}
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

        lines.append(f"{medal} *#{idx}: {pick_text}* _({away} @ {home})_ — {status_badge}")
        lines.append(
            f"   • 🤖 *Gemini 4 Carbon:* {gem_str} | *OpenAI:* `{oai_str}` | *Composite:* `{avg_str}`{inj_str}"
        )
        lines.append(
            f"   • 🔗 <{analysis_link}|💬 Read Analysis & Continue Talking to Models>  |  <{bovada_link}|🎰 Bet $250 on Bovada>  |  <{underdog_link}|🐶 Add to Underdog>{other_line}"
        )
        lines.append("")

    return "\n".join(lines).strip()


def refresh_jd_live_grading_summary(target_date: str | None = None, channel: str = DEFAULT_CHANNEL, dry_run: bool = False) -> int:
    """
    Called immediately by `update_live_scores.py` whenever an NHL game finishes during the night:
    grades JD's picks in `temp.picks` and updates the live Slack summary & cards.
    """
    from monitor_chao import evaluate_market_alignment, post_to_slack_cmd

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    updated = grade_jd_picks(cur, lookback_days=7, force=False)
    picks = fetch_jd_picks_with_games(cur, target_date=target_date)
    conn.close()

    if not picks:
        return updated

    for p in picks:
        p["alignment"] = evaluate_market_alignment(p)

    state = load_state()
    state.setdefault("thread_summaries", {})
    date_label = target_date or str((picks[0].get("game") or {}).get("date") or "")[:10] or dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    summary_entry = state["thread_summaries"].get(date_label) or {}
    existing_summary_ts = summary_entry.get("summary_ts")

    if existing_summary_ts or updated > 0:
        msg = format_jd_ranked_summary_message(picks, date_label=date_label)
        ok, new_ts = post_to_slack_cmd(
            msg,
            channel=channel,
            update_ts=existing_summary_ts,
            is_alert=False,
            dry_run=dry_run,
        )
        if ok and not dry_run:
            state["thread_summaries"][date_label] = {
                "summary_ts": new_ts or existing_summary_ts,
                "updated_at": dt.datetime.now(ZoneInfo("America/New_York")).isoformat(),
            }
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
    model_title = "Gemini 4 Carbon" if is_gemini else "OpenAI"

    def _sort_key(p: dict):
        sc = p.get(score_col)
        avg = p.get("average_score")
        return (
            float(sc) if sc is not None else -1.0,
            float(avg) if avg is not None else -1.0,
        )

    ordered = sorted(picks, key=_sort_key, reverse=True)
    header = [
        f"*== {model_title}: JD's 1+ Unit NHL Picks Analysis ({date_label}) ===*",
        f"# {model_title} Full Reviews — Jonathan Davis (JD) 1+ Unit NHL Plays & Props",
        f"**Slate Date:** {date_label} | **Total Qualifying Plays Reviewed:** {len(ordered)}",
        "",
        "---",
        "",
    ]
    sections: list[str] = []
    for idx, p in enumerate(ordered, start=1):
        mid = p["mid"]
        game = p.get("game") or {}
        away = game.get("away_team") or "Away"
        home = game.get("home_team") or "Home"
        pick_text = (p.get("pick_text") or "").strip()
        sc = p.get(score_col)
        avg = p.get("average_score")
        sc_str = f"{float(sc):.1f}/10" if sc is not None else "N/A"
        avg_str = f"{float(avg):.2f}/10" if avg is not None else "N/A"
        meta = extra_by_mid.get(mid) or {}
        inj_note = (meta.get("injury_note") or "").strip()
        body = (p.get(text_col) or "").strip()
        if not body:
            body = (p.get("ai_summary") or "No review text recorded.").strip()

        sec_lines = [
            f"## {idx}. {pick_text} ({away} @ {home})",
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

    return "\n".join(header + sections).strip()


def run_jd_monitor(
    md_path: Path | None = None,
    target_date: str | None = None,
    channel: str = DEFAULT_CHANNEL,
    providers: str = "openai,gemini",
    force_reanalyze: bool = False,
    force_post: bool = False,
    dry_run: bool = False,
) -> int:
    """
    End-to-end JD pipeline (identical flow to sicscore_picks.py + monitor_chao.py):
    1. Posts the original markdown of JD's picks (`jd_picks.md`) as a collapsible file (`--snippet`) to declutter.
    2. Parses JD's 1+ unit plays/props, 3-star plays, and 2u SOG parlays from `jd_picks.md`.
    3. Links each to `sports.data` (`NHL`) and upserts into `temp.picks`.
    4. Grades any finished games right away (`grade_jd_picks`).
    5. Runs Gemini + OpenAI (`run_pick_pipeline.py --providers openai,gemini`) with injury context.
    6. Posts ONE consolidated file post for OpenAI and ONE consolidated file post for Gemini
       containing their reviews of the 1+ unit picks inside the thread of JD's original picks file post.
    7. Posts a summary Block Kit card for each play with the 3 CTA buttons + other VSiN cappers in that game.
    8. Posts/updates the Ranked Best-to-Worst JD summary.
    """
    from monitor_chao import evaluate_market_alignment, is_pick_analysis_valid, post_to_slack_cmd

    md_file = md_path or (REPO_DIR / "todays_splits" / "jd_picks.md")
    if not md_file.is_file():
        print(f"[monitor_jd] Markdown file not found at {md_file}")
        return 0

    md_text = md_file.read_text(encoding="utf-8")
    parsed_picks = parse_jd_markdown_picks(md_text)
    if not parsed_picks:
        print(f"[monitor_jd] No qualifying 1+ unit / 3-star / 2u SOG parlay picks found in {md_file}")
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

    if force_post or not article_ts:
        article_title = f"🏒 JD NHL Picks & Commentary ({target_date}).md"
        print(f"\n📄 [monitor_jd] Uploading original JD picks markdown as a file to #{channel} ({article_title})...")
        ok_art, posted_art_ts = post_jd_slack_snippet(
            content=md_text,
            channel=channel,
            title=article_title,
            reply_to=None,
            slack_provider="gemini",
            dry_run=dry_run,
        )
        if ok_art and posted_art_ts and not dry_run:
            article_ts = posted_art_ts
            article_entry["article_ts"] = article_ts
            article_entry["posted_at"] = dt.datetime.now(ZoneInfo("America/New_York")).isoformat()
            state["article_threads"][target_date] = article_entry
            save_state(state)

    slack_ts_float = None
    if article_ts:
        try:
            slack_ts_float = float(article_ts)
        except Exception:
            slack_ts_float = None

    print(f"[monitor_jd] Extracted {len(parsed_picks)} qualifying JD pick(s) for slate date {target_date}.")
    upsert_jd_picks_to_db(cur, parsed_picks, target_date=target_date, slack_ts=slack_ts_float)
    extra_by_mid = {p["mid"]: p for p in parsed_picks if p.get("mid")}

    # Immediately grade any finished games right away
    grade_jd_picks(cur, lookback_days=14, force=True)

    picks = fetch_jd_picks_with_games(cur, target_date=target_date)
    if not picks:
        print(f"[monitor_jd] No linked JD picks found in temp.picks for {target_date}.")
        conn.close()
        return 0

    # Assess JD's picks with Gemini + OpenAI
    reanalyzed_any = False
    for p in picks:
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

    # Re-fetch after AI pipeline & re-run immediate grading
    grade_jd_picks(cur, lookback_days=14, force=False)
    picks = fetch_jd_picks_with_games(cur, target_date=target_date)
    conn.close()

    # 2. Post ONE file post for OpenAI and ONE file post for Gemini in the thread of JD's original picks file post
    prov_set = {pr.strip().lower() for pr in (providers or "").split(",") if pr.strip()}
    if "openai" in prov_set and (force_post or reanalyzed_any or not article_entry.get("openai_file_ts")):
        openai_md = build_jd_model_reviews_markdown(picks, provider="openai", date_label=target_date, extra_by_mid=extra_by_mid)
        openai_title = f"🤖 OpenAI Review — JD 1+ Unit NHL Picks ({target_date}).md"
        print(f"\n📎 [monitor_jd] Uploading consolidated OpenAI review file in thread {article_ts} of #{channel}...")
        ok_oai, oai_ts = post_jd_slack_snippet(
            content=openai_md,
            channel=channel,
            title=openai_title,
            reply_to=article_ts,
            slack_provider="openai",
            dry_run=dry_run,
        )
        if ok_oai and not dry_run:
            article_entry["openai_file_ts"] = oai_ts or article_ts or "posted"
            state["article_threads"][target_date] = article_entry
            save_state(state)

    if "gemini" in prov_set and (force_post or reanalyzed_any or not article_entry.get("gemini_file_ts")):
        gemini_md = build_jd_model_reviews_markdown(picks, provider="gemini", date_label=target_date, extra_by_mid=extra_by_mid)
        gemini_title = f"♊ Gemini 4 Carbon Review — JD 1+ Unit NHL Picks ({target_date}).md"
        print(f"\n📎 [monitor_jd] Uploading consolidated Gemini 4 Carbon review file in thread {article_ts} of #{channel}...")
        ok_gem, gem_ts = post_jd_slack_snippet(
            content=gemini_md,
            channel=channel,
            title=gemini_title,
            reply_to=article_ts,
            slack_provider="gemini",
            dry_run=dry_run,
        )
        if ok_gem and not dry_run:
            article_entry["gemini_file_ts"] = gem_ts or article_ts or "posted"
            state["article_threads"][target_date] = article_entry
            save_state(state)

    for p in picks:
        p["alignment"] = evaluate_market_alignment(p)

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
                "reply_ts": posted_ts or existing_reply_ts,
                "score_gemini": p.get("score_gemini"),
                "score_openai": p.get("score_openai"),
                "average_score": p.get("average_score"),
                "result": p.get("result"),
                "sent_at": dt.datetime.now(ZoneInfo("America/New_York")).isoformat(),
            }
            save_state(state)

    # Post / update the Ranked Best-to-Worst JD summary
    summary_entry = state["thread_summaries"].get(target_date) or {}
    existing_summary_ts = summary_entry.get("summary_ts") if isinstance(summary_entry, dict) else None
    summary_msg = format_jd_ranked_summary_message(
        picks,
        date_label=target_date,
        extra_by_mid=extra_by_mid,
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
        state["thread_summaries"][target_date] = {
            "summary_ts": sum_ts or existing_summary_ts,
            "updated_at": dt.datetime.now(ZoneInfo("America/New_York")).isoformat(),
        }
        save_state(state)

    return len(picks)


def main():
    parser = argparse.ArgumentParser(description="VSiN NHL JD Picks Scraper, AI Grader & Immediate Nightly Scorer")
    parser.add_argument("--channel", type=str, default=DEFAULT_CHANNEL, help="Slack channel to post picks to (default: vsin-nhl-ai-sorted)")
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

    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    chrome_options = Options()
    chrome_options.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
    driver = None
    try:
        driver = webdriver.Chrome(options=chrome_options)
    except Exception as e:
        print(f"⚠️ [monitor-jd] Could not connect to Chrome on 127.0.0.1:9222 ({e}); processing existing todays_splits/jd_picks.md...")
        run_jd_monitor(
            md_path=REPO_DIR / "todays_splits" / "jd_picks.md",
            target_date=args.date,
            channel=args.channel,
            providers=args.providers,
            force_reanalyze=args.force_reanalyze,
            force_post=args.force_post,
            dry_run=args.dry_run,
        )
        return

    jd_handle = None
    try:
        jd_handle = get_or_open_jd_tab(driver)
        current_url = get_latest_blog_url(driver)
        if current_url and (current_url != last_url or args.force):
            print(f"New blog detected: {current_url}")
            driver.get(current_url)
            picks_data = extract_picks(driver, args.commentary)
            if picks_data:
                todays_jd_path = REPO_DIR / "todays_splits" / "jd_picks.md"
                todays_jd_path.parent.mkdir(parents=True, exist_ok=True)
                todays_jd_path.write_text(picks_data, encoding="utf-8")

                if not args.skip_pikkit:
                    subprocess.run(
                        [sys.executable, str(REPO_DIR / "pikkit_get_league.py"), "--sport", "nhl", "--refresh-events", "--force"],
                        cwd=str(REPO_DIR),
                        check=False,
                    )

                run_jd_monitor(
                    md_path=todays_jd_path,
                    target_date=args.date,
                    channel=args.channel,
                    providers=args.providers,
                    force_reanalyze=args.force_reanalyze,
                    force_post=args.force_post,
                    dry_run=args.dry_run,
                )

                with open(args.last_blog, "w", encoding="utf-8") as f:
                    f.write(current_url)
        else:
            # Always run immediate grading check on existing slate picks
            refresh_jd_live_grading_summary(target_date=args.date, channel=args.channel, dry_run=args.dry_run)
    finally:
        close_jd_tab(driver, jd_handle)


if __name__ == "__main__":
    main()
