import pickle
import time
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.chrome.service import Service as ChromeService
from webdriver_manager.chrome import ChromeDriverManager

import os
chrome_options = Options()
import sys
# chrome_options.add_argument('--no-sandbox')
# chrome_options.add_argument('--window-size=1420,1080')
# #chrome_options.add_argument('--headless')
# chrome_options.add_argument('--disable-gpu')
# #chrome_options.add_argument("--headless")
# #chrome_options.add_argument("--window-size=1920x1080")
# chrome_options.add_argument("--user-data-dir=selenium") 
# chrome_options.add_argument("--disable-dev-shm-usage")  # This can help in Docker environments
# chrome_options.add_argument('--remote-debugging-pipe')
chrome_options.add_argument("--auto-open-devtools-for-tabs")
chrome_options.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
driver = webdriver.Chrome(chrome_options=chrome_options,sservice=ChromeService(ChromeDriverManager().install()))
driver.switch_to.window(driver.window_handles[0])
driver.get(sys.argv[1])
#clickable = '//span[@class="pggc-games-bar-date"]'
#WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable)))
time.sleep(30)
#clickable = '//span[text()="TOTAL"]'
#WebDriverWait(driver, 10).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()
with open(sys.argv[2], 'w') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()
