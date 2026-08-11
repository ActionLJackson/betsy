#!/usr/bin/env python3
import pickle
import time
import os
import sys
import gzip
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.chrome.service import Service as ChromeService
from webdriver_manager.chrome import ChromeDriverManager
#from selenium.webdriver.common.window_type import WindowType

# Opens a new TAB and switches to it automatically

chrome_options = Options()
# Set up debugger address if you are connecting to an existing browser instance
#chrome_options.add_argument("--auto-open-devtools-for-tabs")
port = sys.argv[3] if len(sys.argv) > 3 else "9222"
chrome_options.add_experimental_option("debuggerAddress", "127.0.0.1:" + port)

use_stealth = "--stealth" in sys.argv
if use_stealth:
    sys.argv.remove("--stealth")

# Initialize Driver
driver = None
if use_stealth:
    try:
        import undetected_chromedriver as uc
        uc_options = uc.ChromeOptions()
        uc_options.add_experimental_option("debuggerAddress", "127.0.0.1:" + port)
        driver = uc.Chrome(options=uc_options)
        print("[vsin-cookie] Initialized stealth undetected_chromedriver driver.")
    except Exception as e:
        print(f"[vsin-cookie] Notice: stealth driver initialization note: {e}")

if not driver:
    service = ChromeService(ChromeDriverManager().install())
    driver = webdriver.Chrome(options=chrome_options, service=service)

# Ensure command line arguments exist
if len(sys.argv) < 3:
    print("Usage: python script.py <url> <output_gz_file>")
    sys.exit(1)

target_url = sys.argv[1]
output_file = sys.argv[2]
if os.path.dirname(output_file):
    os.makedirs(os.path.dirname(output_file), exist_ok=True)

def is_logged_in(driver):
    """
    Checks if the user is logged in anywhere on VSiN (vsin.com or data.vsin.com).
    1. Checks 'vsin_auth' cookie ('premium') on data.vsin.com / global domain.
    2. Checks Piano ID identity (tp.pianoId.isUserValid()) on vsin.com main site pages.
    """
    try:
        cookie = driver.get_cookie("vsin_auth")
        if cookie and str(cookie.get("value", "")).lower() in ("premium", "pro"):
            return True
    except Exception:
        pass

    try:
        is_valid = driver.execute_script(
            "return (typeof tp !== 'undefined' && tp.pianoId && typeof tp.pianoId.isUserValid === 'function' && tp.pianoId.isUserValid());"
        )
        if is_valid:
            return True
    except Exception:
        pass

    return False

# Capture initial window handle
original_window = driver.current_window_handle

# Open a new tab and switch to it
print("[vsin-cookie] Opening a new tab for isolation...")
driver.switch_to.new_window('tab')

try:
    print(f"[vsin-cookie] Connecting and navigating to: {target_url}")
    driver.get(target_url)
    time.sleep(4)

    # 1. Attempt to load cookies if logged out
    if not is_logged_in(driver):
        print("[vsin-cookie] Detected logged out state (missing 'vsin_auth' cookie). Attempting to load cookies from vsin_cookies.pkl...")
        cookie_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vsin_cookies.pkl")
        if os.path.exists(cookie_path):
            try:
                with open(cookie_path, "rb") as f:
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
        else:
            print("[vsin-cookie] No saved cookies file found.")

    # 2. Re-check state and save cookies if we are now successfully logged in
    if is_logged_in(driver):
        print("[vsin-cookie] Successfully logged in! Saving/updating cookies to vsin_cookies.pkl...")
        try:
            cookie_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vsin_cookies.pkl")
            with open(cookie_path, "wb") as f:
                pickle.dump(driver.get_cookies(), f)
        except Exception as e:
            print(f"[vsin-cookie] Error saving cookies: {e}")
    else:
        print("[vsin-cookie] WARNING: Still logged out. Please log in manually in your Chrome browser window.")

    # Writing to Gzip
    # We use 'wb' (write binary) because driver.page_source.encode('utf-8') returns bytes
    if output_file.endswith(".gz"):
        gzip_file = output_file
    else:
        gzip_file = output_file + ".html.gz"

    with gzip.open(gzip_file, 'wb') as f:
        f.write(driver.page_source.encode('utf-8'))

    if ".gz" not in output_file:
        with open(output_file + ".html", 'wb') as f:
            f.write(driver.page_source.encode('utf-8'))
finally:
    try:
        print("[vsin-cookie] Closing isolation tab...")
        driver.close()
        # Switch back to the original handle if it still exists
        if original_window in driver.window_handles:
            driver.switch_to.window(original_window)
    except Exception as e:
        print(f"[vsin-cookie] Error during cleanup: {e}")

#print(f"Page source saved to {output_file}")
# No need for f.close() when using the 'with' statement
