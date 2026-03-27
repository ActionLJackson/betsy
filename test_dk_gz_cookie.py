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
import sys
import gzip
chrome_options = Options()
# chrome_options.add_argument('--no-sandbox')
# chrome_options.add_argument('--window-size=1420,1080')
# #chrome_options.add_argument('--headless')
# chrome_options.add_argument('--disable-gpu')
# chrome_options.add_argument('--disable-dev-shm-usage') 
# #chrome_options.add_argument("--headless")
# #chrome_options.add_argument("--window-size=1920x1080")
#chrome_options.add_argument("user-data-dir=selenium") 
chrome_options.add_argument("--auto-open-devtools-for-tabs")
chrome_options.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
driver = webdriver.Chrome(chrome_options=chrome_option,sservice=ChromeService(ChromeDriverManager().install()))

driver.get(sys.argv[1])
cookies = []
with open('cookies.txt', 'r') as cookie_file:
    lines = cookie_file.read().split('\n')
    for line in lines:
        if line:
            name, value = line.strip().split('=', 1)
            cookies.append({'name': name, 'value': value})

# Add the cookies to the browser session
for cookie in cookies:
    driver.add_cookie(cookie)

#driver.refresh()
time.sleep(5)
#driver.refresh()
url_to_open = sys.argv[1]
driver.execute_script(f"window.open('{url_to_open}', '_blank');")
driver.switch_to.window(driver.window_handles[-1])
# clickable = '//a[@href="#dk-mlb"]'

# WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable)))
time.sleep(8)

# with open("selenium/logged_in_dk.html", 'w') as f:
#     f.write(driver.page_source.encode('utf-8'))
# f.close()
#driver.find_element_by_xpath("//a[@href='#dk-nba']").click()
# driver.find_element_by_link_text("NBA Splits").click()
# time.sleep(2)
#clickable = '//span[text()="TOTAL"]'
#WebDriverWait(driver, 10).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()

with gzip.open(sys.argv[2], 'w') as f:
    f.write(driver.page_source.encode('utf-8'))

#driver.find_element_by_xpath('//a[@href="#dk-nba"]').click()
f.close()
