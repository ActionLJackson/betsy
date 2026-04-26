#!/usr/bin/env python3
"""
test6.py — Gemini web UI automation via Selenium (gemini/ folder copy)
Usage:
  python3 test6.py <URL> <OUTPUT_FILE> <PROMPT> [<DEBUG_PORT>] [<DRIVE_FILES>]

  <URL>          Gemini URL to navigate to (e.g. https://www.google.com/search?sourceid=chrome&udm=50&aep=42)
  <OUTPUT_FILE>  File to save the page source to
  <PROMPT>       Text to enter into the Gemini prompt box and submit
  <DEBUG_PORT>   Chrome remote-debugging port (default: 9222)
  <DRIVE_FILES>  Comma-separated list of Google Drive file names to attach
                 before submitting (e.g. "pregame_ml.md,dk.all.md,circa.all.md")
                 These files must already exist in your Google Drive.

The Gemini response will be written to answer_<basename of OUTPUT_FILE>,
placed in the same directory as OUTPUT_FILE.
"""

import sys
import time
import os

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.service import Service as ChromeService
from webdriver_manager.chrome import ChromeDriverManager

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
if len(sys.argv) < 4:
    print("Usage: python3 test6.py <URL> <OUTPUT_FILE> <PROMPT> [<DEBUG_PORT>] [<DRIVE_FILES>]")
    sys.exit(1)

target_url   = sys.argv[1]
output_file  = sys.argv[2]
prompt_text  = sys.argv[3]
port         = sys.argv[4] if len(sys.argv) > 4 else "9222"
drive_files  = [f.strip() for f in sys.argv[5].split(",")] if len(sys.argv) > 5 and sys.argv[5].strip() else []

# Build the answer output path: same dir as output_file, prefixed with "answer_"
output_dir   = os.path.dirname(os.path.abspath(output_file))
base_name    = os.path.basename(output_file)
answer_file  = os.path.join(output_dir, "answer_" + base_name)

# ---------------------------------------------------------------------------
# Connect to already-running Chrome via remote-debugging port
# ---------------------------------------------------------------------------
chrome_options = Options()
chrome_options.add_experimental_option("debuggerAddress", "127.0.0.1:" + port)
service = ChromeService(ChromeDriverManager().install())
driver = webdriver.Chrome(options=chrome_options, service=service)


# ---------------------------------------------------------------------------
# Navigate to the Gemini URL
# ---------------------------------------------------------------------------
driver.get(target_url)

# Give the page a moment to settle
time.sleep(5)

# ---------------------------------------------------------------------------
# Locate the Gemini prompt text box
# ---------------------------------------------------------------------------
wait = WebDriverWait(driver, 60)

TEXTBOX_SELECTOR = (
    By.CSS_SELECTOR,
    'div.ql-editor[contenteditable="true"][aria-label="Enter a prompt for Gemini"]'
)

# ---------------------------------------------------------------------------
# Step 1: Select the "Thinking" model from the Fast / Thinking / Pro dropdown.
# ---------------------------------------------------------------------------
print("[test6] Selecting 'Thinking' model …")
try:
    model_btn_selectors = [
        'bard-mode-switcher button',
        'button[data-test-id="model-selector"]',
        '.model-selector-button',
    ]

    model_btn = None
    for sel in model_btn_selectors:
        candidates = driver.find_elements(By.CSS_SELECTOR, sel)
        if candidates:
            model_btn = candidates[0]
            break

    if model_btn is None:
        for btn in driver.find_elements(By.TAG_NAME, "button"):
            txt = (btn.get_attribute("innerText") or btn.text or "").strip()
            if any(kw in txt for kw in ["Flash", "Pro", "Fast", "Thinking", "2.0", "2.5"]):
                model_btn = btn
                break

    if model_btn:
        driver.execute_script("arguments[0].scrollIntoView(true);", model_btn)
        time.sleep(0.3)
        model_btn.click()
        time.sleep(1)

        thinking_option = None
        for el in driver.find_elements(By.XPATH,
                "//*[contains(translate(text(),'thinking','THINKING'),'THINKING')]"):
            if el.is_displayed():
                thinking_option = el
                break

        if thinking_option:
            thinking_option.click()
            print("[test6] 'Thinking' model selected.")
            time.sleep(1)
        else:
            driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
            print("[test6] WARNING: 'Thinking' option not found in dropdown; skipping.")
    else:
        print("[test6] WARNING: Model selector button not found; skipping.")

