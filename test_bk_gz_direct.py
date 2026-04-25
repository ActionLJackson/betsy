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
import gzip
chrome_options = Options()
chrome_options.add_argument('--no-sandbox')
chrome_options.add_argument('--window-size=1420,1080')
chrome_options.add_argument('--headless')
chrome_options.add_argument('--disable-gpu')
chrome_options.add_argument('--disable-dev-shm-usage') 
chrome_options.add_argument("user-data-dir=selenium") 
driver = webdriver.Chrome(chrome_options=chrome_options)

driver.get("https://betkarma.com/login")
with open("selenium/login_bk3.html", 'w') as f:
    f.write(driver.page_source.encode('utf-8'))
f.close()
username = driver.find_element_by_name("Email")
password = driver.find_element_by_name("Password")
username.send_keys("pickalerts@gmail.com")
password.send_keys("nE6N8aUhzFdtacN$!")
clickable = '//button[text()="Submit"]'
WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()
time.sleep(10)
with open("selenium/logged_in3.html", 'w') as f:
    f.write(driver.page_source.encode('utf-8'))
f.close()

 
driver.get("https://betkarma.com/live-trends/" + sys.argv[2])

# with open("selenium/logged_in_data.html", 'w') as f:
#     f.write(driver.page_source.encode('utf-8'))
# f.close()

# clickable = '//select[@class="form-control form-control-sm"]'

# selects = driver.find_elements_by_xpath(clickable)
# for ii in selects:
#     select = Select(ii)
#     select.select_by_value(sys.argv[2])

# WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable)))
time.sleep(10)
#driver.find_element_by_xpath("//a[@href='#dk-nba']").click()
# driver.find_element_by_link_text("NBA Splits").click()
# time.sleep(2)
#clickable = '//span[text()="TOTAL"]'
#WebDriverWait(driver, 10).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()
with gzip.open(sys.argv[1], 'w') as f:
    f.write(driver.page_source.encode('utf-8'))
f.close()
#driver.find_element_by_xpath('//a[@href="#dk-nba"]').click()

driver.quit()
