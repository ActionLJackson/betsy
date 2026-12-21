#!/usr/bin/env python3
"""
sicscore_picks.py

Monitors CFB, NFL, and NBA official plays from Sports Injury Central:
https://sicscore.com/dashboard/picks?tab=my-picks

Features:
1. Attaches to Chrome debugger (port 9222), opens an isolated tab, ensures login cookies,
   fetches the page, archives html & html.gz in todays_splits, and cleanly closes the tab.
2. Extracts CFB, NFL, and NBA posts, tracking the last seen messageID in sicscore_last_seen.json.
3. Posts new official plays to Slack (#betsy-knn for testing, #sicsports for production).
4. Uses low-effort AGY LLM (with deterministic regex fallback) to extract individual betting picks
   with star ratings (1, 2, or 3), records them in temp.picks with expert_name='DrChao', and links them to sports.data.
"""

import argparse
import datetime as dt
from datetime import timedelta
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import psycopg2
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent
COOKIES_FILE = REPO_DIR / "sicscore_cookies.json"
STATE_FILE = REPO_DIR / "sicscore_last_seen.json"
DB_DSN = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
SICSCORE_EMAIL = os.environ.get("SICSCORE_EMAIL", "wallstsports@gmail.com")
SICSCORE_PASSWORD = os.environ.get("SICSCORE_PASSWORD", "str8-c4sh-h0m13$!")


def attempt_sicscore_login(driver, email: str = SICSCORE_EMAIL, password: str = SICSCORE_PASSWORD, timeout: int = 15) -> bool:
    """
    Attempts automatic re-login on sicscore.com.
    If the browser has already pre-filled the username and password (via Chrome password manager),
    it simply clicks the 'Sign in' button without overwriting or clearing inputs.
    """
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys

    login_url = "https://sicscore.com/login?redirect=%2Fdashboard%2Fpicks%3Ftab%3Dmy-picks"
    print(f"[sicscore-login] Attempting automatic re-login on {login_url}...")
    driver.get(login_url)
    time.sleep(2)

    if "/dashboard" in driver.current_url:
        print("[sicscore-login] Already authenticated or redirected to dashboard.")
        return True

    def click_sign_in_button() -> bool:
        """Finds and clicks the primary 'Sign in' / 'Log in' button."""
        for btn in driver.find_elements(By.TAG_NAME, "button"):
            txt = btn.text.strip().lower()
            if "sign in" in txt or "log in" in txt:
                try:
                    btn.click()
                    print("[sicscore-login] Clicked Sign in button.")
                    return True
                except Exception as exc:
                    print(f"[sicscore-login] Warning clicking sign in button: {exc}")
        return False

    # Find email & password inputs
    email_elem = None
    for sel in ["input[type='email']", "input[name='email']", "input#email", "input[placeholder*='email' i]"]:
        try:
            elem = driver.find_element(By.CSS_SELECTOR, sel)
            if elem.is_displayed():
                email_elem = elem
                break
        except Exception:
            pass

    pwd_elem = None
    for sel in ["input[type='password']", "input[name='password']", "input#password"]:
        try:
            elem = driver.find_element(By.CSS_SELECTOR, sel)
            if elem.is_displayed():
                pwd_elem = elem
                break
        except Exception:
            pass

    # Trigger a user gesture click on the email input first so Chrome commits any masked autofill preview
    if email_elem:
        try:
            email_elem.click()
            time.sleep(0.5)
        except Exception:
            pass

    # Check if browser already pre-filled password (and email)
    existing_pwd = (pwd_elem.get_attribute("value") or "") if pwd_elem else ""
    existing_email = (email_elem.get_attribute("value") or "").strip() if email_elem else ""

    if existing_pwd and existing_email == email:
        print(f"[sicscore-login] Credentials pre-filled by browser (email='{existing_email}', pwd_len={len(existing_pwd)}). Clicking Sign in...")
        if not click_sign_in_button() and pwd_elem:
            pwd_elem.send_keys(Keys.ENTER)
    else:
        # Ensure email matches expected email (fix empty or doubled autofill values)
        if email_elem and existing_email != email:
            print(f"[sicscore-login] Setting email: {email} (was '{existing_email}')")
            email_elem.clear()
            time.sleep(0.2)
            if email_elem.get_attribute("value"):
                driver.execute_script("arguments[0].value = '';", email_elem)
            email_elem.send_keys(email)
            time.sleep(1)
            # Guard against Chrome autofill appending to typed email
            current_email = (email_elem.get_attribute("value") or "").strip()
            if current_email != email:
                email_elem.clear()
                driver.execute_script("arguments[0].value = '';", email_elem)
                email_elem.send_keys(email)
                time.sleep(0.5)

        # Re-check if browser pre-filled password after entering email
        existing_pwd = (pwd_elem.get_attribute("value") or "") if pwd_elem else ""
        if existing_pwd:
            print(f"[sicscore-login] Browser autofilled password (pwd_len={len(existing_pwd)}). Clicking Sign in...")
            if not click_sign_in_button() and pwd_elem:
                pwd_elem.send_keys(Keys.ENTER)
        elif pwd_elem and password:
            print("[sicscore-login] No autofill detected. Entering configured password...")
            pwd_elem.clear()
            pwd_elem.send_keys(password)
            time.sleep(0.5)
            if not click_sign_in_button():
                pwd_elem.send_keys(Keys.ENTER)

    for _ in range(timeout):
        time.sleep(1)
        if "/dashboard" in driver.current_url:
            print(f"[sicscore-login] Successfully redirected to dashboard: {driver.current_url}")
            return True

    print(f"[sicscore-login] Current URL after login attempt: {driver.current_url}")
    return "/dashboard" in driver.current_url


def pick_mid(seed_id: str, expert_name: str, pick_text: str) -> int:
    """Generates a stable 7-digit integer mid for temp.picks from seed_id, expert, and pick_text."""
    composite = f"{seed_id or ''}{expert_name or ''}{pick_text or ''}"
    digest = hashlib.md5(composite.encode("utf-8")).hexdigest()
    digits = "".join(char for char in digest if char.isdigit())
    return int(digits[:7]) if digits else 9999999


