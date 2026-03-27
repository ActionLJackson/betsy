import pickle
import time
import os
import sys
import re
import datetime as dt
from datetime import timedelta
import sys

import psycopg2

try:
   conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
except Exception as e:
   print "I am unable to connect to the database: " , e
   exit(1)
conn.autocommit = True
c = conn.cursor()

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.support.ui import Select
from selenium.webdriver.chrome.service import Service as ChromeService
from webdriver_manager.chrome import ChromeDriverManager

from subprocess import call





# chrome_options = Options()
# chrome_options.add_argument('--no-sandbox')
# chrome_options.add_argument('--window-size=1420,1080')
# chrome_options.add_argument('--headless')
# chrome_options.add_argument('--disable-gpu')
# #chrome_options.add_argument('--no-first-run')r
# #chrome_options.add_argument("--window-size=1920x1080")
# chrome_options.add_argument("user-data-dir=selenium")   
# driver = webdriver.Chrome(chrome_options=chrome_options)
# driver.get("https://www.therx.com/forums/service-plays-forum.216/#close")

chrome_options = Options()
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
driver = webdriver.Chrome(chrome_options=chrome_option,sservice=ChromeService(ChromeDriverManager().install()))
url_to_open="https://www.therx.com/forums/service-plays-forum.216/#close"
driver.execute_script(f"window.open('{url_to_open}', '_blank');")
driver.switch_to.window(driver.window_handles[-1])
#clickable = '//span[@class="pggc-games-bar-date"]'
#WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable)))
time.sleep(30)
soup = BeautifulSoup(driver.page_source.encode('utf-8'), "html.parser")


links = soup.find_all('a',href=True)
for i in range(0,6):
    datetime_ = dt.datetime.now() + timedelta(days=i) 
    datestring = datetime_.strftime("%-m/%d/%Y") 
    print datestring
    forum = ""
    link_text = ""
    for l in links:
        #print l.text,
        match = re.search('.*Service Play Thread ' + datestring + ".*",l.text)
        #print match
        #match = re.match(".*Saturday Service Play Thread 5/14/2022.*", l.text)
        #print '(.+)Service Play Thread ' + datestring
        if match:
            forum = l['href'].strip()
            link_text = l.text
            print "forum found",
    if forum == "": 
        print "link text: ", link_text
        message = "forum not found for " + datestring + "!"
        print message + " quitting.."
        if i<1: 
            call(["python", "slack.py", message, "service-plays"])
        exit(0)
    
    website = "https://www.therx.com" + forum + "page-100"
    print website
    driver.get(website)
    time.sleep(5)
    soup = BeautifulSoup(driver.page_source.encode('utf-8'), "html.parser")
    divs = soup.find_all('div')

    # with open("serviceplays.html", 'w') as f:
    #     f.write(driver.page_source.encode('utf-8'))

    # with open("serviceplays.html") as fp:
    #     soup = BeautifulSoup(fp, "html.parser")

    cappers = ['VR', 'sports insights', 'nfac', 'bigbetTiger', 'Fezzik', 'Fezzic', 'Fezzick', 'Jefferson sports', 'Phil Steele',
        'IndianCowboy', 'Indian Cowboy', 'Teddy Covers', 'Jeff Ma', 'Warren Sharp', 'Hitman', 'Bet QL', "BetQL", 'Goodfella', 'GIANNI THE GREEK']

    divs = soup.find_all('article', class_='message--post')

    query = "select mid from temp.picks where mid = %s"
    for d in divs:
        if d.get('id'):
            match = re.match('js-post-(.+)' , d.get('id'))
            if match:
                print match.group(1) 
                mid = match.group(1)
                print "found id ", mid
                c.execute(query, (int(mid),))
                row = c.fetchone()
                if c.rowcount == 0:  
                    message = d.find('div', class_='bbWrapper').get_text().encode('utf-8')
                    print message
                    if re.findall(r"(?=("+'|'.join(cappers)+r"))",message, flags=re.IGNORECASE):
                        message = message + " <matched capper> "
                    if re.findall('Posting guidelines',message,flags=re.IGNORECASE):
                        print "posting guidelines, ignoring"
                    else: 
                        call(["python", "slack.py", message, "service-plays"])
                    
                    c.execute("insert into temp.picks (mid) values (%s)", (int(mid),))
                else:
                    print "already have a record of this message"
    
driver.switch_to.window(driver.window_handles[0])