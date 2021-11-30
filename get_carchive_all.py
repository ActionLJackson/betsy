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
#chrome_options.add_argument("--headless")
#chrome_options.add_argument("--window-size=1920x1080")
chrome_options.add_argument("user-data-dir=selenium") 
driver = webdriver.Chrome(chrome_options=chrome_options)
driver.get(sys.argv[1])
driver.implicitly_wait(5) # seconds
time.sleep(3)

dir = "pregame_side/detail/"
load_more=0
try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except:
    print "no load-more button: "
if load_more==1:
    time.sleep(3)

with open(dir + sys.argv[2] + ".html", 'w') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()

driver.find_element_by_id('HomeTeam').click()
time.sleep(3)

try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except:
    print "no load-more button: "
if load_more==1:
    time.sleep(3)

with open(dir + sys.argv[2] + ".html" + "2", 'w') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()

## totals
dir = "pregame/detail/"
selects = driver.find_elements_by_xpath("//select[@id='pgFilterBetType']")
for ii in selects:
    select = Select(ii)
    select.select_by_value('2')

time.sleep(3)

load_more=0
try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except:
    print "no load-more button: "
if load_more==1:
    time.sleep(3)

with open(dir + sys.argv[2] + ".html", 'w') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()
driver.find_element_by_id('HomeTeam').click()
time.sleep(3)

try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except:
    print "no load-more button: "
if load_more==1:
    time.sleep(3)

with open(dir + sys.argv[2] + ".html" + "2", 'w') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()

driver.quit()
