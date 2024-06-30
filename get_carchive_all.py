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
#chrome_options.add_argument('--headless')
chrome_options.add_argument('--disable-gpu')
#chrome_options.add_argument("--headless")
#chrome_options.add_argument("--window-size=1920x1080")
chrome_options.add_argument("user-data-dir=selenium") 
driver = webdriver.Chrome(chrome_options=chrome_options)
driver.get(sys.argv[1])
driver.implicitly_wait(1) # seconds

dir = "pregame_side/detail/"

load_more=0
try: 
    team = driver.find_element_by_class_name('pg-val--selected-team').text
    #print team
except Exception as e:
    team = "NA"

try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except Exception as e:
    load_more=0
    print "no load-more button on away: "
    
if load_more==1:
    print "load more found on away"
    time.sleep(3)

try: 
    team = driver.find_element_by_class_name('pg-val--selected-team').text
    #print team
except:
    team = "NA"

with gzip.open(dir + sys.argv[2] + ".html.gz", 'wb') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()

driver.find_element_by_id('HomeTeam').click()
#time.sleep(3)
try:
    selected = driver.find_element_by_class_name('pg-val--selected-team').text
    n=0
    while selected == team and n<3:
        selected = driver.find_element_by_class_name('pg-val--selected-team').text
        n = n+1
        time.sleep(1)
    
    if n>=3:
        time.sleep(1)
except Exception as e:
    print "can't load data for side"

load_more=0
try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except Exception as e:
    load_more=0
    print "no load-more button on home: "
if load_more==1:
    print "load more found on home"
    time.sleep(3)

with gzip.open(dir + sys.argv[2] + ".html2.gz", 'wb') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()

## totals
dir = "pregame/detail/"
selects = driver.find_elements_by_xpath("//select[@id='pgFilterBetType']")
for ii in selects:
    select = Select(ii)
    select.select_by_value('2')

#time.sleep(3)
try:
    selected = ""
    n=0
    while selected != "UN" and n<3:
        selected = driver.find_element_by_class_name('pg-val--selected-team').text
        n = n+1
        time.sleep(1)

    if n>=3:
        time.sleep(1)

except Exception as e:
    print "can't load data for totals"

load_more=0
try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except Exception as e:
    load_more=0
    print "no load-more button on under: "
    
if load_more==1:
    print "load more found on under"
    time.sleep(3)

with gzip.open(dir + sys.argv[2] + ".html2.gz", 'wb') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()
driver.find_element_by_id('AwayTeam').click()
try:
    selected = ""
    n=0
    while selected != "OV" and n<3:
        selected = driver.find_element_by_class_name('pg-val--selected-team').text
        n = n+1
        time.sleep(1)
    if n>=3:
        time.sleep(1)
except Exception as e:
    print "can't load data for totals"

load_more=0
try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except Exception as e:
    load_more=0
    print "no load-more button on over: "
if load_more==1:
    print "load more found on over"
    time.sleep(3)

with gzip.open(dir + sys.argv[2] + ".html.gz", 'wb') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()

# ML / RL / PL 
dir = "pregame_ml/detail/"
driver.find_element_by_id('AwayTeam').click()
time.sleep(1)

try: 
    team = driver.find_element_by_class_name('pg-val--selected-team').text
    print team
except Exception as e:
    team = "NA"

selects = driver.find_elements_by_xpath("//select[@id='pgFilterBetType']")
for ii in selects:
    select = Select(ii)
    select.select_by_value('3')

try:
    selected = driver.find_element_by_class_name('pg-val--selected-team').text
    n=0
    while selected == team and n<3:
        selected = driver.find_element_by_class_name('pg-val--selected-team').text
        n = n+1
        time.sleep(1)
    
    if n>=3:
        time.sleep(1)
except Exception as e:
    print "can't load data for away ml:",

load_more=0
try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except Exception as e:
    load_more=0
    print "no load-more button on away ml: "
if load_more==1:
    print "load more found on away ml: "
    time.sleep(3)

with gzip.open(dir + sys.argv[2] + ".html.gz", 'wb') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()

driver.find_element_by_id('HomeTeam').click()
try:
    selected = driver.find_element_by_class_name('pg-val--selected-team').text
    n=0
    while selected == team and n<3:
        selected = driver.find_element_by_class_name('pg-val--selected-team').text
        n = n+1
        time.sleep(1)
    
    if n>=3:
        time.sleep(1)
except Exception as e:
    print "can't load data for home ml: "

load_more=0
try: 
    driver.find_element_by_class_name('pg-move-list--more').click()
    load_more=1
except Exception as e:
    load_more=0
    print "no load-more button on home ml: "
if load_more==1:
    print "load more found on home ml "
    time.sleep(3)

with gzip.open(dir + sys.argv[2] + ".html2.gz", 'wb') as f:
    f.write(driver.page_source.encode('utf-8'))

f.close()

driver.quit()
