#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import re
import time
import argparse
import requests
from datetime import datetime
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

# Target files where session_id needs to be updated (kept for fallback pattern matching if needed)
TARGET_FILES = [
    "pikkit_get_today.py",
    "pikkit_get_league.py",
    "pikkit_nfl.py",
    "pikkit_get_all.py"
]

def load_dotenv():
    """Loads environment variables from .env.local and .env files in the script directory."""
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    for filename in [".env.local", ".env"]:
        path = os.path.join(repo_dir, filename)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    key = key.strip()
                    value = value.strip().strip('"').strip("'")
                    if key:
                        os.environ.setdefault(key, value)
        except Exception as e:
            print(f"Error loading {filename}: {e}")

def read_current_session_id():
    """Reads the current session_id from .env.local, .env, or falls back to pikkit_get_today.py."""
    load_dotenv()
    session_id = os.environ.get("PIKKIT_SESSION_ID")
    if session_id:
        return session_id

    filename = "pikkit_get_today.py"
    if not os.path.exists(filename):
        return None
    try:
        with open(filename, "r") as f:
            content = f.read()
        match = re.search(r'session_id\s*=\s*(?:os\.environ\.get\(\s*["\']PIKKIT_SESSION_ID["\']\s*,\s*)?["\']([a-f0-9]{24})["\']', content)
        if match:
            return match.group(1)
    except Exception as e:
        print(f"Error reading session_id from {filename}: {e}")
    return None

def verify_session_id(session_id):
    """Sends a request to the Pikkit API to check if the session_id is valid."""
    if not session_id:
        return False
    url = "https://prod-website.pikkit.app/events/all"
    headers = {
        "Authorization": session_id,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
    }
    params = {
        "query_date": datetime.now().strftime("%Y-%m-%d"),
        "league_offset": 0
    }
    try:
        print(f"Verifying session ID {session_id} against Pikkit API...")
        response = requests.get(url, headers=headers, params=params, timeout=10)
        if response.status_code == 200:
            print("Session ID is VALID.")
            return True
        else:
            print(f"Session ID is INVALID (Status Code: {response.status_code}).")
            return False
    except Exception as e:
        print(f"Error validating session ID: {e}")
        return False

