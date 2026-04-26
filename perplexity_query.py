#!/usr/bin/env python3
"""
perplexity_query.py — Submit a text prompt to Perplexity AI via Selenium.

Usage:
    python3 perplexity_query.py <OUTPUT_FILE> <PROMPT> [--deep-research] [--port PORT]

Arguments:
    OUTPUT_FILE      File to save the final page source to (e.g. perplexity_out.html)
    PROMPT           The query text to submit to Perplexity
    --deep-research  Optional flag: enables "Deep Research" mode before submitting
    --port PORT      Chrome remote-debugging port (default: 9222)

Assumes Chrome is already running with --remote-debugging-port=<PORT> and
is already logged into perplexity.ai (e.g. via test5.py / test_dk_gz_cookie.py).

The response text will be written to answer_<OUTPUT_FILE> in the same directory.
"""

import sys
import time
import os
import argparse

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
parser = argparse.ArgumentParser(
    description="Submit a prompt to Perplexity AI via Selenium."
)
parser.add_argument("output_file",   help="File to save page source to")
parser.add_argument("prompt",        help="Query text to submit")
parser.add_argument(
    "--deep-research",
    action="store_true",
    default=False,
    help="Enable Deep Research mode before submitting",
)
parser.add_argument(
    "--port",
    default="9222",
    help="Chrome remote-debugging port (default: 9222)",
)
args = parser.parse_args()

output_file    = args.output_file
prompt_text    = args.prompt
deep_research  = args.deep_research
port           = args.port

output_dir  = os.path.dirname(os.path.abspath(output_file))
base_name   = os.path.basename(output_file)
answer_file = os.path.join(output_dir, "answer_" + base_name)

# ---------------------------------------------------------------------------
# Connect to already-running Chrome via remote-debugging port
# ---------------------------------------------------------------------------
chrome_options = Options()
chrome_options.add_experimental_option("debuggerAddress", f"127.0.0.1:{port}")

try:
    driver = webdriver.Chrome(options=chrome_options)
except Exception as e:
    print(f"[perplexity_query] ERROR: Could not connect to Chrome on port {port}: {e}")
    print("  Make sure Chrome is running with --remote-debugging-port=" + port)
    sys.exit(1)

print(f"[perplexity_query] Connected to Chrome on port {port}")

# ---------------------------------------------------------------------------
# Navigate to Perplexity
# ---------------------------------------------------------------------------
PERPLEXITY_URL = "https://www.perplexity.ai/"
print(f"[perplexity_query] Navigating to {PERPLEXITY_URL} …")
driver.get(PERPLEXITY_URL)

wait = WebDriverWait(driver, 60)

# Wait for the main search textarea to be present
# Perplexity uses a <textarea> or a contenteditable div for its home search box.
# It has placeholder "Ask anything…" and sits inside a form.
TEXTAREA_SELECTORS = [
    (By.CSS_SELECTOR, 'textarea[placeholder]'),
    (By.CSS_SELECTOR, 'div[contenteditable="true"]'),
    (By.CSS_SELECTOR, 'textarea'),
]

print("[perplexity_query] Waiting for search box to appear …")
textarea = None
for selector in TEXTAREA_SELECTORS:
    try:
        textarea = wait.until(EC.element_to_be_clickable(selector))
        print(f"[perplexity_query] Found input via: {selector}")
        break
    except TimeoutException:
        continue

if textarea is None:
    print("[perplexity_query] ERROR: Could not find the search input box. Aborting.")
    sys.exit(1)

# Short pause after page load
time.sleep(2)

# ---------------------------------------------------------------------------
# Optional: Enable Deep Research mode
# ---------------------------------------------------------------------------
if deep_research:
    print("[perplexity_query] Attempting to enable Deep Research mode …")
    try:
        # Perplexity renders research mode as a button/toggle in the toolbar area.
        # Common selectors / text patterns (Perplexity updates its UI frequently,
        # so we try several approaches in sequence).
        dr_selectors = [
            # Toolbar button by aria-label
            'button[aria-label*="Deep Research"]',
            'button[aria-label*="deep research"]',
            # Any element whose visible text contains the phrase
        ]

        dr_btn = None
        for sel in dr_selectors:
            candidates = driver.find_elements(By.CSS_SELECTOR, sel)
            if candidates:
                dr_btn = candidates[0]
                print(f"[perplexity_query] Deep Research button found via: {sel}")
                break

        # Fallback: scan all buttons / clickable elements for matching text
        if dr_btn is None:
            for el in driver.find_elements(By.XPATH,
                    "//*[contains(translate(text(),'abcdefghijklmnopqrstuvwxyz',"
                    "'ABCDEFGHIJKLMNOPQRSTUVWXYZ'),'DEEP RESEARCH')]"):
                if el.is_displayed():
                    dr_btn = el
                    print("[perplexity_query] Deep Research element found via text scan.")
                    break

        if dr_btn:
            # Check if it's already active (aria-pressed, aria-selected, class-based)
            aria_pressed  = dr_btn.get_attribute("aria-pressed")  or ""
            aria_selected = dr_btn.get_attribute("aria-selected") or ""
            cls           = dr_btn.get_attribute("class")         or ""
            is_active = (
                aria_pressed.lower()  == "true"
                or aria_selected.lower() == "true"
                or any(c in cls for c in ("active", "selected", "checked", "on"))
            )

            if is_active:
                print("[perplexity_query] Deep Research is already active; no click needed.")
            else:
                driver.execute_script("arguments[0].scrollIntoView(true);", dr_btn)
                time.sleep(0.3)
                dr_btn.click()
                print("[perplexity_query] Deep Research mode enabled.")
                time.sleep(1)
        else:
            print("[perplexity_query] WARNING: Deep Research button not found. "
                  "The page UI may have changed. Proceeding without it.")

    except Exception as e:
        print(f"[perplexity_query] WARNING: Could not enable Deep Research: {e}")

