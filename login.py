#!/usr/bin/env python3
import pickle
import time
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException
import os
chrome_options = Options()
chrome_options.add_argument('--no-sandbox')
chrome_options.add_argument('--start-maximized')
chrome_options.add_argument('--window-size=1420,1080')
chrome_options.add_argument('--disable-dev-shm-usage')
chrome_options.add_argument('--headless')
chrome_options.add_argument('--disable-gpu')
chrome_options.add_argument('--no-first-run')

chrome_options.add_argument("user-data-dir=selenium") 

driver = webdriver.Chrome(options=chrome_options)
driver.get("https://www.actionnetwork.com/login")
username = driver.find_element_by_id("email")
password = driver.find_element_by_id("password")
username.send_keys("pickalerts@gmail.com")
password.send_keys("NhBmc9xvbS5A24X")
driver.implicitly_wait(10)
#el = driver.find_element_by_xpath('//button[text()="Sign In"]')
# clickable = '//button[text()="Sign In"]'
# info = WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()
driver.find_element_by_id('login-submit').click()
# clickable = '//span[text()="TOTAL"]'
# WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()

pickle.dump( driver.get_cookies() , open("cookies.pkl","wb"))
time.sleep(30)

with open("selenium/dump.html", 'w') as f:
      f.write(driver.page_source.encode('utf-8'))