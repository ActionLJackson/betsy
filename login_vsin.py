#!/usr/bin/env python3
"""
login_vsin.py

Automated VSiN Login & Cookie Refresher:
1. Launches Chrome on remote debugging port (default 9223) if not already active.
2. Connects via Selenium to authenticate on www.vsin.com / data.vsin.com.
3. Automatically logs in with credentials if logged out.
4. Extracts session & subscriber cookies and saves them to vsin_cookies.pkl.
5. Verifies that requests.get() works with saved cookies against https://data.vsin.com/propicks/active/?.
"""

import argparse
import json
import os
import pickle
import subprocess
import sys
import time
from pathlib import Path

import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

from vsin_captcha_guard import enforce_vsin_rate_limit

REPO_DIR = Path(__file__).resolve().parent
COOKIE_PATH = REPO_DIR / "vsin_cookies.pkl"
COOKIE_JSON_PATH = REPO_DIR / "vsin_cookies.json"

DEFAULT_CHROME_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DEFAULT_USER_DATA_DIR = Path.home() / ".betsy-gemini-chrome" / "Joey"


def is_port_open(port: int) -> bool:
    try:
        r = requests.get(f"http://127.0.0.1:{port}/json/version", timeout=1.5)
        return r.status_code == 200
    except Exception:
        return False


def launch_chrome_debugger(port: int, user_data_dir: Path):
    if is_port_open(port):
        print(f"[vsin-login] Chrome is already running on port {port}.")
        return

    chrome_bin = os.environ.get("CHROME_BIN", DEFAULT_CHROME_BIN)
    if not os.path.exists(chrome_bin):
        raise FileNotFoundError(f"Chrome binary not found at: {chrome_bin}")

    user_data_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        chrome_bin,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--new-window",
        "https://www.vsin.com/login/",
    ]
    print(f"[vsin-login] Launching Chrome on port {port} (data dir: {user_data_dir})...")
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    for i in range(15):
        time.sleep(1)
        if is_port_open(port):
            print(f"[vsin-login] Chrome remote debugging port {port} is ready.")
            return
    raise TimeoutError(f"Chrome did not start listening on port {port} within 15 seconds.")


def is_authenticated(driver) -> bool:
    try:
        auth_c = driver.get_cookie("vsin_auth")
        if auth_c and str(auth_c.get("value", "")).lower() in ("premium", "pro"):
            return True
    except Exception:
        pass

    try:
        valid = driver.execute_script(
            "return (typeof tp !== 'undefined' && tp.pianoId && typeof tp.pianoId.isUserValid === 'function' && tp.pianoId.isUserValid());"
        )
        if valid:
            return True
    except Exception:
        pass

    # Check page DOM for signs of logged in state
    try:
        page = driver.page_source.lower()
        if "log out" in page or "sign out" in page or "my account" in page or "account settings" in page:
            return True
    except Exception:
        pass

    return False


def attempt_login(driver, email: str, password: str):
    print("[vsin-login] Checking login page elements...")
    time.sleep(3)

    # Check if piano modal/iframe is active
    iframes = driver.find_elements(By.TAG_NAME, "iframe")
    piano_iframe = None
    for frame in iframes:
        src = frame.get_attribute("src") or ""
        fid = frame.get_attribute("id") or ""
        fname = frame.get_attribute("name") or ""
        if "piano" in src.lower() or "piano" in fid.lower() or "piano" in fname.lower() or "id.piano.io" in src.lower():
            piano_iframe = frame
            break

    target_context = driver
    if piano_iframe:
        print("[vsin-login] Switching to Piano ID iframe...")
        driver.switch_to.frame(piano_iframe)
        target_context = driver

    # Look for email input
    email_field = None
    for selector in ["input[type='email']", "#email", "input[name='email']", "input[name='username']", "input#user-email"]:
        try:
            elem = target_context.find_element(By.CSS_SELECTOR, selector)
            if elem.is_displayed():
                email_field = elem
                break
        except Exception:
            pass

    if email_field:
        print(f"[vsin-login] Entering email: {email}")
        email_field.clear()
        email_field.send_keys(email)
        time.sleep(0.5)

    # Look for password input
    password_field = None
    for selector in ["input[type='password']", "#password", "input[name='password']", "input#user-password"]:
        try:
            elem = target_context.find_element(By.CSS_SELECTOR, selector)
            if elem.is_displayed():
                password_field = elem
                break
        except Exception:
            pass

    if password_field:
        print("[vsin-login] Entering password...")
        password_field.clear()
        password_field.send_keys(password)
        time.sleep(0.5)

    # Submit login
    submitted = False
    for selector in ["button[type='submit']", "input[type='submit']", ".login-button", "button.submit-button", "button.btn-primary"]:
        try:
            btn = target_context.find_element(By.CSS_SELECTOR, selector)
            if btn.is_displayed():
                print(f"[vsin-login] Clicking submit button ({selector})...")
                btn.click()
                submitted = True
                break
        except Exception:
            pass

    if not submitted and password_field:
        print("[vsin-login] Submitting via Enter key...")
        password_field.send_keys(Keys.RETURN)
        submitted = True

    if piano_iframe:
        driver.switch_to.default_content()

    print("[vsin-login] Waiting for authentication to finalize...")
    time.sleep(6)


