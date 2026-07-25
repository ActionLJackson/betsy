#!/usr/bin/env python3
import sys
import time
import os
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service as ChromeService
#from webdriver_manager.chrome import ChromeDriverManager
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
#from selenium.webdriver.common.by import By
#from selenium.webdriver.common.window_type import WindowType

# Opens a new TAB and switches to it automatically

# Initialize Chrome Options
chrome_options = Options()
#chrome_options.add_argument("--auto-open-devtools-for-tabs")
port = sys.argv[3] if len(sys.argv) > 3 else "9222"
chrome_options.add_experimental_option("debuggerAddress", "127.0.0.1:" + port)

# Setup Driver
# Note: Ensure Chrome is already running with --remote-debugging-port=9222
#service = ChromeService(ChromeDriverManager().install())
driver = webdriver.Chrome(options=chrome_options)

# Check for required arguments
if len(sys.argv) < 3:
    print("Usage: python3 script.py <URL> <OUTPUT_FILE>")
    sys.exit(1)

target_url = sys.argv[1]
output_file = sys.argv[2]
sleep_time = sys.argv[4] if len(sys.argv) > 3 else 5

# Capture initial window handle
original_window = driver.current_window_handle

# Open a new tab and switch to it for isolation
print("[test5] Opening a new tab for isolation...")
driver.switch_to.new_window('tab')

try:
    # Switch to new window and navigate
    print(f"[test5] Navigating to: {target_url}")
    driver.get(target_url)

    # Wait for page load (using sleep as per your original script)
    time.sleep(sleep_time)

    # FIX: Writing page source to file
    # driver.page_source returns a STRING. 
    # If you .encode('utf-8') it, it becomes BYTES.
    # Therefore, you must open the file in 'wb' (write binary) mode.
    with open(output_file, 'wb') as f:
        f.write(driver.page_source.encode('utf-8'))
finally:
    try:
        print("[test5] Closing isolation tab...")
        driver.close()
        # Switch back to the original handle if it still exists
        if original_window in driver.window_handles:
            driver.switch_to.window(original_window)
    except Exception as e:
        print(f"[test5] Error during cleanup: {e}")

#print(f"Successfully saved source to {output_file}")
