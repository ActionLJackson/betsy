#!/usr/bin/env python3
"""
test7.py — Selenium driver for Chrome's AI Mode (gemini.html / contextual-tasks-app).

Usage:
  python3 test7.py <OUTPUT_FILE> <PROMPT> [<DEBUG_PORT>] [--drive-file <filename>]

  <OUTPUT_FILE>    File to save the full page source to.
  <PROMPT>         Text to submit to the Gemini prompt box.
  <DEBUG_PORT>     Chrome remote-debugging port (default: 9222).
  --drive-file     Name of a file already in Google Drive to attach before
                   submitting the prompt (optional; can be repeated).

Differences from test6.py:
  - Targets the Chrome AI Mode page (gemini.html / contextual-tasks-app custom
    element) that is already open in the connected Chrome instance, rather than
    navigating to a Google Search Gemini URL.
  - Selects the "Pro" model (Gemini 2.5 Pro / 1.5 Pro) instead of "Thinking".
  - Skips the "Personal Intelligence" toggle (not present on this page).
  - Optionally attaches one or more Google Drive files via the "Add from Drive"
    button before submitting the prompt.

The Gemini response is written to answer_<basename of OUTPUT_FILE> in the same
directory as OUTPUT_FILE.
"""

import sys
import time
import os
import glob
import argparse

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
parser = argparse.ArgumentParser(
    description="Submit a prompt to Chrome's AI Mode (gemini.html) via Selenium"
)
parser.add_argument("output_file", help="File to save page source")
parser.add_argument("prompt",      help="Prompt text to submit")
parser.add_argument("debug_port",  nargs="?", default="9222",
                    help="Chrome remote-debugging port (default: 9222)")
parser.add_argument("--drive-file", dest="drive_files", action="append",
                    default=[],
                    help="Drive filename to attach (can be repeated); "
                         "defaults to all *.md files in todays_splits/")
args = parser.parse_args()

output_file  = args.output_file
prompt_text  = args.prompt
port         = args.debug_port
drive_files  = args.drive_files

# Default: attach every *.md in todays_splits/ if nothing was explicitly passed
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if not drive_files:
    drive_files = [
        os.path.basename(p)
        for p in sorted(glob.glob(os.path.join(SCRIPT_DIR, "todays_splits", "*.md")))
    ]
    if drive_files:
        print(f"[test7] Auto-attaching {len(drive_files)} splits file(s): {drive_files}")
    else:
        print("[test7] No *.md files found in todays_splits/; skipping Drive attachment.")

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
wait   = WebDriverWait(driver, 60)

# ---------------------------------------------------------------------------
# Find (or navigate to) the AI Mode tab.
# The page is a Chrome internal page whose URL typically contains
# "ai-mode", "gemini", or whose title contains "AI Mode".
# We switch to it if already open; otherwise we navigate in the current tab.
# ---------------------------------------------------------------------------
GEMINI_HTML_KEYWORDS = ("ai-mode", "gemini", "AI Mode", "contextual-tasks")

def find_ai_mode_tab():
    """Switch to the AI Mode tab if it exists; return True if found."""
    for handle in driver.window_handles:
        driver.switch_to.window(handle)
        url   = driver.current_url.lower()
        title = driver.title.lower()
        if any(kw.lower() in url or kw.lower() in title
               for kw in GEMINI_HTML_KEYWORDS):
            print(f"[test7] Switched to AI Mode tab: {driver.current_url}")
            return True
    return False

if not find_ai_mode_tab():
    # Fall back: open the file directly — Chrome will load the built-in page
    ai_mode_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "gemini.html")
    driver.get(f"file://{ai_mode_path}")
    print(f"[test7] Navigated to: file://{ai_mode_path}")
    time.sleep(5)

# Give the page a moment to fully render its custom elements
time.sleep(3)