def update_session_id_in_env(new_session_id):
    """Updates or adds PIKKIT_SESSION_ID in .env.local or .env."""
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    local_env_path = os.path.join(repo_dir, ".env.local")
    env_path = os.path.join(repo_dir, ".env")
    
    # Determine target file:
    # 1. If PIKKIT_SESSION_ID already exists in .env.local, use that
    # 2. If it already exists in .env, use that
    # 3. Otherwise, if .env.local exists, use that
    # 4. Otherwise, if .env exists, use that
    # 5. Default to .env.local
    target_path = None
    if os.path.isfile(local_env_path):
        with open(local_env_path, "r", encoding="utf-8") as f:
            if "PIKKIT_SESSION_ID" in f.read():
                target_path = local_env_path
                
    if not target_path and os.path.isfile(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            if "PIKKIT_SESSION_ID" in f.read():
                target_path = env_path
                
    if not target_path:
        if os.path.isfile(local_env_path):
            target_path = local_env_path
        elif os.path.isfile(env_path):
            target_path = env_path
        else:
            target_path = local_env_path
            
    lines = []
    updated = False
    if os.path.isfile(target_path):
        with open(target_path, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith("PIKKIT_SESSION_ID"):
                    lines.append(f"PIKKIT_SESSION_ID={new_session_id}\n")
                    updated = True
                else:
                    lines.append(line)
                    
    if not updated:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"PIKKIT_SESSION_ID={new_session_id}\n")
        
    with open(target_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
        
    print(f"Updated PIKKIT_SESSION_ID to {new_session_id} in {os.path.basename(target_path)}")

def scan_for_session_id(driver):
    """Scans localStorage, sessionStorage, and cookies for a 24-character hexadecimal session ID."""
    hex_24_pattern = re.compile(r'^[a-f0-9]{24}$')
    
    # 1. Scan localStorage
    try:
        keys = driver.execute_script("return Object.keys(window.localStorage);")
        for key in keys:
            val = driver.execute_script(f"return window.localStorage.getItem('{key}');")
            if val and hex_24_pattern.match(val):
                print(f"Found session_id in localStorage key '{key}': {val}")
                return val
    except Exception as e:
        print(f"Error scanning localStorage: {e}")

    # 2. Scan sessionStorage
    try:
        keys = driver.execute_script("return Object.keys(window.sessionStorage);")
        for key in keys:
            val = driver.execute_script(f"return window.sessionStorage.getItem('{key}');")
            if val and hex_24_pattern.match(val):
                print(f"Found session_id in sessionStorage key '{key}': {val}")
                return val
    except Exception as e:
        print(f"Error scanning sessionStorage: {e}")

    # 3. Scan cookies
    try:
        cookies = driver.get_cookies()
        for cookie in cookies:
            val = cookie.get('value')
            if val and hex_24_pattern.match(val):
                print(f"Found session_id in cookie '{cookie.get('name')}': {val}")
                return val
    except Exception as e:
        print(f"Error scanning cookies: {e}")

    # 4. Scan nested JSON objects in localStorage
    try:
        keys = driver.execute_script("return Object.keys(window.localStorage);")
        for key in keys:
            val = driver.execute_script(f"return window.localStorage.getItem('{key}');")
            if val and (val.startswith('{') or val.startswith('[')):
                matches = re.findall(r'\b[a-f0-9]{24}\b', val)
                if matches:
                    print(f"Found nested session_id in localStorage key '{key}': {matches[0]}")
                    return matches[0]
    except Exception as e:
        print(f"Error scanning nested localStorage: {e}")

    return None

def delete_all_matching_emails(driver):
    """Searches for starred Pikkit verification emails, selects all, and deletes them."""
    print("Checking for and deleting any stale Pikkit verification emails...")
    try:
        driver.get("https://mail.google.com/mail/u/0/#search/%22Pikkit+verification%22+is%3Astarred")
        
        # Wait for either rows to appear or the "no messages" container
        start_wait = time.time()
        has_emails = False
        while time.time() - start_wait < 10:
            # Check if we are redirected to a Google Account login page
            current_url = driver.current_url
            if "accounts.google.com" in current_url or "workspace.google.com" in current_url:
                print("Warning: Gmail is not logged in on this profile.")
                return
                
            rows = driver.find_elements(By.XPATH, "//tr[@role='row']")
            if rows:
                has_emails = True
                break
            
            # Check if Gmail shows "No messages match your search"
            try:
                body_text = driver.find_element(By.TAG_NAME, "body").text
                if "No messages match your search" in body_text or "No mail matches" in body_text:
                    break
            except Exception:
                pass
            time.sleep(1)
            
        if not has_emails:
            print("No starred Pikkit verification emails found to clean up.")
            return
            
        print("Found starred Pikkit verification emails. Deleting them...")
        
        # Click the "Select all" checkbox at the top-left of the toolbar
        select_all_checkboxes = [
            "//span[@role='checkbox' and @aria-label='Select']",
            "//span[@role='checkbox' and contains(@aria-label, 'Select')]",
            "//div[@role='button' and @aria-label='Select']//span[@role='checkbox']",
            "//div[@aria-label='Select']",
            "//div[@role='presentation']//div[@role='button' and @aria-label='Select']"
        ]
        
        clicked_select_all = False
        for xpath in select_all_checkboxes:
            try:
                checkboxes = driver.find_elements(By.XPATH, xpath)
                for cb in checkboxes:
                    if cb.is_displayed():
                        cb.click()
                        clicked_select_all = True
                        print("Clicked 'Select all' checkbox.")
                        break
                if clicked_select_all:
                    break
            except Exception:
                continue
                
        if not clicked_select_all:
            # Fallback: try to select individual row checkboxes
            print("Could not click 'Select all' checkbox. Trying individual checkboxes...")
            row_checkboxes = driver.find_elements(By.XPATH, "//tr[@role='row']//div[@role='checkbox']")
            for cb in row_checkboxes:
                try:
                    if cb.is_displayed():
                        cb.click()
                        clicked_select_all = True
                except Exception:
                    pass
            if clicked_select_all:
                print("Selected individual checkboxes.")
            
        time.sleep(1)
        
        # Click the Delete button in the toolbar
        delete_xpaths = [
            "//div[@act='10']",
            "//div[@aria-label='Delete' or @data-tooltip='Delete']",
            "//div[contains(@class, 'ar9')]"
        ]
        
        clicked_delete = False
        for xpath in delete_xpaths:
            try:
                delete_btns = driver.find_elements(By.XPATH, xpath)
                for btn in delete_btns:
                    if btn.is_displayed() and btn.is_enabled():
                        btn.click()
                        clicked_delete = True
                        print("Clicked 'Delete' button.")
                        break
                if clicked_delete:
                    break
            except Exception:
                continue
                
        if not clicked_delete:
            # Try javascript click on any found delete button
            for xpath in delete_xpaths:
                try:
                    delete_btns = driver.find_elements(By.XPATH, xpath)
                    for btn in delete_btns:
                        if btn.is_displayed():
                            driver.execute_script("arguments[0].click();", btn)
                            clicked_delete = True
                            print("Clicked 'Delete' button via JS.")
                            break
                    if clicked_delete:
                        break
                except Exception:
                    continue
                    
        if clicked_delete:
            print("Successfully deleted stale Pikkit verification emails.")
            time.sleep(2)
        else:
            print("Warning: Could not find or click the 'Delete' button.")
            
    except Exception as e:
        print(f"Error during stale email deletion: {e}")

def main():
    parser = argparse.ArgumentParser(description="Refresh Pikkit session ID")
    parser.add_argument('--force', action='store_true', help="Force refresh even if current session ID is valid")
    parser.add_argument('--stealth', action='store_true', help="Use undetected-chromedriver for stealth browser interaction")
    args = parser.parse_args()

    # Step 1: Read and verify current session ID
    current_sid = read_current_session_id()
    if current_sid and not args.force:
        if verify_session_id(current_sid):
            print("Pikkit session is still active and valid. No refresh needed.")
            return

    print("Refreshing Pikkit session ID...")

    # Step 2: Initialize Chrome driver
    driver = None
    if args.stealth:
        try:
            import undetected_chromedriver as uc
            options = uc.ChromeOptions()
            options.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
            driver = uc.Chrome(options=options)
            print("Initialized stealth undetected_chromedriver driver attached to port 9222.")
        except Exception as uc_err:
            print(f"Notice: undetected_chromedriver error: {uc_err}. Falling back to standard Chrome options...")

    if not driver:
        chrome_options = Options()
        chrome_options.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
        try:
            driver = webdriver.Chrome(options=chrome_options)
        except Exception as e:
            print(f"Error connecting to Chrome on port 9222: {e}")
            print("Please ensure Chrome is running with --remote-debugging-port=9222.")
            sys.exit(1)

    gmail_handle = None
    try:
        # Step 3: Check if already logged in by navigating to events page first
        driver.get("https://app.pikkit.com/events")
        time.sleep(5)
        
        token = scan_for_session_id(driver)
        if token:
            print(f"Successfully extracted valid session token from active browser state: {token}")
            update_session_id_in_env(token)
            return

        # Step 4: Automate login flow since not currently logged in
        print("Not logged in. Initiating phone and Gmail MFA verification flow...")
        
        # Open Gmail first to clean up any stale starred verification codes
        original_handle = driver.current_window_handle
        driver.switch_to.new_window('tab')
        gmail_handle = driver.current_window_handle
        delete_all_matching_emails(driver)
        
        # Switch back to Pikkit to initiate login
        driver.switch_to.window(original_handle)
        driver.get("https://app.pikkit.com/login")
        
        # Find and input phone number
        phone_input = WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.XPATH, "//input[@type='tel' or @placeholder='Phone Number' or contains(@class, 'phone')]"))
        )
        phone_input.clear()
        phone_input.send_keys("8572711711")
        time.sleep(2)  # Wait for React state to update
        
        # Click Send Code
        send_btn = WebDriverWait(driver, 10).until(
            EC.element_to_be_clickable((By.XPATH, "//button[contains(., 'Continue') or contains(., 'Send') or @type='submit']"))
        )
        try:
            send_btn.click()
        except Exception:
            driver.execute_script("arguments[0].click();", send_btn)
            
        print("Waiting for MFA code screen to appear...")
        # Verify page transitioned to the verification code screen
        WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.XPATH, "//input[@placeholder='MFA Code' or contains(@placeholder, 'Code') or contains(@placeholder, 'code')]"))
        )
        print("MFA code screen loaded successfully. Waiting 10 seconds before checking Gmail...")
        time.sleep(10)

        # Step 5: Switch to Gmail tab to retrieve the verification code
        driver.switch_to.window(gmail_handle)
        
        verification_code = None
        start_time = time.time()
        
        # Polling Gmail for up to 60 seconds
        while time.time() - start_time < 60:
            driver.get("https://mail.google.com/mail/u/0/#search/%22Pikkit+verification%22+is%3Astarred")
            time.sleep(5)
            
            # Check if we are redirected to a Google Account login page
            current_url = driver.current_url
            if "accounts.google.com" in current_url or "workspace.google.com" in current_url:
                print("\n" + "="*80)
                print("ERROR: Gmail is not logged in on the debug Chrome profile!")
                print("Please follow these steps to authenticate:")
                print("1. Open Chrome by running: bash open_chrome.sh")
                print("   (Or open_chrome2.sh depending on your profile preferences)")
                print("2. In the opened browser window, go to https://mail.google.com")
                print("3. Sign in to your Gmail account (wallstsports@gmail.com)")
                print("4. Keep the Chrome window open, and then run this script again.")
                print("="*80 + "\n")
                driver.close()
                gmail_handle = None
                driver.switch_to.window(original_handle)
                sys.exit(1)
            
            try:
                # Wait for email rows to appear and click the first one
                first_email = WebDriverWait(driver, 10).until(
                    EC.element_to_be_clickable((By.XPATH, "//tr[@role='row'][1]"))
                )
                first_email.click()
                time.sleep(3)
                
                body_text = driver.find_element(By.TAG_NAME, "body").text
                # Match: "Your Pikkit verification code is: <1159>"
                match = re.search(r'Your Pikkit verification code is:\s*<(\d{4})>', body_text)
                if not match:
                    match = re.search(r'Your Pikkit verification code is:\s*(\d{4})', body_text)
                
                if match:
                    verification_code = match.group(1)
                    print(f"Successfully retrieved MFA code: {verification_code}")
                    break
            except Exception as ex:
                print("Waiting for search results or email body to load...")
                time.sleep(3)
        
        # Switch back to Pikkit, keeping Gmail tab open for deletion later
        driver.switch_to.window(original_handle)

        if not verification_code:
            print("Error: Could not retrieve verification code from Gmail within 60 seconds.")
            sys.exit(1)

        # Step 6: Enter MFA code
        code_input = WebDriverWait(driver, 15).until(
            EC.presence_of_element_located((By.XPATH, "//input[@placeholder='MFA Code' or contains(@placeholder, 'Code') or contains(@placeholder, 'code') or @maxlength='4' or @maxlength='6']"))
        )
        code_input.send_keys(verification_code)
        
        # Submit MFA code
        submit_btn = driver.find_element(By.XPATH, "//button[@type='submit' or contains(., 'Submit') or contains(., 'Verify') or contains(., 'Continue')]")
        submit_btn.click()
        
        # Wait for redirection to events/dashboard
        print("MFA code submitted. Waiting for dashboard to load...")
        time.sleep(10)
        
        # Step 7: Scan storage for the new session token
        token = scan_for_session_id(driver)
        if token:
            print(f"Successfully retrieved new session token: {token}")
            update_session_id_in_env(token)
            
            # Switch back to Gmail to delete the message
            print("Successfully logged in. Deleting the Gmail verification message...")
            try:
                driver.switch_to.window(gmail_handle)
                delete_all_matching_emails(driver)
            except Exception as outer_ex:
                print(f"Warning: Could not perform Gmail actions: {outer_ex}")
            finally:
                try:
                    driver.close()
                    gmail_handle = None
                except Exception:
                    pass
                driver.switch_to.window(original_handle)
        else:
            print("Error: Could not find valid token in browser storage after login.")
            sys.exit(1)

    finally:
        if gmail_handle:
            try:
                if gmail_handle in driver.window_handles:
                    driver.switch_to.window(gmail_handle)
                    driver.close()
            except Exception:
                pass
            try:
                driver.switch_to.window(original_handle)
            except Exception:
                pass
        # Do not close the driver so that the user's active Chrome remains untouched
        print("Finished script execution.")

if __name__ == "__main__":
    main()
