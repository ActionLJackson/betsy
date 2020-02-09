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
driver.get(sys.argv[1])
clickable = '//a[@class="pg-move-list--more"]'
time.sleep(3)
load_more=0
try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except:
    print "no load-more button: "
if load_more==1:
    time.sleep(3)

#driver.find_element(By.XPATH, clickable).click()
#WebDriverWait(driver, 1000).until(EC.element_to_be_clickable((By.XPATH, clickable)))
#time.sleep(3)
#clickable = '//span[text()="TOTAL"]'
#WebDriverWait(driver, 10).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()
#WebDriverWait(driver, 1000).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()
#WebDriverWait(driver, 1000).until(EC.element_to_be_clickable((By.XPATH, clickable))).click()

with open(sys.argv[2], 'w') as f:
    f.write(driver.page_source.encode('utf-8'))

driver.quit()
