import pickle
import time
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException
import os
import sys
chrome_options = Options()
chrome_options.add_argument('--no-sandbox')
chrome_options.add_argument('--window-size=1420,1080')
chrome_options.add_argument('--headless')
chrome_options.add_argument('--disable-gpu')
#chrome_options.add_argument("--headless")
#chrome_options.add_argument("--window-size=1920x1080")
chrome_options.add_argument("user-data-dir=selenium") 
driver = webdriver.Chrome(chrome_options=chrome_options)
driver.get("https://www.actionnetwork.com/login")
with open("selenium/login.html", 'w') as f:
    f.write(driver.page_source.encode('utf-8'))
f.close()
username = driver.find_element_by_id("email")
password = driver.find_element_by_id("password")
username.send_keys("pickalerts@gmail.com")
password.send_keys("NhBmc9xvbS5A24X")
#el = driver.find_element_by_xpath('//button[text()="Sign In"]')
clickable = '//button[@id="login-submit"]'
info = WebDriverWait(driver, 50).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()
#driver.find_element_by_id('login-submit').click()
time.sleep(3)
with open("selenium/logged_in.html", 'w') as f:
    f.write(driver.page_source.encode('utf-8'))
f.close()
for sport in sys.argv[1:]:
    website = "https://www.actionnetwork.com/" + sport + "/public-betting"
    driver.get(website)
    #clickable = '//span[@class="pggc-games-bar-date"]'
    clickable = '//span[text()="NBA"]'
    WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable)))
    time.sleep(3)
    with open("selenium/action_side_" + sport + ".html", 'w') as f:
        f.write(driver.page_source.encode('utf-8'))

    f.close()
    WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()

    with open("selenium/action_total_" + sport + ".html", 'w') as f:
        f.write(driver.page_source.encode('utf-8'))

    f.close()
driver.quit()