def save_and_verify_cookies(driver):
    # Navigate to active propicks to ensure all domain cookies are set
    enforce_vsin_rate_limit(min_interval=10.0, caller="login_vsin.py (selenium)")
    print("[vsin-login] Navigating to https://data.vsin.com/propicks/active/?...")
    driver.get("https://data.vsin.com/propicks/active/?")
    time.sleep(4)

    raw_cookies = driver.get_cookies()
    print(f"[vsin-login] Extracted {len(raw_cookies)} cookies from browser.")

    # Save as pickle
    with open(COOKIE_PATH, "wb") as f:
        pickle.dump(raw_cookies, f)
    print(f"✅ Saved cookies to {COOKIE_PATH}")

    # Save as JSON for reference
    with open(COOKIE_JSON_PATH, "w") as f:
        json.dump(raw_cookies, f, indent=2)
    print(f"✅ Saved JSON cookies to {COOKIE_JSON_PATH}")

    # Test pure requests.get()
    cookie_dict = {c["name"]: c["value"] for c in raw_cookies if isinstance(c, dict) and "name" in c and "value" in c}
    headers = {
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
    enforce_vsin_rate_limit(min_interval=10.0, caller="login_vsin.py (requests)")
    print("[vsin-login] Testing HTTP requests fast path with saved cookies...")
    res = requests.get("https://data.vsin.com/propicks/active/?", cookies=cookie_dict, headers=headers, timeout=15)
    print(f"[vsin-login] HTTP Response Status: {res.status_code} ({len(res.content):,} bytes)")

    has_table = "<table" in res.text.lower() or "vsinexpertid=" in res.text.lower() or "sp-table" in res.text.lower()
    if res.status_code == 200 and has_table:
        print("🎉 SUCCESS! Saved cookies are fully authenticated. Fast requests path is working perfectly!")
        return True
    else:
        print("⚠️ Warning: Response received, but table markers not detected. Verify Pro subscription access.")
        return False


def main():
    parser = argparse.ArgumentParser(description="Login to VSiN and save session cookies.")
    parser.add_argument("--port", type=int, default=9223, help="Chrome remote debugging port (default: 9223).")
    parser.add_argument("--email", default="pickalerts@gmail.com", help="VSiN login email.")
    parser.add_argument("--password", default="7CLLLcw6u2_Yi.Y$", help="VSiN login password.")
    parser.add_argument("--data-dir", default=str(DEFAULT_USER_DATA_DIR), help="Chrome user data directory.")
    args = parser.parse_args()

    user_data_dir = Path(args.data_dir).expanduser()
    launch_chrome_debugger(args.port, user_data_dir)

    chrome_options = Options()
    chrome_options.add_experimental_option("debuggerAddress", f"127.0.0.1:{args.port}")

    print(f"[vsin-login] Connecting Selenium to Chrome at 127.0.0.1:{args.port}...")
    service = ChromeService(ChromeDriverManager().install())
    driver = webdriver.Chrome(options=chrome_options, service=service)

    try:
        print("[vsin-login] Navigating to https://www.vsin.com/login/...")
        driver.get("https://www.vsin.com/login/")
        time.sleep(3)

        if not is_authenticated(driver):
            print("[vsin-login] Not logged in. Attempting automatic login...")
            attempt_login(driver, args.email, args.password)
        else:
            print("[vsin-login] Already authenticated in this browser session.")

        save_and_verify_cookies(driver)
    finally:
        print("[vsin-login] Finished session.")


if __name__ == "__main__":
    main()