# ---------------------------------------------------------------------------
# Type the prompt into the search box
# ---------------------------------------------------------------------------
print(f"[perplexity_query] Typing prompt: {prompt_text[:80]}"
      f"{'…' if len(prompt_text) > 80 else ''}")

# Re-locate in case the click moved focus
textarea = driver.find_element(*TEXTAREA_SELECTORS[0]) if TEXTAREA_SELECTORS else textarea
try:
    textarea.click()
except Exception:
    pass

time.sleep(0.3)

# Clear any pre-existing text
textarea.send_keys(Keys.CONTROL, "a")
textarea.send_keys(Keys.DELETE)
time.sleep(0.2)

textarea.send_keys(prompt_text)
time.sleep(0.5)

# ---------------------------------------------------------------------------
# Submit the prompt
# Perplexity submits on Enter from the textarea.
# ---------------------------------------------------------------------------
print("[perplexity_query] Submitting prompt …")
textarea.send_keys(Keys.RETURN)

# ---------------------------------------------------------------------------
# Wait for the response to appear and finish streaming
# ---------------------------------------------------------------------------
print("[perplexity_query] Waiting for response to start …")

# Perplexity renders answers inside elements with class names like
# "prose", or inside a specific result container.
# We wait for any substantial text block to appear.
RESPONSE_SELECTORS = [
    (By.CSS_SELECTOR, '.prose'),
    (By.CSS_SELECTOR, '[class*="answer"]'),
    (By.CSS_SELECTOR, '[class*="result"]'),
    (By.CSS_SELECTOR, 'div[data-testid="answer"]'),
]

response_started = False
for sel in RESPONSE_SELECTORS:
    try:
        wait.until(EC.presence_of_element_located(sel))
        print(f"[perplexity_query] Response container found via: {sel}")
        response_started = True
        break
    except TimeoutException:
        continue

if not response_started:
    print("[perplexity_query] WARNING: Could not detect response container; "
          "waiting 30s as fallback …")
    time.sleep(30)

# Poll until the "Stop" button disappears (streaming finished)
# Perplexity shows a stop/cancel button while generating.
STOP_SELECTORS = [
    'button[aria-label*="Stop"]',
    'button[aria-label*="stop"]',
    'button[aria-label*="Cancel"]',
]
max_wait    = 300   # 5 minutes
poll_int    = 2
elapsed     = 0

print("[perplexity_query] Waiting for response to finish streaming …")
while elapsed < max_wait:
    stop_found = False
    for sel in STOP_SELECTORS:
        if driver.find_elements(By.CSS_SELECTOR, sel):
            stop_found = True
            break
    if not stop_found:
        break
    time.sleep(poll_int)
    elapsed += poll_int

if elapsed >= max_wait:
    print("[perplexity_query] WARNING: Timed out waiting for response to finish.")
else:
    print(f"[perplexity_query] Response complete after ~{elapsed}s.")

# Give the DOM a moment to settle
time.sleep(3)

# ---------------------------------------------------------------------------
# Extract the response text
# ---------------------------------------------------------------------------
response_text = ""

# Try progressively broader selectors
extract_selectors = [
    '.prose',
    '[class*="answer"]',
    '[class*="result"]',
    'div[data-testid="answer"]',
    'main',          # broad fallback
]

for sel in extract_selectors:
    els = driver.find_elements(By.CSS_SELECTOR, sel)
    parts = []
    for el in els:
        text = (el.get_attribute("innerText") or el.text or "").strip()
        if text:
            parts.append(text)
    if parts:
        response_text = "\n\n".join(parts)
        print(f"[perplexity_query] Extracted {len(response_text)} chars via '{sel}'")
        break

if not response_text:
    print("[perplexity_query] WARNING: No response text captured.")

# ---------------------------------------------------------------------------
# Write the answer file
# ---------------------------------------------------------------------------
with open(answer_file, "w", encoding="utf-8") as f:
    f.write(response_text)
print(f"[perplexity_query] Answer written to: {answer_file}")

# ---------------------------------------------------------------------------
# Save the full page source (like test5.py / test_dk_gz_cookie.py)
# ---------------------------------------------------------------------------
with open(output_file, "wb") as f:
    f.write(driver.page_source.encode("utf-8"))
print(f"[perplexity_query] Page source saved to: {output_file}")
