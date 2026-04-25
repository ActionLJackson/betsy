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

# Switch to first window and navigate
#driver.switch_to.new_window(WindowType.TAB)
driver.get(target_url)

# Wait for page load (using sleep as per your original script)
time.sleep(30)

# FIX: Writing page source to file
# driver.page_source returns a STRING. 
# If you .encode('utf-8') it, it becomes BYTES.
# Therefore, you must open the file in 'wb' (write binary) mode.
with open(output_file, 'wb') as f:
    f.write(driver.page_source.encode('utf-8'))

#print(f"Successfully saved source to {output_file}")
