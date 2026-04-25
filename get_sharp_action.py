#!/usr/bin/env python3
import pickle
import time
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.support.ui import Select
import os
import sys
chrome_options = Options()
chrome_options.add_argument('--no-sandbox')
chrome_options.add_argument('--window-size=1420,1080')
chrome_options.add_argument('--headless')
chrome_options.add_argument('--disable-gpu')
#chrome_options.add_argument('--no-first-run')r
#chrome_options.add_argument("--window-size=1920x1080")
chrome_options.add_argument("user-data-dir=selenium")   
driver = webdriver.Chrome(chrome_options=chrome_options)
driver.get("https://www.actionnetwork.com/login")
try:
    username = driver.find_element_by_id("email")
    password = driver.find_element_by_id("password")
    username.send_keys("pickalerts@gmail.com")
    password.send_keys("NhBmc9xvbS5A24X")
    driver.find_element_by_id('login-submit').click()
    time.sleep(3)
except:
    print("already logged in")
# cookies = pickle.load(open("cookies1.pkl", "rb"))
# for cookie in cookies:
#     driver.add_cookie(cookie)
for sport in sys.argv[1:]:
    website = "https://www.actionnetwork.com/" + sport + "/sharp-report"
    driver.get(website)
    #clickable = '//span[@class="pggc-games-bar-date"]'
    #clickable = '//span[text()="TOTAL"]'
    # clickable = '//button[@aria-label="Previous Date"]'
    # WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable)))
    time.sleep(5)
    with open("selenium/action_side_" + sport + ".html", 'w') as f:
        f.write(driver.page_source.encode('utf-8'))

    f.close()
    
driver.quit()