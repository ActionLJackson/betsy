#!/usr/bin/env python3
"""
get_rxforum.py

Scrapes daily service plays from TheRx forum (https://www.therx.com/forums/service-plays-forum.216/).
Attaches to an existing Chrome debugging session on port 9222, opens a dedicated new tab,
scrapes the service play thread messages for today, posts new picks to Slack (#ai-service-plays),
records the message IDs in temp.picks, and cleanly closes the tab upon completion so it does
not interfere with update_dk_circa_browser.py or any other active tabs.

Quiet Hours:
Respects 2:00 AM - 7:00 AM EST overnight quiet hours (skips execution unless --force is specified).
"""

import argparse
import datetime as dt
from datetime import timedelta
import json
import os
import re
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

import psycopg2
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
DB_DSN = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
STATE_FILE = os.path.join(REPO_DIR, "rxforum_state.json")

CAPPERS = [
    'VR', 'sports insights', 'nfac', 'bigbetTiger', 'Fezzik', 'Fezzic', 'Fezzick',
    'Jefferson sports', 'Phil Steele', 'IndianCowboy', 'Indian Cowboy',
    'Teddy Covers', 'Jeff Ma', 'Warren Sharp', 'Hitman', 'Bet QL', 'BetQL',
    'Goodfella', 'GIANNI THE GREEK'
]


def is_rxforum_active_hours(now_dt=None):
    """
    Returns True if within active hours for RX forum scraping: 7:00 AM to 2:00 AM Eastern.
    Returns False during quiet hours: 2:00 AM to 7:00 AM Eastern.
    """
    now_est = now_dt or dt.datetime.now(ZoneInfo("America/New_York"))
    if dt.time(2, 0) <= now_est.time() < dt.time(7, 0):
        return False
    return True


def get_operational_day(now_dt):
    """
    Returns the YYYY-MM-DD key for the active 7:00 AM - 2:00 AM EST betting day.
    Subtracting 7 hours keeps 12:00 AM - 2:00 AM EST attached to the same day's
    session (preventing midnight re-spam) and resets cleanly at 7:00 AM EST.
    """
    return (now_dt - timedelta(hours=7)).strftime("%Y-%m-%d")


def load_daily_state(day_key):
    default_state = {"day": day_key, "ignored_dates": []}
    if os.path.isfile(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("day") == day_key:
                ignored = data.get("ignored_dates", [])
                if isinstance(ignored, list):
                    return {"day": day_key, "ignored_dates": list(dict.fromkeys(ignored))}
        except Exception as exc:
            print(f"⚠️ [rxforum] Warning reading {STATE_FILE}: {exc}")
    return default_state


def save_daily_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, sort_keys=True)
    except Exception as exc:
        print(f"⚠️ [rxforum] Warning saving {STATE_FILE}: {exc}")


def parse_args():
    parser = argparse.ArgumentParser(description="Scrape TheRx service plays forum in an isolated Chrome tab.")
    parser.add_argument("--force", action="store_true", help="Force execution even during 2:00 AM - 7:00 AM EST quiet hours.")
    parser.add_argument("--reset-ignored", action="store_true", help="Clear today's ignored missing forum dates before running.")
    parser.add_argument("--dry-run", action="store_true", help="Parse forum without posting to Slack or updating temp.picks.")
    parser.add_argument("--port", type=int, default=9222, help="Chrome remote debugging port (default: 9222).")
    parser.add_argument("--wait", type=float, default=10.0, help="Initial sleep wait in seconds for page to load (default: 10.0).")
    return parser.parse_args()


