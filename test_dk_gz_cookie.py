#!/usr/bin/env python3
"""
test_dk_gz_cookie.py

Fast VSiN page fetcher.
1. Fast path: Attempts pure HTTP request using saved cookies from vsin_cookies.pkl (no Chrome browser needed).
2. Fallback path: If cookies are missing or expired, connects to Chrome on remote debugging port (default 9222)
   to load/refresh cookies and save them to vsin_cookies.pkl.
3. Auto-login: If logged out and VSIN_USERNAME/VSIN_PASSWORD are set in the environment, automates login on vsin.com.
"""

import gzip
import os
import pickle
import sys
import time
import requests

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
COOKIE_PATH = os.path.join(REPO_DIR, "vsin_cookies.pkl")

# Ensure command line arguments exist
use_stealth = "--stealth" in sys.argv
if use_stealth:
    sys.argv.remove("--stealth")

if len(sys.argv) < 3:
    print("Usage: python test_dk_gz_cookie.py <url> <output_gz_file> [port]")
    sys.exit(1)

target_url = sys.argv[1]
output_file = sys.argv[2]
port = sys.argv[3] if len(sys.argv) > 3 else "9222"

if os.path.dirname(output_file):
    os.makedirs(os.path.dirname(output_file), exist_ok=True)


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


def try_requests_fast_path(url: str, output_path: str) -> bool:
    """Attempts to fetch URL using requests and saved cookies."""
    if not os.path.exists(COOKIE_PATH):
        return False

    try:
        with open(COOKIE_PATH, "rb") as f:
            c_list = pickle.load(f)
            cookies = {c["name"]: c["value"] for c in c_list if isinstance(c, dict) and "name" in c and "value" in c}
    except Exception:
        return False

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://data.vsin.com/",
    }

    try:
        resp = requests.get(url, cookies=cookies, headers=headers, timeout=12)
        if resp.status_code == 200 and len(resp.content) > 100:
            text_lower = resp.text.lower()
            if "sp-table-wrap" in resp.text or "<table" in text_lower or "picks" in url.lower():
                save_output_content(resp.content, output_path)
                print(f"[vsin-cookie] Fetched {url} via saved cookies (fast path, {len(resp.content):,} bytes).")
                return True
    except Exception as exc:
        print(f"[vsin-cookie] Fast path exception: {exc}")

    return False


def ensure_chrome_running(debug_port: str = "9222"):
    """Checks if Chrome is listening on port; if not, launches start_chrome_headless.sh on-demand."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json/version", timeout=1) as resp:
            if resp.status == 200:
                return True
    except Exception:
        pass

    print(f"[vsin-cookie] Chrome is not running on port {debug_port}. Starting on-demand...")
    script_path = os.path.join(REPO_DIR, "start_chrome_headless.sh")
    if os.path.exists(script_path):
        import subprocess
        res = subprocess.run([script_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0:
            print("[vsin-cookie] On-demand Chrome launched successfully.")
            return True
        else:
            print(f"[vsin-cookie] Failed to launch Chrome on demand: {res.stderr}")
    return False


# 1. Try fast path first
if try_requests_fast_path(target_url, output_file):
    sys.exit(0)

# 2. Fallback to Selenium browser to refresh cookies (only start Chrome if fast path failed)
ensure_chrome_running(port)
print(f"[vsin-cookie] Fast path unavailable. Connecting to Chrome on port {port} to refresh cookies...")

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service as ChromeService
from webdriver_manager.chrome import ChromeDriverManager

chrome_options = Options()
chrome_options.add_experimental_option("debuggerAddress", f"127.0.0.1:{port}")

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


def try_auto_login(d):
    """Attempts automated login if VSIN_USERNAME and VSIN_PASSWORD are provided."""
    username = os.environ.get("VSIN_USERNAME") or os.environ.get("VSIN_EMAIL")
    password = os.environ.get("VSIN_PASSWORD")
    if not username or not password:
        return False

    print("[vsin-cookie] Attempting automated login with VSIN credentials...")
    try:
        d.get("https://www.vsin.com/my-account/login/")
        time.sleep(3)
        from selenium.webdriver.common.by import By
        email_inputs = d.find_elements(By.CSS_SELECTOR, "input[type='email'], input[name='email'], #email, #username")
        pass_inputs = d.find_elements(By.CSS_SELECTOR, "input[type='password'], input[name='password'], #password")
        if email_inputs and pass_inputs:
            email_inputs[0].clear()
            email_inputs[0].send_keys(username)
            pass_inputs[0].clear()
            pass_inputs[0].send_keys(password)

            submit_buttons = d.find_elements(By.CSS_SELECTOR, "button[type='submit'], input[type='submit'], .piano-id-button")
            if submit_buttons:
                submit_buttons[0].click()
                time.sleep(5)
                if is_logged_in(d):
                    print("[vsin-cookie] Automated login succeeded!")
                    return True
    except Exception as e:
        print(f"[vsin-cookie] Automated login attempt error: {e}")

    return False


original_window = driver.current_window_handle
print("[vsin-cookie] Opening a new tab for isolation...")
driver.switch_to.new_window("tab")

try:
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
                print("[vsin-cookie] Cookies loaded and injected. Refreshing page...")
                driver.refresh()
                time.sleep(4)
            except Exception as e:
                print(f"[vsin-cookie] Error injecting cookies: {e}")

    # If still logged out, attempt automated login if credentials are set
    if not is_logged_in(driver):
        if try_auto_login(driver):
            driver.get(target_url)
            time.sleep(4)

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
