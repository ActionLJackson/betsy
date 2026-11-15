#!/usr/bin/env python3
"""
test_dk_gz_cookie.py

Fast VSiN page fetcher.
1. Fast path: Attempts pure HTTP request using saved cookies from vsin_cookies.pkl (no Chrome browser needed).
2. Fallback path: If cookies are missing or expired, connects to Chrome on remote debugging port (default 9222)
   to load/refresh cookies and save them to vsin_cookies.pkl.
"""

import gzip
import os
import pickle
import sys
import time
import requests

from vsin_captcha_guard import enforce_vsin_rate_limit

REPO_DIR = os.path.dirname(os.path.abspath(__file__))

# Support alternating VSiN users (julian vs pickalerts) via --user or VSIN_COOKIE_USER env var
cookie_user = os.environ.get("VSIN_COOKIE_USER", "").strip().lower()
for idx, arg in enumerate(list(sys.argv)):
    if arg.startswith("--user="):
        cookie_user = arg.split("=", 1)[1].strip().lower()
        sys.argv.remove(arg)
        break
    elif arg == "--user" and idx + 1 < len(sys.argv):
        cookie_user = sys.argv[idx + 1].strip().lower()
        del sys.argv[idx:idx + 2]
        break

if cookie_user == "auto":
    import datetime as dt
    from zoneinfo import ZoneInfo
    now_hr = dt.datetime.now(ZoneInfo("America/New_York")).hour
    cookie_user = "julian" if (now_hr % 2 == 0) else "pickalerts"

if cookie_user in ("julian", "pickalerts"):
    cand_pkl = os.path.join(REPO_DIR, f"{cookie_user}_cookies.pkl")
    cand_json = os.path.join(REPO_DIR, f"{cookie_user}_cookies.json")
    COOKIE_PATH = cand_pkl if os.path.exists(cand_pkl) else os.path.join(REPO_DIR, "vsin_cookies.pkl")
    COOKIE_JSON_PATH = cand_json if os.path.exists(cand_json) else os.path.join(REPO_DIR, "vsin_cookies.json")
    print(f"[vsin-cookie] Using VSiN account profile: {cookie_user} ({os.path.basename(COOKIE_PATH)})")
else:
    COOKIE_PATH = os.path.join(REPO_DIR, "vsin_cookies.pkl")
    COOKIE_JSON_PATH = os.path.join(REPO_DIR, "vsin_cookies.json")

# Ensure command line arguments exist
use_stealth = "--stealth" in sys.argv
if use_stealth:
    sys.argv.remove("--stealth")

random_sleep = "--random-sleep" in sys.argv
if random_sleep:
    sys.argv.remove("--random-sleep")

if len(sys.argv) < 3:
    print("Usage: python test_dk_gz_cookie.py <url> <output_gz_file> [port] [--random-sleep] [--stealth]")
    sys.exit(1)

target_url = sys.argv[1]
output_file = sys.argv[2]
port = sys.argv[3] if len(sys.argv) > 3 else "9222"

if os.path.dirname(output_file):
    os.makedirs(os.path.dirname(output_file), exist_ok=True)

# Random jitter sleep from 1-5 minutes (60-300 seconds) before issuing the request
if random_sleep or os.environ.get("VSIN_RANDOM_SLEEP") in ("1", "true", "yes"):
    import random
    sleep_secs = random.randint(60, 300)
    print(f"[vsin-cookie] Random sleep before request: waiting {sleep_secs}s ({sleep_secs / 60:.1f}m) to avoid fixed 0/15/30/45 timing...")
    time.sleep(sleep_secs)


def save_output_content(content_bytes: bytes, output_path: str):
    """Writes content to .html.gz and .html paths."""
    if output_path.endswith(".gz"):
        gzip_file = output_path
        html_file = output_path[:-3] if output_path.endswith(".html.gz") else output_path + ".html"
    else:
        gzip_file = output_path + ".html.gz"
        html_file = output_path + ".html" if not output_path.endswith(".html") else output_path

    os.makedirs(os.path.dirname(os.path.abspath(gzip_file)), exist_ok=True)
    with gzip.open(gzip_file, "wb") as f:
        f.write(content_bytes)

    try:
        with open(html_file, "wb") as f:
            f.write(content_bytes)
    except Exception:
        pass


def get_chrome_headers() -> dict:
    """Returns modern desktop Chrome browser headers to avoid detection as a headless bot."""
    return {
        "Host": "data.vsin.com",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-User": "?1",
        "Sec-Fetch-Dest": "document",
        "sec-ch-ua": '"Google Chrome";v="153", "Chromium";v="153", "Not?A_Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"macOS"',
        "Referer": "https://data.vsin.com/",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "max-age=0",
        "Priority": "u=0, i",
    }


def load_vsin_cookies() -> dict:
    """Loads cookies from vsin_cookies.pkl or falls back to vsin_cookies.json."""
    if os.path.exists(COOKIE_PATH):
        try:
            with open(COOKIE_PATH, "rb") as f:
                c_list = pickle.load(f)
                return {c["name"]: c["value"] for c in c_list if isinstance(c, dict) and "name" in c and "value" in c}
        except Exception:
            pass
    if os.path.exists(COOKIE_JSON_PATH):
        try:
            import json
            with open(COOKIE_JSON_PATH, "r") as f:
                c_list = json.load(f)
                return {c["name"]: c["value"] for c in c_list if isinstance(c, dict) and "name" in c and "value" in c}
        except Exception:
            pass
    return {}