except Exception as e:
    print(f"[test6] WARNING: Could not select Thinking model: {e}")

# ---------------------------------------------------------------------------
# Step 2: Disable "Personal Intelligence" tool if active.
# ---------------------------------------------------------------------------
print("[test6] Disabling 'Personal Intelligence' tool …")
try:
    tools_btn_selectors = [
        'button[aria-label="Tools"]',
        'button[data-test-id="tools-button"]',
        '.tools-button',
    ]

    tools_btn = None
    for sel in tools_btn_selectors:
        candidates = driver.find_elements(By.CSS_SELECTOR, sel)
        if candidates:
            tools_btn = candidates[0]
            break

    if tools_btn is None:
        for btn in driver.find_elements(By.TAG_NAME, "button"):
            lbl = btn.get_attribute("aria-label") or ""
            txt = (btn.get_attribute("innerText") or btn.text or "").strip()
            if "Tools" in lbl or "Tools" in txt:
                tools_btn = btn
                break

    if tools_btn:
        driver.execute_script("arguments[0].scrollIntoView(true);", tools_btn)
        time.sleep(0.3)
        tools_btn.click()
        time.sleep(1)

        pi_element = None
        for el in driver.find_elements(By.XPATH,
                "//*[contains(text(),'Personal Intelligence')]"):
            if el.is_displayed():
                pi_element = el
                break

        if pi_element:
            clickable = pi_element
            for _ in range(5):
                role = clickable.get_attribute("role") or ""
                tag  = clickable.tag_name
                if role in ("checkbox", "switch", "option", "menuitem") or \
                        tag in ("mat-checkbox", "mat-slide-toggle", "button"):
                    break
                parent = driver.execute_script(
                    "return arguments[0].parentElement;", clickable)
                if parent:
                    clickable = parent
                else:
                    break

            aria_checked = clickable.get_attribute("aria-checked") or ""
            cls          = clickable.get_attribute("class") or ""
            is_checked   = aria_checked.lower() == "true" or \
                           any(c in cls for c in ("checked", "active", "selected", "on"))

            if is_checked:
                clickable.click()
                print("[test6] 'Personal Intelligence' unchecked.")
                time.sleep(0.5)
            else:
                print("[test6] 'Personal Intelligence' was already off; no action needed.")

            driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
            time.sleep(0.5)
        else:
            driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
            print("[test6] WARNING: 'Personal Intelligence' option not found in Tools panel.")
    else:
        print("[test6] WARNING: Tools button not found; skipping Personal Intelligence toggle.")

except Exception as e:
    print(f"[test6] WARNING: Could not toggle Personal Intelligence: {e}")