# ---------------------------------------------------------------------------
# Step 1: Select the "Pro" model.
# The model-switcher button lives inside the prompt area and shows the current
# model.  We click it, then find the "Pro" option in the resulting menu.
# ---------------------------------------------------------------------------
print("[test7] Selecting 'Pro' model …")
try:
    model_btn = None

    # Try known selectors first
    for sel in [
        'bard-mode-switcher button',
        'button[data-test-id="model-selector"]',
        '.model-selector-button',
        '[aria-label*="model" i]',
        '[aria-label*="Model" i]',
    ]:
        candidates = driver.find_elements(By.CSS_SELECTOR, sel)
        if candidates:
            model_btn = candidates[0]
            break

    # Generic fallback: any visible button whose text mentions a known model
    if model_btn is None:
        for btn in driver.find_elements(By.TAG_NAME, "button"):
            txt = (btn.get_attribute("innerText") or btn.text or "").strip()
            if any(kw in txt for kw in ["Flash", "Pro", "Fast", "Thinking",
                                         "2.0", "2.5", "1.5"]):
                if btn.is_displayed():
                    model_btn = btn
                    break

    if model_btn:
        driver.execute_script("arguments[0].scrollIntoView(true);", model_btn)
        time.sleep(0.3)
        model_btn.click()
        time.sleep(1)

        # Hunt for a "Pro" option in the open dropdown.
        # Prefer "2.5 Pro" > "1.5 Pro" > plain "Pro".
        pro_option = None
        menu_items = driver.find_elements(
            By.XPATH,
            "//*[contains(translate(normalize-space(text()),'pro','PRO'),'PRO')]"
        )
        # Prioritise items that also contain "2.5"
        for el in menu_items:
            if el.is_displayed():
                txt = (el.get_attribute("innerText") or el.text or "").strip()
                if "2.5" in txt and "pro" in txt.lower():
                    pro_option = el
                    break
        if pro_option is None:
            for el in menu_items:
                if el.is_displayed():
                    pro_option = el
                    break

        if pro_option:
            pro_option.click()
            print(f"[test7] 'Pro' model selected.")
            time.sleep(1)
        else:
            driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)
            print("[test7] WARNING: 'Pro' option not found in model dropdown; skipping.")
    else:
        print("[test7] WARNING: Model selector button not found; skipping.")

except Exception as e:
    print(f"[test7] WARNING: Could not select Pro model: {e}")

# ---------------------------------------------------------------------------
# Step 2: Attach Drive files (if requested).
# The AI Mode page has an "Add from Drive" button (paperclip / Drive icon).
# Clicking it opens a Google Drive picker.  We search for each requested
# filename, click it, then confirm.
# ---------------------------------------------------------------------------
for drive_filename in drive_files:
    print(f"[test7] Attaching Drive file: {drive_filename} …")
    try:
        # Find the Drive / attachment button
        attach_btn = None
        for sel in [
            'button[aria-label*="Drive" i]',
            'button[aria-label*="drive" i]',
            'button[aria-label*="attach" i]',
            'button[aria-label*="Add from" i]',
            '[data-test-id="drive-button"]',
        ]:
            candidates = driver.find_elements(By.CSS_SELECTOR, sel)
            if candidates:
                attach_btn = candidates[0]
                break

        if attach_btn is None:
            # Scan buttons for Drive-related text
            for btn in driver.find_elements(By.TAG_NAME, "button"):
                lbl = btn.get_attribute("aria-label") or ""
                txt = (btn.get_attribute("innerText") or btn.text or "").strip()
                if any(kw in lbl or kw in txt
                       for kw in ["Drive", "drive", "Attach", "attach"]):
                    if btn.is_displayed():
                        attach_btn = btn
                        break

        if attach_btn is None:
            print(f"[test7] WARNING: Drive attach button not found; skipping '{drive_filename}'.")
            continue

        attach_btn.click()
        time.sleep(2)

        # The Drive picker opens — it may be in an iframe.
        # Try to find and switch to the picker iframe.
        picker_frame = None
        for frame in driver.find_elements(By.TAG_NAME, "iframe"):
            src = frame.get_attribute("src") or ""
            if "picker" in src or "drive" in src.lower():
                picker_frame = frame
                break

        if picker_frame:
            driver.switch_to.frame(picker_frame)
            time.sleep(1)

        # Type the filename into the Drive picker search box
        search_inputs = driver.find_elements(By.CSS_SELECTOR,
            'input[type="search"], input[aria-label*="search" i], '
            'input[placeholder*="search" i]')
        if search_inputs:
            search_inputs[0].clear()
            search_inputs[0].send_keys(drive_filename)
            time.sleep(2)

        # Click the matching file result
        file_item = None
        for el in driver.find_elements(
                By.XPATH, f"//*[contains(text(), '{drive_filename}')]"):
            if el.is_displayed():
                file_item = el
                break

        if file_item:
            file_item.click()
            time.sleep(0.5)
            # Look for an "Insert" / "Select" / "Open" confirm button
            for btn_lbl in ["Insert", "Select", "Open", "Add"]:
                confirm_btns = driver.find_elements(
                    By.XPATH,
                    f"//button[contains(normalize-space(text()),'{btn_lbl}')]"
                )
                for cb in confirm_btns:
                    if cb.is_displayed():
                        cb.click()
                        print(f"[test7] Drive file '{drive_filename}' attached.")
                        break
                else:
                    continue
                break
            else:
                print(f"[test7] WARNING: Could not find confirm button for '{drive_filename}'.")
        else:
            print(f"[test7] WARNING: File '{drive_filename}' not found in picker.")
            driver.find_element(By.TAG_NAME, "body").send_keys(Keys.ESCAPE)

        # Switch back to main frame if we entered an iframe
        if picker_frame:
            driver.switch_to.default_content()

        time.sleep(1)

    except Exception as e:
        print(f"[test7] WARNING: Drive attach failed for '{drive_filename}': {e}")
        try:
            driver.switch_to.default_content()
        except Exception:
            pass

