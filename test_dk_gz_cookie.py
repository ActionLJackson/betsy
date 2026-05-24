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

# Initialize Driver
service = ChromeService(ChromeDriverManager().install())
driver = webdriver.Chrome(options=chrome_options, service=service)

# Ensure command line arguments exist
if len(sys.argv) < 3:
    print("Usage: python script.py <url> <output_gz_file>")
    sys.exit(1)

driver.get(sys.argv[1])
output_file = sys.argv[2]
if os.path.dirname(output_file):
    os.makedirs(os.path.dirname(output_file), exist_ok=True)

# Open URL in a new tab
#driver.switch_to.new_window(WindowType.TAB)

time.sleep(5)

# Writing to Gzip
# We use 'wb' (write binary) because driver.page_source.encode('utf-8') returns bytes
with gzip.open(output_file + ".html.gz", 'wb') as f:
    f.write(driver.page_source.encode('utf-8'))

with open(output_file + ".html", 'wb') as f:
    f.write(driver.page_source.encode('utf-8'))

#print(f"Page source saved to {output_file}")
# No need for f.close() when using the 'with' statement