def try_requests_fast_path(url: str, output_path: str) -> bool:
    """Attempts to fetch URL using requests and saved cookies."""
    # Never use requests library for VSiN picks - always use Chrome debugger session on port 9222
    if "propicks" in url or "picks" in url:
        return False

    cookies = load_vsin_cookies()
    if not cookies:
        return False

    headers = get_chrome_headers()

    try:
        enforce_vsin_rate_limit(min_interval=10.0, caller="test_dk_gz_cookie (requests)")
        resp = requests.get(url, cookies=cookies, headers=headers, timeout=15)
        if resp.status_code == 200 and len(resp.content) > 100:
            text_lower = resp.text.lower()
            if "sp-table-wrap" in resp.text or "<table" in text_lower or "sp-league" in text_lower or "view=all" in url.lower():
                save_output_content(resp.content, output_path)
                print(f"[vsin-cookie] Fetched {url} via saved cookies (fast path, {len(resp.content):,} bytes).")
                return True
    except Exception as exc:
        print(f"[vsin-cookie] Fast path exception: {exc}")

    return False


# 1. Try fast path first
if try_requests_fast_path(target_url, output_file):
    sys.exit(0)

# 2. Fallback to Selenium browser to refresh cookies
print(f"[vsin-cookie] Fast path unavailable. Connecting to Chrome on port {port} to refresh cookies...")

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service as ChromeService
from webdriver_manager.chrome import ChromeDriverManager

chrome_options = Options()
chrome_options.add_experimental_option("debuggerAddress", f"127.0.0.1:{port}")
chrome_options.add_argument("--disable-blink-features=AutomationControlled")
chrome_options.add_experimental_option("excludeSwitches", ["enable-automation"])
chrome_options.add_experimental_option("useAutomationExtension", False)
chrome_options.add_argument("user-agent=Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36")

driver = None
if use_stealth:
    try:
        import undetected_chromedriver as uc
        uc_options = uc.ChromeOptions()
        uc_options.add_experimental_option("debuggerAddress", f"127.0.0.1:{port}")
        driver = uc.Chrome(options=uc_options)
        print("[vsin-cookie] Initialized stealth undetected_chromedriver driver.")
    except Exception as e:
        print(f"[vsin-cookie] Notice: stealth driver initialization note: {e}")

if not driver:
    service = ChromeService(ChromeDriverManager().install())
    driver = webdriver.Chrome(options=chrome_options, service=service)


def is_logged_in(d):
    try:
        cookie = d.get_cookie("vsin_auth")
        if cookie and str(cookie.get("value", "")).lower() in ("premium", "pro"):
            return True
    except Exception:
        pass

    try:
        is_valid = d.execute_script(
            "return (typeof tp !== 'undefined' && tp.pianoId && typeof tp.pianoId.isUserValid === 'function' && tp.pianoId.isUserValid());"
        )
        if is_valid:
            return True
    except Exception:
        pass
    return False


original_window = driver.current_window_handle
print("[vsin-cookie] Opening a new tab for isolation...")
driver.switch_to.new_window("tab")

try:
    enforce_vsin_rate_limit(min_interval=10.0, caller="test_dk_gz_cookie (selenium)")
    print(f"[vsin-cookie] Connecting and navigating to: {target_url}")
    driver.get(target_url)
    time.sleep(4)

    if not is_logged_in(driver):
        print("[vsin-cookie] Detected logged out state. Attempting to load cookies from vsin_cookies.pkl...")
        if os.path.exists(COOKIE_PATH):
            try:
                with open(COOKIE_PATH, "rb") as f:
                    cookies = pickle.load(f)
                for cookie in cookies:
                    try:
                        driver.add_cookie(cookie)
                    except Exception:
                        pass
                enforce_vsin_rate_limit(min_interval=10.0, caller="test_dk_gz_cookie (cookie refresh)")
                print("[vsin-cookie] Cookies loaded and injected. Refreshing page...")
                driver.refresh()
                time.sleep(4)
            except Exception as e:
                print(f"[vsin-cookie] Error injecting cookies: {e}")

    if is_logged_in(driver):
        print("[vsin-cookie] Successfully logged in! Saving/updating cookies to vsin_cookies.pkl...")
        try:
            with open(COOKIE_PATH, "wb") as f:
                pickle.dump(driver.get_cookies(), f)
        except Exception as e:
            print(f"[vsin-cookie] Error saving cookies: {e}")
    else:
        print("[vsin-cookie] WARNING: Still logged out. Please log in manually in your Chrome browser window.")

    page_bytes = driver.page_source.encode("utf-8")
    save_output_content(page_bytes, output_file)
finally:
    try:
        print("[vsin-cookie] Closing isolation tab...")
        driver.close()
        if original_window in driver.window_handles:
            driver.switch_to.window(original_window)
    except Exception as e:
        print(f"[vsin-cookie] Error during cleanup: {e}")
