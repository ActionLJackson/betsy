#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
monitor_dk_init_tennis.py

Discovers active tennis leagues from VSiN's league picker page and scrapes betting
splits for only those active leagues. Uses a paced queue with a 3-second delay
between requests to avoid overwhelming or triggering rate limits on VSiN.
"""

import argparse
import datetime as dt
import gzip
import os
import pickle
import random
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
import psycopg2
import requests

REPO_DIR = Path(__file__).resolve().parent

from dk_splits_db import ensure_dk_line_columns, parse_vsin_section_date, upsert_dk_game, extract_dk_home_lines

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

from vsin_captcha_guard import enforce_vsin_rate_limit

# Paced request queue configuration (random 10-12s pacing between requests)
_LAST_VSIN_REQUEST_TIME = 0.0
VSIN_MIN_DELAY = 10.0
VSIN_MAX_DELAY = 12.0


def pace_vsin_request(min_delay=VSIN_MIN_DELAY, max_delay=VSIN_MAX_DELAY):
    global _LAST_VSIN_REQUEST_TIME
    eff_min = max(10.0, float(min_delay or 10.0))
    eff_max = max(eff_min, float(max_delay or 12.0))
    sleep_dur = round(random.uniform(eff_min, eff_max), 2)
    enforce_vsin_rate_limit(min_interval=sleep_dur, caller="monitor_dk_init_tennis.py")
    _LAST_VSIN_REQUEST_TIME = time.time()


def is_vsin_paused():
    val = os.getenv("VSIN_PAUSED") or os.getenv("VSIN_SPLITS_PAUSED")
    if val in ("1", "true", "yes"):
        return True
    return False


def load_vsin_cookies(cookie_file="vsin_cookies.pkl"):
    cookie_path = REPO_DIR / cookie_file
    if not cookie_path.exists():
        return {}
    try:
        with open(cookie_path, "rb") as f:
            c_list = pickle.load(f)
            return {c["name"]: c["value"] for c in c_list if isinstance(c, dict) and "name" in c and "value" in c}
    except Exception as exc:
        print(f"Warning loading {cookie_file}: {exc}")
        return {}


def get_chrome_debugger_driver(port=None):
    if port is None:
        port = int(os.environ.get("CHROME_DEBUG_PORT", 9222))
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        chrome_options = Options()
        chrome_options.add_experimental_option("debuggerAddress", f"127.0.0.1:{port}")
        driver = webdriver.Chrome(options=chrome_options)
        return driver
    except Exception as exc:
        print(f"[vsin-tennis] Warning connecting to Chrome on port {port}: {exc}")
        return None


def fetch_vsin_page(url, output_base=None, timeout=15, driver=None):
    """
    Fetches a VSiN page via an isolated tab in the existing Chrome debugger session,
    saving HTML/gz and closing only that tab when finished.
    """
    pace_vsin_request()

    driver_managed = driver
    if driver_managed is None:
        driver_managed = get_chrome_debugger_driver()

    if driver_managed:
        original_window = driver_managed.current_window_handle
        try:
            from selenium.webdriver.support.ui import WebDriverWait
            from selenium.webdriver.support import expected_conditions as EC
            from selenium.webdriver.common.by import By

            print(f"[vsin-tennis] Opening isolated tab in Chrome for: {url}", flush=True)
            driver_managed.switch_to.new_window("tab")
            driver_managed.get(url)
            try:
                WebDriverWait(driver_managed, timeout).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, ".sp-league-picker, .sp-league-section-label, table, .sp-table, .sp-table-wrap"))
                )
            except Exception:
                time.sleep(2)

            page_src = driver_managed.page_source
            is_valid = page_src and ("sp-table-wrap" in page_src or "<table" in page_src.lower() or "sp-league-picker" in page_src)
            if is_valid:
                page_bytes = page_src.encode("utf-8")
                if output_base:
                    gz_path = output_base if output_base.endswith(".gz") else output_base + ".html.gz"
                    html_path = output_base if output_base.endswith(".html") else output_base + ".html"
                    os.makedirs(os.path.dirname(gz_path), exist_ok=True)
                    with gzip.open(gz_path, "wb") as f:
                        f.write(page_bytes)
                    if not output_base.endswith(".gz"):
                        with open(html_path, "wb") as f:
                            f.write(page_bytes)
                return page_bytes
            else:
                print(f"[vsin-tennis] Page missing required table/picker content for {url}", flush=True)
        except Exception as exc:
            print(f"[vsin-tennis] Chrome debugger tab fetch error for {url}: {exc}", flush=True)
        finally:
            try:
                driver_managed.close()
                if original_window in driver_managed.window_handles:
                    driver_managed.switch_to.window(original_window)
            except Exception as close_exc:
                print(f"[vsin-tennis] Warning closing isolation tab: {close_exc}", flush=True)

    # Fallback to test_dk_gz_cookie scraper if direct Chrome debugger tab failed
    if output_base:
        print(f"[vsin-tennis] Falling back to test_dk_gz_cookie scraper for {url}...", flush=True)
        try:
            import subprocess
            subprocess.run(
                [sys.executable, str(REPO_DIR / "test_dk_gz_cookie.py"), url, output_base],
                cwd=REPO_DIR,
                timeout=120,
                check=False
            )
            gz_path = output_base if output_base.endswith(".gz") else output_base + ".html.gz"
            if os.path.exists(gz_path):
                with gzip.open(gz_path, "rb") as fp:
                    return fp.read()
        except Exception as fb_exc:
            print(f"[vsin-tennis] Fallback scraper failed: {fb_exc}", flush=True)

    return None


def parse_perc(text):
    text = re.sub(r'[▲▼]', '', text or '').strip()
    match = re.search(r'(\d+)%', text)
    return int(match.group(1)) if match else 0


def parse_dkid(row):
    btn = row.find('button', class_='sp-act-history')
    if btn and btn.has_attr('data-gamecode'):
        return btn['data-gamecode']
    btn2 = row.find('button', class_='sp-act-count')
    if btn2 and btn2.has_attr('data-gamecode'):
        return btn2['data-gamecode']
    return "n/a"


def extract_active_tennis_leagues(soup):
    leagues_to_process = []
    labels = soup.find_all(class_='sp-league-section-label')
    for label_tag in labels:
        label_text = label_tag.get_text(strip=True)
        if label_text in ["Other Leagues", "Tennis"]:
            picker_div = label_tag.find_next_sibling(class_='sp-league-picker')
            if picker_div:
                for card in picker_div.find_all('a', class_='sp-league-card'):
                    href = card.get('href', '')
                    sport_match = re.search(r'sport=([^&]+)', href)
                    league_match = re.search(r'league=([^&]+)', href)
                    if sport_match and league_match:
                        count_div = card.find(class_='sp-league-count')
                        games = 0
                        if count_div:
                            try:
                                games = int(re.sub(r'[^\d+]', '', count_div.get_text(strip=True)))
                            except Exception:
                                pass

                        leagues_to_process.append({
                            'sport': sport_match.group(1),
                            'league': league_match.group(1),
                            'url': "https://data.vsin.com/betting-splits/" + href if not href.startswith("http") else href,
                            'games': games
                        })

    # Filter to only active tennis leagues with > 0 games
    return [l for l in leagues_to_process if "TEN" in l['sport'].upper() and l['games'] > 0]


def scrape_tennis_splits(cur, dry_run=False):
    if is_vsin_paused():
        print("⏸️ [VSiN Pause] Tennis splits scraping is PAUSED (VSIN_PAUSED=1). Skipping.")
        return 0

    driver = get_chrome_debugger_driver()
    if driver:
        print(f"🎾 [Tennis Splits] Attached to Chrome debugger session on port {os.environ.get('CHROME_DEBUG_PORT', 9222)}")

    today_str = dt.datetime.now().strftime("%Y-%m-%d")
    picker_filename = f"selenium/dk-{today_str}.other"
    picker_url = "https://data.vsin.com/betting-splits/?source=DK&view=all"

    print(f"🎾 [Tennis Splits] Fetching league picker page: {picker_url}")
    content = fetch_vsin_page(picker_url, picker_filename, driver=driver)
    if not content:
        print("[Tennis Splits] Failed to fetch league picker page. Exiting.")
        return 0

    soup = BeautifulSoup(content, "html.parser")
    tennis_leagues = extract_active_tennis_leagues(soup)
    print(f"🎾 [Tennis Splits] Found {len(tennis_leagues)} active tennis leagues with games today.")

    if not tennis_leagues:
        return 0

    total_upserted = 0
    for idx, league_info in enumerate(tennis_leagues, 1):
        sport_name = league_info['sport']
        league_id = league_info['league']
        target_url = league_info['url']
        games = league_info['games']

        print(f"\n[{idx}/{len(tennis_leagues)}] Processing Tennis League {league_id} ({games} games scheduled)...")
        filename = f"selenium/dk-{today_str}.{sport_name}.{league_id}"

        league_content = fetch_vsin_page(target_url, filename, driver=driver)
        if not league_content:
            print(f"  Warning: No content for {target_url}")
            continue

        # Copy HTML for inspection
        try:
            os.makedirs("todays_splits", exist_ok=True)
            if os.path.exists(filename + ".html"):
                import subprocess
                subprocess.call(["cp", filename + ".html", f"todays_splits/dk-{sport_name}.{league_id}.html"], stderr=subprocess.DEVNULL)
        except Exception:
            pass

        league_soup = BeautifulSoup(league_content, "html.parser")
        for container in league_soup.find_all(class_='sp-table-wrap'):
            table = container.find('table', class_='sp-table')
            if not table:
                continue

            for thead in table.find_all('thead'):
                tbody = thead.find_next_sibling('tbody')
                if not tbody:
                    continue
                header_th = thead.find('th')
                if not header_th:
                    continue

                try:
                    date_val = parse_vsin_section_date(header_th)
                except Exception:
                    date_val = dt.datetime.now()

                all_rows = tbody.find_all('tr', class_='sp-row')
                for i in range(0, len(all_rows), 2):
                    try:
                        away_row = all_rows[i]
                        home_row = all_rows[i + 1]
                        away_data = away_row.find_all('td')
                        home_data = home_row.find_all('td')
                        if len(away_data) < 11:
                            continue

                        gameid = parse_dkid(away_row)
                        if gameid == "n/a":
                            gameid = parse_dkid(home_row)
                        if gameid == "n/a":
                            gameid = None

                        away_link = away_row.find('td', class_='sp-cell-team')
                        home_link = home_row.find('td', class_='sp-cell-team')
                        if not away_link or not home_link:
                            continue

                        away_team = away_link.text.strip()
                        home_team = home_link.text.strip()
                        # Clean VSiN pick annotations if present
                        away_team = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", away_team, flags=re.IGNORECASE)
                        home_team = re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", home_team, flags=re.IGNORECASE)

                        handle_rl = parse_perc(away_data[3].text)
                        tickets_rl = parse_perc(away_data[4].text)
                        handle_total = parse_perc(away_data[6].text)
                        tickets_total = parse_perc(away_data[7].text)
                        handle_ml = parse_perc(away_data[9].text)
                        tickets_ml = parse_perc(away_data[10].text)
                        line_spread, line_total, line_moneyline = extract_dk_home_lines(away_data, home_data)

                        if not dry_run:
                            result = upsert_dk_game(
                                cur,
                                tickets_spread=tickets_rl,
                                tickets_total=tickets_total,
                                tickets_moneyline=tickets_ml,
                                cash_spread=handle_rl,
                                cash_total=handle_total,
                                cash_moneyline=handle_ml,
                                line_spread=line_spread,
                                line_total=line_total,
                                line_moneyline=line_moneyline,
                                dk_id=gameid,
                                sport="TEN",
                                game_date=date_val,
                                away_team=away_team,
                                home_team=home_team,
                            )
                            if result:
                                total_upserted += 1
                                print(f"  [{result[1].upper()}] {away_team} vs {home_team} (dk_id: {gameid})")
                        else:
                            print(f"  [DRY-RUN] Would upsert {away_team} vs {home_team} (dk_id: {gameid})")
                    except Exception as row_exc:
                        continue

    try:
        import subprocess
        subprocess.run([sys.executable, str(REPO_DIR / "mdconvert.py")], cwd=REPO_DIR, timeout=60, check=False)
    except Exception as exc:
        print(f"[Tennis Splits] mdconvert warning: {exc}")

    print(f"\n🎾 [Tennis Splits] Complete. Total games processed/updated: {total_upserted}")
    return total_upserted


def main():
    parser = argparse.ArgumentParser(description="Active Tennis Leagues DraftKings Splits Monitor")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without database writes")
    parser.add_argument("cmd", nargs="?", default="", help="Optional command argument (e.g. 'print')")
    args = parser.parse_args()

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()
    ensure_dk_line_columns(cur)

    try:
        scrape_tennis_splits(cur, dry_run=args.dry_run)
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