def fetch_sicscore_picks_html(port: int = 9222, wait_secs: float = 5.0) -> tuple[str, Path]:
    """
    Connects to Chrome debugger on `port`, opens an isolated tab, injects cookies if needed,
    navigates to https://sicscore.com/dashboard/picks?tab=my-picks, saves HTML and .gz archives,
    and closes only the isolated tab. Automatically logs in if a login wall is detected.
    """
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.common.by import By

    from playwright_mcp_driver import connect_headless_playwright_mcp

    driver = connect_headless_playwright_mcp(role="sicscore")
    original_window = driver.current_window_handle
    scraper_tab = None

    try:
        print(f"[sicscore] Opening isolated tab in Headless Playwright MCP pool ({driver.mcp_url})...")
        driver.switch_to.new_window("tab")
        scraper_tab = driver.current_window_handle

        # Check if we need to set cookies
        driver.get("https://sicscore.com/")
        time.sleep(1)
        if COOKIES_FILE.exists():
            try:
                with open(COOKIES_FILE, "r", encoding="utf-8") as f:
                    cookie_list = json.load(f)
                for c in cookie_list:
                    dom = str(c.get("domain") or "").lower()
                    if dom and "sicscore.com" not in dom:
                        continue
                    cookie_dict = {"name": c["name"], "value": c["value"], "domain": ".sicscore.com"}
                    if "path" in c:
                        cookie_dict["path"] = c["path"]
                    try:
                        driver.add_cookie(cookie_dict)
                    except Exception:
                        pass
            except Exception as e:
                print(f"[sicscore] Warning injecting cookies: {e}", flush=True)

        picks_url = "https://sicscore.com/dashboard/picks?tab=my-picks"
        print(f"[sicscore] Navigating to {picks_url}...")
        driver.get(picks_url)

        # Check for login redirect or auth wall
        time.sleep(2)
        if "/login" in driver.current_url or "Authentication Required" in (driver.page_source or ""):
            print("[sicscore] ⚠️ Login wall detected! Triggering automatic re-login...")
            if attempt_sicscore_login(driver):
                print(f"[sicscore] Re-navigating to {picks_url} post-login...")
                driver.get(picks_url)
                time.sleep(2)

        try:
            if hasattr(driver, "wait_for_selector"):
                if not driver.wait_for_selector(".mantine-Card-root, [data-testid='browser-time']", timeout=10):
                    raise TimeoutError("SICScore cards not attached within 10s")
            else:
                WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, ".mantine-Card-root, [data-testid='browser-time']"))
                )
        except Exception:
            # If redirected to login during the wait, attempt re-login
            if "/login" in driver.current_url or "Authentication Required" in (driver.page_source or ""):
                print("[sicscore] ⚠️ Login redirect detected after wait! Attempting re-login...")
                if attempt_sicscore_login(driver):
                    print(f"[sicscore] Re-navigating to {picks_url} post-login...")
                    driver.get(picks_url)
                    time.sleep(3)
            else:
                time.sleep(wait_secs)

        time.sleep(2)
        html = driver.page_source or ""

        # Update saved cookies with fresh browser cookies if authenticated
        is_authenticated = "/dashboard" in driver.current_url and "Authentication Required" not in html
        if is_authenticated:
            try:
                fresh_cookies = [
                    c for c in (driver.get_cookies() or [])
                    if "sicscore.com" in str(c.get("domain") or "").lower()
                ]
                if fresh_cookies:
                    with open(COOKIES_FILE, "w", encoding="utf-8") as f:
                        json.dump(fresh_cookies, f, indent=2)
            except Exception as save_err:
                print(f"[sicscore] Warning updating cookies file: {save_err}", flush=True)

        # Archive to todays_splits only when authenticated
        todays_splits = REPO_DIR / "todays_splits"
        todays_splits.mkdir(parents=True, exist_ok=True)
        now_ny = dt.datetime.now(ZoneInfo("America/New_York"))
        timestamp_str = now_ny.strftime("%Y-%m-%d_%H%M%S")

        html_dest = todays_splits / "sicscore.picks.html"
        gz_dest = todays_splits / "sicscore.picks.html.gz"
        archive_gz = todays_splits / f"sicscore.picks.{timestamp_str}.html.gz"

        if is_authenticated:
            page_bytes = html.encode("utf-8")
            html_dest.write_bytes(page_bytes)
            with gzip.open(gz_dest, "wb") as gz_f:
                gz_f.write(page_bytes)
            with gzip.open(archive_gz, "wb") as gz_f:
                gz_f.write(page_bytes)
            print(f"[sicscore] Archived {len(page_bytes):,} bytes to {gz_dest.name} and {archive_gz.name}.")
        else:
            print("[sicscore] ⚠️ Unauthenticated page state; preserving existing todays_splits archives.")
        return html, gz_dest
    finally:
        if scraper_tab is not None and scraper_tab in driver.window_handles:
            try:
                print(f"[sicscore] Closing isolated tab {scraper_tab}...")
                driver.switch_to.window(scraper_tab)
                driver.close()
            except Exception as close_exc:
                print(f"[sicscore] Warning closing scraper tab: {close_exc}")

        if original_window in driver.window_handles:
            try:
                driver.switch_to.window(original_window)
            except Exception:
                pass

        try:
            driver.quit()
        except Exception:
            pass


def parse_sicscore_posts(html: str) -> list[dict]:
    """
    Parses Mantine cards and Next.js RSC chunks from page HTML to extract CFB and NFL posts.
    Returns list of dicts ordered from newest to oldest.
    """
    # 1. Extract pick IDs from RSC stream
    pattern = re.compile(r"self\.__next_f\.push\(\[\d+,\s*(.*?)\s*\]\)", re.DOTALL)
    full_text = ""
    for m in pattern.findall(html):
        try:
            full_text += json.loads(m)
        except Exception:
            full_text += m

    # Find pickId UUIDs associated with Mantine cards
    pids = re.findall(
        r"\[[\"']\\?\$[\"'],[\"'][^\"']+[\"'],[\"']([a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})[\"'],\{[\"']withBorder[\"']:\s*true",
        full_text
    )
    if not pids:
        pids = re.findall(
            r"[\"']pickId[\"']\s*:\s*[\"']([a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})[\"']",
            full_text
        )

    # Also map pickId -> isoString from RSC stream
    iso_map = {}
    iso_items = re.findall(
        r"[\"']isoString[\"']\s*:\s*[\"']([^\"']+)[\"'].*?[\"']pickId[\"']\s*:\s*[\"']([a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})[\"']",
        full_text
    )
    for iso_str, pid in iso_items:
        iso_map[pid] = iso_str

    # 2. Extract DOM cards in order
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.find_all(class_="mantine-Card-root")

    SPORT_BADGE_MAP = {
        "NCAAB": "CBB",
        "CBB": "CBB",
        "NCAAF": "CFB",
        "CFB": "CFB",
        "NFL": "NFL",
        "NBA": "NBA",
    }

    posts = []
    for idx, card in enumerate(cards):
        pid = pids[idx] if idx < len(pids) else None
        badge = card.find("span", class_=re.compile("mantine-Badge-label"))
        raw_sport = badge.get_text(strip=True).upper() if badge else "UNKNOWN"
        sport = SPORT_BADGE_MAP.get(raw_sport, raw_sport)

        # Only CFB, NFL, NBA, and CBB (NCAAB) posts
        if sport not in ("CFB", "NFL", "NBA", "CBB"):
            continue

        time_el = card.find(attrs={"data-testid": "browser-time"})
        time_str = time_el.get_text(strip=True) if time_el else ""

        title_el = card.find(attrs={"data-size": "xl"})
        title = title_el.get_text(strip=True) if title_el else ""

        body_el = card.find(attrs={"data-size": "md"})
        body_lines = [
            line.strip()
            for p in (body_el.find_all("p") if body_el else [])
            for line in p.get_text(separator="\n").splitlines()
            if line.strip()
        ]
        if not body_lines and body_el:
            body_lines = [line.strip() for line in body_el.get_text(separator="\n").split("\n") if line.strip()]

        # Generate a fallback ID if PID was not found
        if not pid:
            raw_hash = hashlib.md5(f"{sport}_{title}_{time_str}".encode()).hexdigest()
            pid = f"sic_{sport.lower()}_{raw_hash[:12]}"

        iso_time = iso_map.get(pid, "")

        posts.append({
            "pick_id": pid,
            "sport": sport,
            "title": title,
            "time_str": time_str,
            "iso_time": iso_time,
            "body_lines": body_lines,
            "body_text": "\n".join(body_lines),
        })

    return posts