def main():
    args = parse_args()
    now_est = dt.datetime.now(ZoneInfo("America/New_York"))

    # Quiet hours check (2:00 AM - 7:00 AM Eastern)
    if not args.force and not is_rxforum_active_hours(now_est):
        print(f"🌙 [rxforum] Quiet hours active (2:00 AM - 7:00 AM EST; current time: {now_est.strftime('%I:%M %p %Z')}). Skipping.")
        return 0

    day_key = get_operational_day(now_est)
    state = {"day": day_key, "ignored_dates": []} if args.reset_ignored else load_daily_state(day_key)
    if args.reset_ignored and not args.dry_run:
        save_daily_state(state)
    ignored_dates = set(state.get("ignored_dates", []))

    candidate_dates = [
        (i, now_est + timedelta(days=i), (now_est + timedelta(days=i)).strftime("%-m/%d/%Y"))
        for i in range(0, 6)
    ]
    if all(ds in ignored_dates for _, _, ds in candidate_dates):
        print(f"⏭️ [rxforum] All candidate forum dates ({', '.join(ds for _, _, ds in candidate_dates)}) are already ignored for {day_key}. Skipping.")
        return 0

    print(f"🚀 [rxforum] Starting TheRx forum scraper (Eastern time: {now_est.strftime('%Y-%m-%d %I:%M:%S %p %Z')}, day={day_key}, dry_run={args.dry_run})...")

    # Database connection
    conn = None
    c = None
    if not args.dry_run:
        try:
            conn = psycopg2.connect(DB_DSN)
            conn.autocommit = True
            c = conn.cursor()
        except Exception as e:
            print(f"⚠️ [rxforum] Unable to connect to database: {e}")
            return 1

    # Connect to existing Chrome debugger session on port 9222
    chrome_options = Options()
    chrome_options.add_experimental_option("debuggerAddress", f"127.0.0.1:{args.port}")

    driver = None
    try:
        driver = webdriver.Chrome(options=chrome_options)
    except Exception as e1:
        try:
            driver = webdriver.Chrome(service=ChromeService(ChromeDriverManager().install()), options=chrome_options)
        except Exception as e2:
            print(f"⚠️ [rxforum] Unable to attach to Chrome on port {args.port}: {e2}")
            if c:
                c.close()
            if conn:
                conn.close()
            return 0

    original_handle = None
    rx_tab = None

    try:
        try:
            original_handle = driver.current_window_handle
        except Exception:
            handles = driver.window_handles
            if handles:
                original_handle = handles[0]

        # Open a dedicated new tab so we don't disrupt update_dk_circa_browser.py or any other active tabs
        print("🌐 [rxforum] Opening dedicated new tab for RX forum scraping...")
        driver.switch_to.new_window('tab')
        rx_tab = driver.current_window_handle
        print(f"✅ [rxforum] Active in new tab {rx_tab} (original tab: {original_handle}).")

        url_to_open = "https://www.therx.com/forums/service-plays-forum.216/#close"
        print(f"Navigating to forum index: {url_to_open}...")
        driver.get(url_to_open)
        try:
            WebDriverWait(driver, max(args.wait, 20.0)).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, 'a[href*="/threads/"]'))
            )
            time.sleep(2.0)
        except Exception:
            time.sleep(args.wait)

        soup = BeautifulSoup(driver.page_source, "html.parser")
        links = soup.find_all('a', href=True)
        has_forum_threads = any("/threads/" in l.get("href", "") for l in links)

        if not has_forum_threads:
            print("⚠️ [rxforum] Forum index did not return any thread links (page timeout or challenge); skipping cycle without spamming Slack or blacklisting dates.")
        else:
            for i, target_date, datestring in candidate_dates:
                if datestring in ignored_dates:
                    print(f"\n⏭️ [rxforum] Skipping {datestring} (day offset +{i}; already ignored for {day_key}).")
                    continue

                print(f"\nChecking thread for date: {datestring} (day offset +{i})...")

                forum = ""
                link_text = ""

                # Match either 10/07/2026, 10/7/2026, 5/4/2026, 05/04/2026, or 2-digit year
                m = target_date.month
                d = target_date.day
                y = target_date.year
                date_re = re.compile(
                    rf"Service Plays? Thread\s+0?{m}/0?{d}/(?:{y}|{y % 100:02d})\b",
                    re.IGNORECASE,
                )

                for l in links:
                    txt = l.get_text(" ", strip=True)
                    if "discussion" in txt.lower():
                        continue
                    if date_re.search(txt):
                        forum = l['href'].strip()
                        link_text = txt
                        print(f"  Found thread: '{link_text}' -> {forum}")
                        break

                if not forum:
                    print(f"  Forum thread not found for {datestring} — ignoring {datestring} for the rest of {day_key}.")
                    ignored_dates.add(datestring)
                    state["ignored_dates"] = sorted(
                        ignored_dates,
                        key=lambda s: dt.datetime.strptime(s, "%m/%d/%Y"),
                    )
                    if not args.dry_run:
                        save_daily_state(state)
                    if i < 1:
                        message = f"forum not found for {datestring} — ignoring for the rest of today."
                        print(f"  Alerting Slack (once for {day_key}): {message}")
                        if not args.dry_run:
                            post_slack_path = os.path.join(REPO_DIR, "post_slack.py")
                            subprocess.call([sys.executable, post_slack_path, message, "ai-service-plays"])
                    continue

                clean_forum = forum
                if not clean_forum.startswith("/"):
                    clean_forum = "/" + clean_forum
                if not clean_forum.endswith("/"):
                    clean_forum = clean_forum + "/"

                website = f"https://www.therx.com{clean_forum}page-100"
                print(f"  Navigating to latest messages: {website}...")
                driver.get(website)
                time.sleep(5)

                soup_page = BeautifulSoup(driver.page_source, "html.parser")
                divs = soup_page.find_all('article', class_='message--post')
                print(f"  Found {len(divs)} post(s) on latest page.")
                query = "SELECT mid FROM temp.picks WHERE mid = %s"

                for div in divs:
                    post_id_attr = div.get('id')
                    if not post_id_attr:
                        continue
                    match = re.match(r'js-post-(.+)', post_id_attr)
                    if not match:
                        continue

                    mid_str = match.group(1)
                    try:
                        mid = int(mid_str)
                    except ValueError:
                        continue

                    if c:
                        c.execute(query, (mid,))
                        row = c.fetchone()
                        if row is None:
                            bb = div.find('div', class_='bbWrapper')
                            if not bb:
                                continue
                            message = bb.get_text(separator=" ").strip()
                            print(f"  [New Post #{mid}]: {message[:120]}...")

                            if re.findall(r"(?=(" + '|'.join(CAPPERS) + r"))", message, flags=re.IGNORECASE):
                                message = message + " <matched capper> "

                            if re.findall(r'Posting guidelines', message, flags=re.IGNORECASE):
                                print("    Posting guidelines, ignoring.")
                            else:
                                if not args.dry_run:
                                    post_slack_path = os.path.join(REPO_DIR, "post_slack.py")
                                    subprocess.call([sys.executable, post_slack_path, message, "ai-service-plays"])

                            if not args.dry_run:
                                c.execute("INSERT INTO temp.picks (mid) VALUES (%s) ON CONFLICT (mid) DO NOTHING", (mid,))
                        else:
                            # Already recorded
                            pass
                    else:
                        if args.dry_run:
                            bb = div.find('div', class_='bbWrapper')
                            if bb:
                                msg = bb.get_text(separator=" ").strip()
                                print(f"  [Dry-run Post #{mid}]: {msg[:100]}...")

    except Exception as exc:
        print(f"⚠️ [rxforum] Error during forum scraping: {exc}")
    finally:
        # ALWAYS cleanly close the dedicated new tab and restore the original tab
        if rx_tab is not None and driver is not None:
            try:
                if rx_tab in driver.window_handles:
                    print(f"🧹 [rxforum] Closing dedicated scraper tab {rx_tab}...")
                    driver.switch_to.window(rx_tab)
                    driver.close()
                    print("✅ [rxforum] Dedicated scraper tab closed.")
            except Exception as close_exc:
                print(f"⚠️ [rxforum] Error closing scraper tab: {close_exc}")

        if original_handle is not None and driver is not None:
            try:
                if original_handle in driver.window_handles:
                    driver.switch_to.window(original_handle)
            except Exception:
                pass

        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        print("✅ [rxforum] Disconnected from Chrome session cleanly.")

        if c:
            try:
                c.close()
            except Exception:
                pass
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