# ---------------------------------------------------------------------------
# Step 3: Locate the prompt text box and type the prompt.
# The AI Mode page uses the same Quill editor as Gemini.google.com.
# ---------------------------------------------------------------------------
print("[test7] Waiting for Gemini prompt box …")

TEXTBOX_SELECTORS = [
    'div.ql-editor[contenteditable="true"][aria-label="Enter a prompt for Gemini"]',
    'div.ql-editor[contenteditable="true"]',
    '[contenteditable="true"][aria-label*="prompt" i]',
    '[contenteditable="true"][aria-label*="Gemini" i]',
    '[contenteditable="true"]',
]

textbox = None
for sel in TEXTBOX_SELECTORS:
    try:
        textbox = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, sel)))
        break
    except Exception:
        continue

if textbox is None:
    print("[test7] ERROR: Could not locate prompt text box.")
    sys.exit(1)

textbox.click()
time.sleep(0.5)
textbox.send_keys(Keys.CONTROL, "a")
textbox.send_keys(Keys.DELETE)
time.sleep(0.3)
textbox.send_keys(prompt_text)
print(f"[test7] Typed prompt: {prompt_text[:80]}{'…' if len(prompt_text) > 80 else ''}")

# ---------------------------------------------------------------------------
# Step 4: Submit the prompt.
# ---------------------------------------------------------------------------
textbox.send_keys(Keys.RETURN)
print("[test7] Submitted prompt, waiting for response …")

# ---------------------------------------------------------------------------
# Step 5: Wait for the response to complete.
# Same strategy as test6: wait for model-response to appear, then poll until
# the "Stop response" button disappears.
# ---------------------------------------------------------------------------
RESPONSE_SELECTOR = (By.CSS_SELECTOR, "model-response")
wait.until(EC.presence_of_element_located(RESPONSE_SELECTOR))
print("[test7] Response started …")

max_wait     = 300
poll_interval = 2
elapsed      = 0
while elapsed < max_wait:
    stop_buttons = driver.find_elements(By.CSS_SELECTOR,
        'button[aria-label="Stop response"]')
    if not stop_buttons:
        break
    time.sleep(poll_interval)
    elapsed += poll_interval

if elapsed >= max_wait:
    print("[test7] WARNING: Timed out waiting for response to finish.")
else:
    print(f"[test7] Response complete after ~{elapsed}s.")

time.sleep(2)

# ---------------------------------------------------------------------------
# Step 6: Extract response text.
# ---------------------------------------------------------------------------
response_elements = driver.find_elements(By.CSS_SELECTOR, "model-response")
response_parts    = []
for el in response_elements:
    text = el.get_attribute("innerText") or el.text
    if text:
        response_parts.append(text.strip())

response_text = "\n\n".join(response_parts)

if not response_text:
    md_elements   = driver.find_elements(By.CSS_SELECTOR,
        "message-content .markdown-main-panel")
    response_text = "\n\n".join(
        (el.get_attribute("innerText") or el.text).strip()
        for el in md_elements
    )

print(f"[test7] Captured {len(response_text)} characters of response.")

# ---------------------------------------------------------------------------
# Step 7: Write output files.
# ---------------------------------------------------------------------------
with open(answer_file, "w", encoding="utf-8") as f:
    f.write(response_text)
print(f"[test7] Answer written to: {answer_file}")

with open(output_file, "wb") as f:
    f.write(driver.page_source.encode("utf-8"))
print(f"[test7] Page source saved to: {output_file}")
