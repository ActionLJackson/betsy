#!/usr/bin/env python3
import os
import datetime
import time
import unittest
import pickle
import sys
from selenium import webdriver

driver = webdriver.Remote(
            command_executor='http://localhost:4444/wd/hub',
            desired_capabilities={
                'browserName': 'firefox',
                'javascriptEnabled': True
            }
        )
try: 
    cookies = pickle.load(open("cookies.pkl", "rb"))
except:
    print("no cookies exist")
    cookies = []
driver.implicitly_wait(10)

if len(cookies) == 0:
    driver.get("https://www.actionnetwork.com/login")
    username = driver.find_element_by_id("email")
    password = driver.find_element_by_id("password")
    username.send_keys("pickalerts@gmail.com")
    password.send_keys("NhBmc9xvbS5A24X")
    driver.find_element_by_id('login-submit').click()   
    time.sleep(5)
    pickle.dump(driver.get_cookies() , open("cookies.pkl","wb"))
else:
    driver.get("https://www.actionnetwork.com/")
    for cookie in cookies:
        driver.add_cookie(cookie)
    


#el = driver.find_element_by_xpath('//button[text()="Sign In"]')
# clickable = '//button[text()="Sign In"]'
# info = WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()


with open("dump.html", 'w') as f:
      f.write(driver.page_source.encode('utf-8'))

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