def load_last_seen_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_last_seen_state(state: dict):
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[sicscore] Warning saving state file: {e}")


def filter_posts_to_notify(posts: list[dict], state: dict, force: bool = False) -> list[dict]:
    """
    Determines which posts should be notified:
    - If force is True: selects the latest post immediately.
    - If no last_seen_mid recorded: default case -> returns ONLY the latest post [posts[0]].
    - If last_seen_mid is present: returns all posts newer than last_seen_mid (within last 15 min or unnotified).
    Returns posts in chronological order (oldest first).
    """
    if not posts:
        return []

    if force:
        print(f"[sicscore] Force flag enabled: selecting latest post ({posts[0]['title']}).")
        return [posts[0]]

    last_seen_mid = state.get("last_seen_mid")
    last_notified_at = state.get("last_notified_at")
    notified_mids = set(state.get("notified_mids") or [])

    if not last_seen_mid and not notified_mids:
        # Default / initial run: post only the latest message
        print(f"[sicscore] Initial run / no previous state: selecting single latest post ({posts[0]['title']}).")
        return [posts[0]]

    if notified_mids:
        new_posts = [p for p in posts if p["pick_id"] not in notified_mids]
        return list(reversed(new_posts))

    # Check which posts are new (appearing before the last_seen_mid in the list)
    new_posts = []
    found_last_seen = False
    for p in posts:
        if p["pick_id"] == last_seen_mid:
            found_last_seen = True
            break
        new_posts.append(p)

    if not found_last_seen and last_notified_at:
        # If last_seen_mid wasn't in the top 10, check by timestamp (last 15 minutes)
        try:
            cutoff = dt.datetime.fromisoformat(last_notified_at)
            new_posts = []
            for p in posts:
                if p.get("iso_time"):
                    p_time = dt.datetime.fromisoformat(p["iso_time"])
                    if p_time > cutoff:
                        new_posts.append(p)
        except Exception:
            pass

    # If multiple messages missed within last 15 min, return them in chronological order (oldest to newest)
    return list(reversed(new_posts))


def format_slack_message(post: dict) -> str:
    """Formats a SICScore post for posting to Slack."""
    sport = post.get("sport", "SIC Picks")
    sport_emoji = "🏀" if sport in ("NBA", "CBB", "NCAAB", "WNBA", "WCBB") else "🏈"
    title = post.get("title", "")
    time_str = post.get("time_str", "")
    body_lines = post.get("body_lines", [])

    body_text = "\n".join(body_lines)
    msg = f"{sport_emoji} *[SIC Picks - {sport}]* *{title}*\n📅 _{time_str}_\n\n{body_text}"
    return msg


def post_post_to_slack(post: dict, channel: str = os.environ.get("GOATS_SLACK_CHANNEL", "goats"), dry_run: bool = False) -> bool:
    """Posts a formatted SICScore post to Slack via post_slack.py."""
    message = format_slack_message(post)
    print(f"\n[sicscore] Posting to Slack #{channel} (dry_run={dry_run}):")
    print("--------------------------------------------------")
    print(message[:250] + ("..." if len(message) > 250 else ""))
    print("--------------------------------------------------")

    if dry_run:
        print("[sicscore] Dry-run: skipped actual Slack transmission.")
        return True

    post_slack_script = REPO_DIR / "post_slack.py"
    cmd = [sys.executable, str(post_slack_script), message, channel]
    try:
        res = subprocess.run(cmd, cwd=str(REPO_DIR), capture_output=True, text=True, check=False)
        if res.returncode == 0:
            print(f"✅ Successfully posted to #{channel}.")
            m_ts = re.search(r"at ts (\d+\.\d+)", res.stdout or "")
            if not m_ts:
                ts_file = REPO_DIR / f"slack-msg-ts-{channel}.txt"
                if ts_file.is_file():
                    m_ts = re.search(r":(\d+\.\d+)", ts_file.read_text(encoding="utf-8", errors="replace"))
            if m_ts:
                try:
                    post["slack_ts"] = float(m_ts.group(1))
                except ValueError:
                    pass
            return True
        else:
            print(f"⚠️ post_slack.py returned exit code {res.returncode}:\n{res.stderr or res.stdout}")
            return False
    except Exception as exc:
        print(f"❌ Error invoking post_slack.py: {exc}")
        return False