# ---------------------------------------------------------------------------
# Step 3: Attach Google Drive files (if requested)
# ---------------------------------------------------------------------------
def attach_drive_file(driver, wait, file_name):
    """
    Click the '+' / attachment button, choose 'Add from Drive',
    wait for the Google Drive picker popup, search for file_name,
    select it, and confirm.
    """
    print(f"[test6] Attaching Drive file: {file_name} …")
    try:
        # --- Find and click the '+' / attachment menu button ---
        attach_btn = None
        attach_selectors = [
            'button[aria-label="Add files and more"]',
            'button[aria-label="More input tools"]',
            'button[data-test-id="attach-button"]',
            'button[aria-label*="attach" i]',
            'button[aria-label*="Add" i]',
        ]
        for sel in attach_selectors:
            candidates = driver.find_elements(By.CSS_SELECTOR, sel)
            if candidates:
                attach_btn = candidates[0]
                break

        # Fallback: look for a button with a "+" or paperclip icon text
        if attach_btn is None:
            for btn in driver.find_elements(By.TAG_NAME, "button"):
                lbl = (btn.get_attribute("aria-label") or "").lower()
                if "attach" in lbl or "add file" in lbl or "more input" in lbl:
                    attach_btn = btn
                    break

        if attach_btn is None:
            print(f"[test6] WARNING: Could not find attachment button; skipping {file_name}.")
            return

        driver.execute_script("arguments[0].scrollIntoView(true);", attach_btn)
        time.sleep(0.3)
        attach_btn.click()
        time.sleep(1.5)

        # --- Find and click the "Add from Drive" menu item ---
        drive_option = None
        for el in driver.find_elements(By.XPATH,
                "//*[contains(text(),'Add from Drive') or contains(text(),'Google Drive')]"):
            if el.is_displayed():
                drive_option = el
                break

        if drive_option is None:
            # Try by aria-label too
            for el in driver.find_elements(By.CSS_SELECTOR, '[aria-label*="Drive" i]'):
                if el.is_displayed():
                    drive_option = el
                    break

        if drive_option is None:
            driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
            print(f"[test6] WARNING: 'Add from Drive' option not found; skipping {file_name}.")
            return

        drive_option.click()
        time.sleep(3)  # Drive picker takes a moment to load

        # --- Switch to the Drive picker popup window ---
        main_window = driver.current_window_handle
        picker_window = None
        for handle in driver.window_handles:
            if handle != main_window:
                picker_window = handle
                break

        if picker_window:
            driver.switch_to.window(picker_window)
            print(f"[test6] Switched to Drive picker popup window.")
        else:
            # It may be an iframe instead of a popup
            print(f"[test6] No popup window found; trying iframe …")

        time.sleep(2)

        # --- Search for the file by name ---
        # The Drive picker has a search box
        search_box = None
        search_selectors = [
            'input[aria-label*="Search" i]',
            'input[placeholder*="Search" i]',
            'input[type="text"]',
        ]
        for sel in search_selectors:
            candidates = driver.find_elements(By.CSS_SELECTOR, sel)
            if candidates and candidates[0].is_displayed():
                search_box = candidates[0]
                break

        if search_box:
            search_box.click()
            time.sleep(0.3)
            search_box.send_keys(file_name)
            search_box.send_keys(Keys.RETURN)
            time.sleep(3)  # wait for search results
        else:
            print(f"[test6] WARNING: Drive picker search box not found; trying to browse.")

        # --- Click the file matching file_name ---
        file_item = None
        # Try to find a row/item whose text contains the file name (without extension for flexibility)
        name_stem = file_name.replace(".md", "").replace(".txt", "")
        for el in driver.find_elements(By.XPATH,
                f"//*[contains(text(),'{file_name}') or contains(text(),'{name_stem}')]"):
            if el.is_displayed():
                file_item = el
                break

        if file_item:
            file_item.click()
            print(f"[test6] Selected file: {file_name}")
            time.sleep(0.5)
        else:
            print(f"[test6] WARNING: File '{file_name}' not found in Drive picker.")
            # Close picker and return to main window
            if picker_window:
                driver.close()
                driver.switch_to.window(main_window)
            return

        # --- Click the "Select" / "Insert" / "Open" confirm button ---
        confirm_btn = None
        confirm_labels = ["Select", "Insert", "Open", "Add"]
        for label in confirm_labels:
            for el in driver.find_elements(By.XPATH,
                    f"//button[normalize-space(text())='{label}' or @aria-label='{label}']"):
                if el.is_displayed():
                    confirm_btn = el
                    break
            if confirm_btn:
                break

        if confirm_btn:
            confirm_btn.click()
            print(f"[test6] Confirmed Drive file selection: {file_name}")
        else:
            print(f"[test6] WARNING: Confirm button not found in Drive picker.")

        time.sleep(1)

        # --- Switch back to main window if we were in a popup ---
        if picker_window:
            # picker window closes after selection
            remaining = driver.window_handles
            if main_window in remaining:
                driver.switch_to.window(main_window)
        
        time.sleep(1.5)  # let the attachment chip appear in the UI

    except Exception as e:
        print(f"[test6] WARNING: Error attaching Drive file '{file_name}': {e}")
        # Attempt to recover back to main window
        try:
            driver.switch_to.window(driver.window_handles[0])
        except Exception:
            pass