def extract_picks_fallback(post: dict) -> list[dict]:
    """
    Deterministic regex fallback parser for SICScore pick lines containing '1 Star', '2 Star', or '3 Star'.
    Used if AGY CLI times out or is unavailable.
    """
    sport = post.get("sport", "CFB").upper()
    body_lines = post.get("body_lines") or post.get("body_text", "").splitlines()
    picks = []
    in_props_section = False

    prop_keywords = re.compile(
        r"\b(Points|Rebounds|Assists|PRA|PR|PA|RA|3PT|Threes|Blocks|Steals|"
        r"Rushing|Receiving|Passing|Yards|TD|Touchdown|Receptions|Completions|Attempts|Rush\+Rec)\b",
        re.IGNORECASE,
    )

    for raw_line in body_lines:
        line = raw_line.strip()
        if not line:
            continue
        lower_hdr = line.lower().rstrip(":")
        if lower_hdr in ("props", "player props", "prop"):
            in_props_section = True
            continue
        if lower_hdr in ("sides/ml", "sides/totals", "sides", "totals", "moneyline", "friday", "saturday", "sunday", "monday", "thursday"):
            in_props_section = False
            continue

        m_star = re.search(r"\b([123])\s*Stars?\b", line, re.IGNORECASE)
        if not m_star:
            continue

        stars = int(m_star.group(1))
        # Clean leading bullet/dash and rotation numbers (e.g. "-Atlanta Hawks" or "308901 North Carolina Central")
        cleaned = re.sub(r"^[-•*]+\s*", "", line)
        cleaned = re.sub(r"^\d{3,6}\s+", "", cleaned)
        # Normalize two-team hyphen formatting like "Charlotte Hornets -Los Angeles Lakers"
        cleaned = re.sub(r"([A-Za-z])\s+-\s*([A-Za-z])", r"\1 - \2", cleaned)
        # Strip trailing ✅, LIVE, and Star text
        cleaned = re.sub(r"\s*✅.*$", "", cleaned)
        cleaned = re.sub(r"\s*-\s*LIVE\s*$", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*\b[123]\s*Stars?\b.*$", "", cleaned, flags=re.IGNORECASE).strip()
        # Strip trailing bookmaker names after odds (e.g. "-145 MGM", "-118 DK and MGM", "-102 2H FD")
        cleaned = re.sub(
            r"([+-]\d{3}(?:\s+[12]H)?)\s+(?:DK|FD|MGM|CZR|BET365|ESP|FAN|CAESARS|DRAFTKINGS|FANDUEL|BETMGM)(?:\s+(?:and|&|/|,)\s+(?:DK|FD|MGM|CZR|BET365|ESP|FAN|CAESARS|DRAFTKINGS|FANDUEL|BETMGM))*\s*$",
            r"\1",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()

        star_label = f"[{stars} Star{'s' if stars > 1 else ''}]"
        pick_text = f"{cleaned} {star_label}"
        is_prop = bool(in_props_section or prop_keywords.search(cleaned) or "(" in cleaned)

        picks.append({
            "pick_text": pick_text,
            "stars": stars,
            "sport": sport,
            "prop": is_prop,
        })

    if picks:
        print(f"[sicscore] Extracted {len(picks)} individual pick(s) via deterministic fallback.")
    return picks


def extract_picks_with_agy(post: dict) -> list[dict]:
    """
    Uses low-effort AGY LLM CLI to extract individual betting picks with star ratings (1, 2, or 3).
    Falls back to deterministic regex extraction if AGY times out or fails.
    """
    sport = post.get("sport", "CFB")
    title = post.get("title", "")
    time_str = post.get("time_str", "")
    body_text = post.get("body_text", "")

    prompt = (
        f"Extract all betting picks from this Sports Injury Central ({sport}) post into a JSON array.\n"
        f"Post Title: {title}\n"
        f"Post Date: {time_str}\n"
        f"Post Content:\n{body_text}\n\n"
        f"Requirements:\n"
        f"1. For each official pick, extract 'pick_text' containing the team/prop (including parenthesized team name for player props if present), line, odds, and number of stars.\n"
        f"   Example: 'Florida International -6.5 -115 [1 Star]' or 'Washington ML -165 [2 Stars]' or 'Giannis Antetokounmpo (Miami Heat) O28.5 Points -125 [1 Star]'.\n"
        f"2. 'stars': integer 1, 2, or 3.\n"
        f"3. 'sport': string ('{sport}').\n"
        f"4. 'prop': boolean (true if player prop or team total prop, false if full-game spread, total, or moneyline).\n"
        f"Return ONLY valid JSON array with keys: 'pick_text', 'stars', 'sport', 'prop'."
    )

    agy_path = shutil.which("agy") or "/usr/local/bin/agy"
    if not os.path.exists(agy_path):
        print(f"[sicscore] Warning: agy CLI not found at {agy_path}. Using deterministic fallback.")
        return extract_picks_fallback(post)

    for model_args, label in (
        (["--model", "gemini-4-hydrogen-low"], "hydrogen low"),
        (["--model", "gemini-4-carbon-high"], "carbon-4-high backup"),
    ):
        try:
            res = subprocess.run(
                [agy_path, "--print", prompt, *model_args, "--dangerously-skip-permissions"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                raw_out = res.stdout.strip()
                # Strip markdown code blocks if present
                if "```" in raw_out:
                    m = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", raw_out, re.DOTALL)
                    if m:
                        raw_out = m.group(1)
                picks = json.loads(raw_out)
                if isinstance(picks, list) and picks:
                    print(f"[sicscore] Extracted {len(picks)} individual pick(s) via AGY ({label}).")
                    return picks
        except Exception as exc:
            print(f"[sicscore] AGY extraction exception ({label}): {exc}")

    return extract_picks_fallback(post)


def resolve_game_link(
    cur,
    sport: str,
    pick_text: str,
    post_title: str = "",
    post_body: str = "",
    target_date: str | None = None,
) -> int | None:
    """
    Attempts to link a DrChao pick to a sports.data game row.
    Returns:
      -1 for season futures / win totals / award props (not single games)
      int game_id for matched games
      None if unmatched
    """
    combined = f"{post_title} {pick_text}".upper()
    futures_keywords = [
        "FUTURES", "WIN TOTAL", "WINS TOTAL", "MAKE PLAYOFFS", "MISS PLAYOFFS",
        "SUPER BOWL", "CHAMPION", "CONFERENCE WINNER", "DIVISION WINNER",
        "ROOKIE OF THE YEAR", "MVP", "HEISMAN"
    ]
    if any(kw in combined for kw in futures_keywords):
        return -1

    now_est = dt.datetime.now(ZoneInfo("America/New_York"))
    ref_date_str = None
    m_title_date = re.search(r"\b(\d{1,2})/(\d{1,2})\b", post_title or "")
    if m_title_date:
        try:
            ref_date_str = dt.date(
                now_est.year, int(m_title_date.group(1)), int(m_title_date.group(2))
            ).isoformat()
        except ValueError:
            pass
    if not ref_date_str and target_date:
        ref_date_str = str(target_date)[:10]
    if not ref_date_str:
        ref_date_str = now_est.date().isoformat()

    sport = {"NCAAB": "CBB", "NCAAF": "CFB", "NCAAW": "WCBB"}.get((sport or "").upper(), (sport or "").upper())

    def clean_team_name(t: str, strip_state: bool = True) -> str:
        t = re.sub(r"^[-•*]+\s*", "", t)
        t = re.sub(r"^\d{3,6}\s+", "", t)
        if strip_state:
            t = re.sub(r"\bState\b", "", t, flags=re.IGNORECASE)
        t = re.sub(r"\bInternational\b", "Intl", t, flags=re.IGNORECASE)
        t = re.sub(r"[^A-Za-z0-9\s-]", " ", t)
        return " ".join(t.split())

    def has_state_word(raw_t: str) -> bool:
        return bool(re.search(r"\b(?:State|St\.?)\b", raw_t or "", re.IGNORECASE))

    NFL_CODE_TO_NAMES = {
        'ARI': ['Cardinals', 'Arizona'],
        'ARZ': ['Cardinals', 'Arizona'],
        'ATL': ['Falcons', 'Atlanta'],
        'BAL': ['Ravens', 'Baltimore'],
        'BUF': ['Bills', 'Buffalo'],
        'CAR': ['Panthers', 'Carolina'],
        'CHI': ['Bears', 'Chicago'],
        'CIN': ['Bengals', 'Cincinnati'],
        'CLE': ['Browns', 'Cleveland'],
        'DAL': ['Cowboys', 'Dallas'],
        'DEN': ['Broncos', 'Denver'],
        'DET': ['Lions', 'Detroit'],
        'GB':  ['Packers', 'Green Bay'],
        'HOU': ['Texans', 'Houston'],
        'IND': ['Colts', 'Indianapolis'],
        'JAX': ['Jaguars', 'Jacksonville'],
        'JAC': ['Jaguars', 'Jacksonville'],
        'KC':  ['Chiefs', 'Kansas City'],
        'LAC': ['Chargers', 'LA Chargers'],
        'LAR': ['Rams', 'LA Rams'],
        'LV':  ['Raiders', 'Las Vegas'],
        'MIA': ['Dolphins', 'Miami'],
        'MIN': ['Vikings', 'Minnesota'],
        'NE':  ['Patriots', 'New England'],
        'NO':  ['Saints', 'New Orleans'],
        'NYG': ['Giants', 'NY Giants'],
        'NYJ': ['Jets', 'NY Jets'],
        'PHI': ['Eagles', 'Philadelphia'],
        'PIT': ['Steelers', 'Pittsburgh'],
        'SEA': ['Seahawks', 'Seattle'],
        'SF':  ['49ers', 'San Francisco'],
        'TB':  ['Buccaneers', 'Tampa Bay', 'Bucs'],
        'TEN': ['Titans', 'Tennessee'],
        'WAS': ['Commanders', 'Washington'],
        'WSH': ['Commanders', 'Washington'],
    }

    NBA_ALIASES_TO_NICKNAMES = {
        'ATL': ['Hawks'], 'ATLANTA HAWKS': ['Hawks'], 'HAWKS': ['Hawks'],
        'BOS': ['Celtics'], 'BOSTON CELTICS': ['Celtics'], 'CELTICS': ['Celtics'],
        'BKN': ['Nets'], 'BROOKLYN NETS': ['Nets'], 'NETS': ['Nets'],
        'CHA': ['Hornets'], 'CHARLOTTE HORNETS': ['Hornets'], 'HORNETS': ['Hornets'],
        'CHI': ['Bulls'], 'CHICAGO BULLS': ['Bulls'], 'BULLS': ['Bulls'],
        'CLE': ['Cavaliers'], 'CLEVELAND CAVALIERS': ['Cavaliers'], 'CAVALIERS': ['Cavaliers'], 'CAVS': ['Cavaliers'],
        'DAL': ['Mavericks'], 'DALLAS MAVERICKS': ['Mavericks'], 'MAVERICKS': ['Mavericks'], 'MAVS': ['Mavericks'],
        'DEN': ['Nuggets'], 'DENVER NUGGETS': ['Nuggets'], 'NUGGETS': ['Nuggets'],
        'DET': ['Pistons'], 'DETROIT PISTONS': ['Pistons'], 'PISTONS': ['Pistons'],
        'GSW': ['Warriors'], 'GOLDEN STATE WARRIORS': ['Warriors'], 'GOLDEN WARRIORS': ['Warriors'], 'WARRIORS': ['Warriors'],
        'HOU': ['Rockets'], 'HOUSTON ROCKETS': ['Rockets'], 'ROCKETS': ['Rockets'],
        'IND': ['Pacers'], 'INDIANA PACERS': ['Pacers'], 'PACERS': ['Pacers'],
        'LAC': ['Clippers'], 'LOS ANGELES CLIPPERS': ['Clippers'], 'LA CLIPPERS': ['Clippers'], 'CLIPPERS': ['Clippers'],
        'LAL': ['Lakers'], 'LOS ANGELES LAKERS': ['Lakers'], 'LOS ANGLES LAKERS': ['Lakers'], 'LA LAKERS': ['Lakers'], 'LAKERS': ['Lakers'],
        'MEM': ['Grizzlies'], 'MEMPHIS GRIZZLIES': ['Grizzlies'], 'GRIZZLIES': ['Grizzlies'],
        'MIA': ['Heat'], 'MIAMI HEAT': ['Heat'], 'HEAT': ['Heat'],
        'MIL': ['Bucks'], 'MILWAUKEE BUCKS': ['Bucks'], 'BUCKS': ['Bucks'],
        'MIN': ['Timberwolves'], 'MINNESOTA TIMBERWOLVES': ['Timberwolves'], 'TIMBERWOLVES': ['Timberwolves'], 'WOLVES': ['Timberwolves'],
        'NOP': ['Pelicans'], 'NO': ['Pelicans'], 'NEW ORLEANS PELICANS': ['Pelicans'], 'PELICANS': ['Pelicans'],
        'NYK': ['Knicks'], 'NEW YORK KNICKS': ['Knicks'], 'KNICKS': ['Knicks'],
        'OKC': ['Thunder'], 'OKLAHOMA CITY THUNDER': ['Thunder'], 'THUNDER': ['Thunder'],
        'ORL': ['Magic'], 'ORLANDO MAGIC': ['Magic'], 'MAGIC': ['Magic'],
        'PHI': ['76ers'], 'PHILADELPHIA 76ERS': ['76ers'], '76ERS': ['76ers'], 'SIXERS': ['76ers'],
        'PHX': ['Suns'], 'PHOENIX SUNS': ['Suns'], 'SUNS': ['Suns'],
        'POR': ['Trailblazers', 'Trail Blazers'], 'PORTLAND TRAILBLAZERS': ['Trailblazers', 'Trail Blazers'], 'PORTLAND TRAIL BLAZERS': ['Trailblazers', 'Trail Blazers'], 'TRAILBLAZERS': ['Trailblazers', 'Trail Blazers'], 'BLAZERS': ['Trailblazers', 'Trail Blazers'],
        'SAC': ['Kings'], 'SACRAMENTO KINGS': ['Kings'], 'KINGS': ['Kings'],
        'SAS': ['Spurs'], 'SAN ANTONIO SPURS': ['Spurs'], 'SPURS': ['Spurs'],
        'TOR': ['Raptors'], 'TORONTO RAPTORS': ['Raptors'], 'RAPTORS': ['Raptors'],
        'UTA': ['Jazz'], 'UTAH JAZZ': ['Jazz'], 'JAZZ': ['Jazz'],
        'WAS': ['Wizards'], 'WASHINGTON WIZARDS': ['Wizards'], 'WIZARDS': ['Wizards'],
    }

    COLLEGE_SPECIAL_ALIASES = {
        "UT ARLINGTON": ["Texas-Arlington", "UT-Arlington", "UT Arlington", "Arlington"],
        "UNC ASHEVILLE": ["UNC-Asheville", "UNC Asheville"],
        "SIU EDWARDSVILLE": ["SIU-Edwardsville", "SIU Edwardsville"],
        "FIU": ["Florida Intl", "FIU"],
        "FLORIDA INTERNATIONAL": ["Florida Intl", "FIU"],
        "FAU": ["Florida Atlantic", "FAU"],
        "UAB": ["UAB", "Alabama-Birmingham"],
        "UCONN": ["Connecticut", "UConn"],
        "UMASS": ["Massachusetts", "UMass"],
        "OLE MISS": ["Mississippi", "Ole Miss"],
        "SOUTHERN MISS": ["Southern Mississippi", "S Mississippi", "Southern Miss"],
        "UL MONROE": ["UL-Monroe", "Louisiana-Monroe"],
        "LA LAFAYETTE": ["Louisiana-Lafayette", "Louisiana"],
    }

    def expand_candidates(team_str: str, raw_unstripped: str = "") -> list[str]:
        up = team_str.upper().strip()
        raw_up = (raw_unstripped or team_str).upper().strip()
        if sport == "NFL":
            if up in NFL_CODE_TO_NAMES:
                return NFL_CODE_TO_NAMES[up]
            last_word = up.split()[-1] if up.split() else up
            for names in NFL_CODE_TO_NAMES.values():
                if any(up == n.upper() or last_word == n.upper() for n in names):
                    return names
            return [team_str, team_str.split()[-1]] if " " in team_str else [team_str]
        if sport == "NBA":
            if up in NBA_ALIASES_TO_NICKNAMES:
                return NBA_ALIASES_TO_NICKNAMES[up]
            last_word = up.split()[-1] if up.split() else up
            if last_word in NBA_ALIASES_TO_NICKNAMES:
                return NBA_ALIASES_TO_NICKNAMES[last_word]

        cands = []
        for alias_key, alias_vals in COLLEGE_SPECIAL_ALIASES.items():
            if up == alias_key or raw_up == alias_key:
                for v in alias_vals:
                    if v not in cands:
                        cands.append(v)

        if has_state_word(raw_unstripped):
            st_form = re.sub(r"\bState\b", "ST", clean_team_name(raw_unstripped, strip_state=False), flags=re.IGNORECASE)
            full_state_form = clean_team_name(raw_unstripped, strip_state=False)
            for v in (st_form, full_state_form):
                if v and v not in cands:
                    cands.append(v)

        if team_str and team_str not in cands:
            cands.append(team_str)
        if " " in team_str:
            hyphenated = team_str.replace(" ", "-")
            if hyphenated not in cands:
                cands.append(hyphenated)

        # Check sports.team_translations if available
        try:
            for lookup_str in (raw_unstripped.strip(), team_str.strip()):
                if not lookup_str:
                    continue
                cur.execute(
                    "SELECT translated_name FROM sports.team_translations WHERE sport = %s AND LOWER(raw_name) = LOWER(%s) LIMIT 1",
                    (sport, lookup_str),
                )
                tr = cur.fetchone()
                if tr and tr[0] and tr[0] not in cands:
                    cands.append(tr[0])
        except Exception:
            pass

        # Expand directional prefixes (Northern -> N, Southern -> S, Eastern -> E, Western -> W, Central -> C)
        dir_map = [
            (r"^Northern\s+", "N "),
            (r"^North\s+", "N "),
            (r"^Southern\s+", "S "),
            (r"^South\s+", "S "),
            (r"^Eastern\s+", "E "),
            (r"^East\s+", "E "),
            (r"^Western\s+", "W "),
            (r"^West\s+", "W "),
            (r"^Central\s+", "C "),
        ]
        for pat, repl in dir_map:
            if re.search(pat, team_str, flags=re.IGNORECASE):
                short_dir = re.sub(pat, repl, team_str, flags=re.IGNORECASE).strip()
                if short_dir not in cands:
                    cands.append(short_dir)

        return cands

    def query_single_team_match(cand: str, want_state: bool) -> int | None:
        cur.execute("""
            SELECT id, home_team, away_team
            FROM sports.data
            WHERE sport = %s
              AND (date BETWEEN %s::date - INTERVAL '1 days' AND %s::date + INTERVAL '7 days')
              AND (home_team ILIKE %s OR away_team ILIKE %s)
            ORDER BY
              (date::date = %s::date) DESC,
              (tickets_dk IS NOT NULL OR tickets_circa IS NOT NULL OR tickets_pk IS NOT NULL) DESC,
              (dk_id IS NOT NULL) DESC,
              (date::date >= %s::date) DESC,
              date ASC
            LIMIT 10;
        """, (sport, ref_date_str, ref_date_str, f"%{cand}%", f"%{cand}%", ref_date_str, ref_date_str))
        rows = cur.fetchall()
        for r_id, hm, aw in rows:
            matched_sides = []
            if cand.lower() in (hm or "").lower():
                matched_sides.append(hm or "")
            if cand.lower() in (aw or "").lower():
                matched_sides.append(aw or "")
            if sport in ("CFB", "CBB"):
                valid_side = False
                cand_low = cand.lower()
                extra_quals = ("southern", "northern", "eastern", "western", "central", "tech", "christian", "a&m", "intl", "international")
                for side_name in matched_sides:
                    s_low = side_name.lower()
                    if not want_state and re.search(r"\b(?:ST|State)\b", side_name, re.IGNORECASE):
                        continue
                    if any(re.search(rf"\b{re.escape(q)}\b", s_low) and q not in cand_low for q in extra_quals):
                        continue
                    valid_side = True
                    break
                if not valid_side:
                    continue
            return r_id
        return None

    # 0. Check for parenthesized team name in player prop picks, e.g. "Giannis Antetokounmpo (Miami Heat) O28.5 Points"
    m_paren = re.search(r"\(([A-Za-z0-9\s.]+)\)", pick_text)
    if not m_paren and post_body:
        # If LLM stripped "(Team Name)" from pick_text, look up player prefix in post_body
        m_player = re.match(r"^([A-Za-z.\s'-]+?)\s+(?:[OU]\d|Over|Under)", pick_text, re.IGNORECASE)
        if m_player:
            player_name = m_player.group(1).strip()
            if player_name:
                m_paren = re.search(re.escape(player_name) + r"\s*\(([A-Za-z0-9\s.]+)\)", post_body, re.IGNORECASE)
    if m_paren:
        raw_p = m_paren.group(1)
        t_paren = clean_team_name(raw_p)
        if t_paren:
            for c in expand_candidates(t_paren, raw_p):
                matched_id = query_single_team_match(c, want_state=has_state_word(raw_p))
                if matched_id:
                    return matched_id

    # 1. Check for two teams separated by - , / , vs, @, at
    m2 = re.search(r"([A-Za-z0-9\s.]+?)\s*(?:-|/|vs\.?|@|at)\s*([A-Za-z0-9\s.]+?)\s*(?:[OU]\d|ML|[+-]\d|\[|$)", pick_text, re.IGNORECASE)
    if m2:
        raw_t1, raw_t2 = m2.group(1), m2.group(2)
        t1 = clean_team_name(raw_t1)
        t2 = clean_team_name(raw_t2)
        if t1 and t2:
            c1_list = expand_candidates(t1, raw_t1)
            c2_list = expand_candidates(t2, raw_t2)
            for c1 in c1_list:
                for c2 in c2_list:
                    cur.execute("""
                        SELECT id FROM sports.data
                        WHERE sport = %s
                          AND (date BETWEEN %s::date - INTERVAL '2 days' AND %s::date + INTERVAL '7 days')
                          AND (
                            (home_team ILIKE %s AND away_team ILIKE %s) OR
                            (home_team ILIKE %s AND away_team ILIKE %s)
                          )
                        ORDER BY
                          (date::date = %s::date) DESC,
                          (tickets_dk IS NOT NULL OR tickets_circa IS NOT NULL OR tickets_pk IS NOT NULL) DESC,
                          (date::date >= %s::date) DESC,
                          date ASC
                        LIMIT 1;
                    """, (sport, ref_date_str, ref_date_str, f"%{c1}%", f"%{c2}%", f"%{c2}%", f"%{c1}%", ref_date_str, ref_date_str))
                    row = cur.fetchone()
                    if row:
                        return row[0]

    # 2. Check for single team with spread/ML/Total
    m1 = re.search(r"^([A-Za-z0-9\s.-]+?)\s*(?:ML|[+-]\d|[OU]\d)", pick_text, re.IGNORECASE)
    if m1:
        raw_t = m1.group(1)
        t = clean_team_name(raw_t)
        if t:
            for c in expand_candidates(t, raw_t):
                matched_id = query_single_team_match(c, want_state=has_state_word(raw_t))
                if matched_id:
                    return matched_id

    return None


def record_picks_in_db(picks: list[dict], post: dict, dry_run: bool = False) -> int:
    """
    Records extracted picks in temp.picks table with expert_name='DrChao'
    and triggers backfill_vsin_game_links.match_picks to link to sports.data.
    """
    if not picks:
        return 0

    if dry_run:
        print(f"[sicscore] Dry-run: Would record {len(picks)} pick(s) in temp.picks with expert_name='DrChao':")
        for p in picks:
            print(f"  - {p.get('pick_text')} ({p.get('sport')}, stars: {p.get('stars')}, prop: {p.get('prop')})")
        return len(picks)

    try:
        conn = psycopg2.connect(DB_DSN)
        conn.autocommit = True
        cur = conn.cursor()

        # Ensure temp.picks schema columns exist
        cur.execute("""
            ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS vsingameid text;
            ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS expert_name text;
            ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pick_text text;
            ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS sport text;
            ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prop boolean;
            ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS sports_data_id integer;
            ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS created_at timestamptz DEFAULT CURRENT_TIMESTAMP;
        """)

        post_pid = post.get("pick_id", "")
        post_title = post.get("title", "")
        post_body = post.get("body_text", "")
        post_time_iso = post.get("iso_time") or dt.datetime.now(ZoneInfo("America/New_York")).isoformat()
        slack_ts = post.get("slack_ts")

        inserted_count = 0
        unlinked_count = 0
        linked_sd_ids = set()
        for p in picks:
            pick_text = p.get("pick_text", "").strip()
            if not pick_text:
                continue
            sport = {"NCAAB": "CBB", "NCAAF": "CFB", "NCAAW": "WCBB"}.get(
                p.get("sport", post.get("sport", "CFB")).upper(),
                p.get("sport", post.get("sport", "CFB")).upper(),
            )
            is_prop = bool(p.get("prop", False))
            vs_game_id = f"{sport}_{post_pid}"

            # Reuse existing mid if this (vsingameid, pick_text) was already recorded under a different seed
            cur.execute(
                """
                SELECT mid FROM temp.picks
                WHERE expert_name = 'DrChao'
                  AND vsingameid = %s
                  AND LOWER(TRIM(pick_text)) = LOWER(TRIM(%s))
                ORDER BY (slack_message_id IS NOT NULL) DESC, created_at ASC
                LIMIT 1
                """,
                (vs_game_id, pick_text),
            )
            existing_mid_row = cur.fetchone()
            mid = existing_mid_row[0] if existing_mid_row else pick_mid(f"drchao_{post_pid}", "DrChao", pick_text)

            sports_data_id = resolve_game_link(
                cur, sport, pick_text, post_title, post_body, target_date=str(post_time_iso)[:10]
            )

            cur.execute("""
                INSERT INTO temp.picks (mid, vsingameid, expert_name, pick_text, sport, prop, sports_data_id, slack_message_id, created_at)
                VALUES (%s, %s, 'DrChao', %s, %s, %s, %s, %s, %s)
                ON CONFLICT (mid) DO UPDATE SET
                    pick_text = EXCLUDED.pick_text,
                    sport = EXCLUDED.sport,
                    prop = EXCLUDED.prop,
                    sports_data_id = CASE
                        WHEN EXCLUDED.sports_data_id IS NOT NULL AND EXCLUDED.sports_data_id > 0 THEN EXCLUDED.sports_data_id
                        ELSE COALESCE(temp.picks.sports_data_id, EXCLUDED.sports_data_id)
                    END,
                    slack_message_id = COALESCE(EXCLUDED.slack_message_id, temp.picks.slack_message_id)
            """, (mid, vs_game_id, pick_text, sport, is_prop, sports_data_id, slack_ts, post_time_iso))
            inserted_count += 1
            if sports_data_id is None or sports_data_id == 0:
                unlinked_count += 1
            else:
                linked_sd_ids.add(int(sports_data_id))
            print(f"  Recorded pick in temp.picks [mid={mid}, sports_data_id={sports_data_id}, slack_ts={slack_ts}]: {pick_text}")

        # Immediately refresh Pikkit prop markets for all linked games so AI models have fresh prop data
        if linked_sd_ids:
            try:
                from pikkit_props_store import refresh_pikkit_props_for_games
                pk_res = refresh_pikkit_props_for_games(conn, sorted(linked_sd_ids))
                print(f"[sicscore] Immediately refreshed Pikkit prop data for linked games: {pk_res}")
            except Exception as pk_exc:
                print(f"[sicscore] Warning refreshing Pikkit props for linked games: {pk_exc}")

        cur.close()
        conn.close()

        # Automatically link any unlinked DrChao picks if not resolved above
        if unlinked_count > 0:
            try:
                from backfill_vsin_game_links import match_picks
                print(f"[sicscore] Linking {unlinked_count} unlinked DrChao pick(s) to sports.data...")
                match_picks(use_llm=True, days=2)
            except Exception as link_exc:
                print(f"[sicscore] Warning during game link match: {link_exc}")

        return inserted_count
    except Exception as db_exc:
        print(f"[sicscore] Database error recording picks: {db_exc}")
        return 0


def discover_already_posted_sic_posts(posts: list[dict], channel: str = "sicsports") -> dict[str, float]:
    """
    Discovers which SICScore posts on the page have ALREADY been posted to Slack #sicsports
    by checking both `temp.picks` (vsingameid -> slack_message_id) and `#sicsports` Slack history.
    Returns `{pick_id: slack_ts_float}`.
    """
    posted: dict[str, float] = {}
    try:
        conn = psycopg2.connect(DB_DSN)
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT vsingameid, MAX(slack_message_id)
                FROM temp.picks
                WHERE expert_name = 'DrChao'
                  AND vsingameid IS NOT NULL
                  AND slack_message_id IS NOT NULL
                GROUP BY vsingameid
                """
            )
            for vs_gid, s_ts in cur.fetchall():
                if vs_gid and s_ts:
                    pid_part = str(vs_gid).split("_", 1)[-1]
                    posted[pid_part] = float(s_ts)
        conn.close()
    except Exception as exc:
        print(f"[sicscore] Warning checking temp.picks for already-posted posts: {exc}")

    try:
        from backfill_slack_claude_scores import get_slack_client
        from post_slack import CHANNEL_ID_MAP
        chan_id = CHANNEL_ID_MAP.get(channel.lstrip("#"), "C0BTU54LMME")
        client = get_slack_client(chan_id)
        if client:
            resp = client.conversations_history(channel=chan_id, limit=50)
            messages = resp.get("messages", [])
            for p in posts:
                pid = p.get("pick_id")
                if not pid or pid in posted:
                    continue
                title = (p.get("title") or "").strip()
                time_str = (p.get("time_str") or "").strip()
                for m in messages:
                    txt = m.get("text") or ""
                    if "[SIC Picks -" not in txt:
                        continue
                    if (title and f"*{title}*" in txt) or (time_str and f"_{time_str}_" in txt):
                        posted[pid] = float(m["ts"])
                        break
    except Exception as exc:
        print(f"[sicscore] Warning checking Slack history for already-posted posts: {exc}")

    return posted


def run_sicscore_picks_monitor(channel: str = os.environ.get("GOATS_SLACK_CHANNEL", "goats"), dry_run: bool = False, force: bool = False) -> dict:
    """
    Main orchestrator for SICScore picks monitoring.
    """
    print(f"\n🏈 [sicscore] Starting SICScore picks monitor (target Slack channel: #{channel}, dry_run={dry_run})...")

    # 1. Fetch page HTML in an isolated Chrome tab
    try:
        html, gz_path = fetch_sicscore_picks_html()
    except Exception as exc:
        print(f"[sicscore] Failed fetching page: {exc}")
        return {"status": "error", "error": str(exc)}

    # 2. Parse CFB, NFL, NBA, and CBB posts
    posts = parse_sicscore_posts(html)
    print(f"[sicscore] Parsed {len(posts)} CFB/NFL/NBA/CBB post(s) from page.")
    if not posts:
        print("[sicscore] No CFB/NFL/NBA/CBB posts found.")
        return {"status": "empty", "notified": 0, "extracted_picks": 0}

    # 3. Discover which posts on the page are already in Slack #sicsports / temp.picks
    state = load_last_seen_state()
    already_posted_map = discover_already_posted_sic_posts(posts, channel=channel)
    notified_mids = set(state.get("notified_mids") or []) | set(already_posted_map.keys())
    if notified_mids:
        state["notified_mids"] = sorted(notified_mids)

    # Also ensure already-posted posts on the current page have all their individual picks saved/linked in temp.picks
    total_picks_saved = 0
    for p in posts:
        pid = p.get("pick_id")
        if pid in already_posted_map and not force:
            p["slack_ts"] = already_posted_map[pid]
            picks = extract_picks_fallback(p) or extract_picks_with_agy(p)
            saved = record_picks_in_db(picks, p, dry_run=dry_run)
            total_picks_saved += saved

    posts_to_notify = filter_posts_to_notify(posts, state, force=force)
    print(f"[sicscore] {len(posts_to_notify)} post(s) selected for notification.")

    total_notified = 0

    for post in posts_to_notify:
        # Post to Slack
        success = post_post_to_slack(post, channel=channel, dry_run=dry_run)
        if success:
            total_notified += 1

        # Extract individual picks via low effort AGY (with deterministic fallback)
        print(f"[sicscore] Extracting individual picks via AGY for: {post['title']}...")
        picks = extract_picks_with_agy(post)

        # Record in temp.picks with expert_name='DrChao'
        saved = record_picks_in_db(picks, post, dry_run=dry_run)
        total_picks_saved += saved

        # Update state tracking with the latest messageID and notified_mids set
        if not dry_run and success:
            now_iso = dt.datetime.now(ZoneInfo("America/New_York")).isoformat()
            notified_mids.add(post["pick_id"])
            state["notified_mids"] = sorted(notified_mids)
            state["last_seen_mid"] = posts[0]["pick_id"]
            state["last_seen_title"] = posts[0]["title"]
            state["last_seen_sport"] = posts[0]["sport"]
            state["last_notified_at"] = now_iso
            save_last_seen_state(state)

    print(f"🏁 [sicscore] Completed: {total_notified} post(s) sent to #{channel}, {total_picks_saved} pick(s) saved to temp.picks.")

    if not dry_run:
        try:
            from monitor_chao import run_chao_monitor
            print("[sicscore] Triggering monitor_chao.py to analyze linked Dr. Chao picks and post thread alerts...")
            run_chao_monitor(channel=channel, dry_run=dry_run)
        except Exception as chao_exc:
            print(f"[sicscore] Warning running monitor_chao: {chao_exc}")

    return {
        "status": "success",
        "notified": total_notified,
        "extracted_picks": total_picks_saved,
        "latest_mid": posts[0]["pick_id"] if posts else None,
    }


def main():
    parser = argparse.ArgumentParser(description="Monitor SICScore CFB/NFL official plays and post to Slack.")
    parser.add_argument("--channel", type=str, default=os.environ.get("GOATS_SLACK_CHANNEL", "goats"), help="Slack channel (default: goats).")
    parser.add_argument("--dry-run", action="store_true", help="Parse without posting to Slack or updating DB.")
    parser.add_argument("--force", action="store_true", help="Force notification even if already seen.")
    parser.add_argument("--port", type=int, default=9222, help="Chrome debugger port (default: 9222).")
    args = parser.parse_args()

    res = run_sicscore_picks_monitor(channel=args.channel, dry_run=args.dry_run, force=args.force)
    sys.exit(0 if res.get("status") == "success" else 1)


if __name__ == "__main__":
    main()