if drive_files:
    print(f"[test6] Attaching {len(drive_files)} Drive file(s): {drive_files}")
    for fname in drive_files:
        attach_drive_file(driver, wait, fname)
    print("[test6] All Drive files attached.")
else:
    print("[test6] No Drive files to attach.")

# ---------------------------------------------------------------------------
# Step 4: Locate and interact with the prompt text box
# ---------------------------------------------------------------------------
print("[test6] Waiting for Gemini prompt box …")
textbox = wait.until(EC.element_to_be_clickable(TEXTBOX_SELECTOR))

# Click to focus, clear any stale content, then type the prompt
textbox.click()
time.sleep(0.5)

# Select-all + delete to clear the placeholder (the box starts with <p><br></p>)
textbox.send_keys(Keys.CONTROL, "a")
textbox.send_keys(Keys.DELETE)
time.sleep(0.3)

textbox.send_keys(prompt_text)
print(f"[test6] Typed prompt: {prompt_text[:80]}{'…' if len(prompt_text) > 80 else ''}")

# ---------------------------------------------------------------------------
# Submit — send Enter (Gemini submits on plain Enter)
# ---------------------------------------------------------------------------
textbox.send_keys(Keys.RETURN)
print("[test6] Submitted prompt, waiting for response …")

# ---------------------------------------------------------------------------
# Wait for a response to appear then finish generating
# ---------------------------------------------------------------------------
RESPONSE_SELECTOR = (By.CSS_SELECTOR, "model-response")
wait.until(EC.presence_of_element_located(RESPONSE_SELECTOR))
print("[test6] Response started …")

max_wait = 300
poll_interval = 2
elapsed = 0
while elapsed < max_wait:
    stop_buttons = driver.find_elements(By.CSS_SELECTOR,
        'button[aria-label="Stop response"]')
    if not stop_buttons:
        break
    time.sleep(poll_interval)
    elapsed += poll_interval

if elapsed >= max_wait:
    print("[test6] WARNING: Timed out waiting for response to finish.")
else:
    print(f"[test6] Response complete after ~{elapsed}s.")

# Give the DOM one more moment to settle
time.sleep(2)

# ---------------------------------------------------------------------------
# Extract response text
# ---------------------------------------------------------------------------
response_elements = driver.find_elements(By.CSS_SELECTOR, "model-response")
response_parts = []
for el in response_elements:
    text = el.get_attribute("innerText") or el.text
    if text:
        response_parts.append(text.strip())

response_text = "\n\n".join(response_parts)

if not response_text:
    md_elements = driver.find_elements(By.CSS_SELECTOR,
        "message-content .markdown-main-panel")
    response_text = "\n\n".join(
        (el.get_attribute("innerText") or el.text).strip()
        for el in md_elements
    )

print(f"[test6] Captured {len(response_text)} characters of response.")

# ---------------------------------------------------------------------------
# Write the answer file
# ---------------------------------------------------------------------------
with open(answer_file, "w", encoding="utf-8") as f:
    f.write(response_text)

print(f"[test6] Answer written to: {answer_file}")

# ---------------------------------------------------------------------------
# Also save the full page source
# ---------------------------------------------------------------------------
with open(output_file, "wb") as f:
    f.write(driver.page_source.encode("utf-8"))

print(f"[test6] Page source saved to: {output_file}")
