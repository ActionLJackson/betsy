import pickle
import time
import os
import sys
import re
import datetime as dt
from datetime import timedelta
from subprocess import call

import psycopg2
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

# Database Connection
try:
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
    conn.autocommit = True
    c = conn.cursor()
except Exception as e:
    print(f"I am unable to connect to the database: {e}")
    sys.exit(1)

# Selenium Setup
chrome_options = Options()
chrome_options.add_argument("--auto-open-devtools-for-tabs")
chrome_options.add_experimental_option("debuggerAddress", "127.0.0.1:9222")

# Fixed: chrome_options keyword and service object
driver = webdriver.Chrome(service=ChromeService(ChromeDriverManager().install()), options=chrome_options)

url_to_open = "https://www.therx.com/forums/service-plays-forum.216/#close"
driver.execute_script(f"window.open('{url_to_open}', '_blank');")
driver.switch_to.window(driver.window_handles[-1])

time.sleep(30)
# Python 3: BeautifulSoup handles the driver.page_source (string) directly without manual encoding
soup = BeautifulSoup(driver.page_source, "html.parser")

links = soup.find_all('a', href=True)

for i in range(0, 6):
    datetime_ = dt.datetime.now() + timedelta(days=i)
    # Note: %-m is platform dependent (Unix). Use %#m for Windows if needed.
    datestring = datetime_.strftime("%-m/%d/%Y") 
    print(datestring)
    
    forum = ""
    link_text = ""
    
    for l in links:
        match = re.search(r'.*Service Play Thread ' + re.escape(datestring) + ".*", l.text)
        if match:
            forum = l['href'].strip()
            link_text = l.text
            print("forum found")
            break # Found it, no need to keep looping links for this day

    if forum == "":
        print(f"link text: {link_text}")
        message = f"forum not found for {datestring}!"
        print(f"{message} quitting..")
        if i < 1:
            call(["python3", "slack.py", message, "service-plays"])
        sys.exit(0)
    
    website = "https://www.therx.com" + forum + "page-100"
    print(website)
    driver.get(website)
    time.sleep(5)
    
    soup = BeautifulSoup(driver.page_source, "html.parser")
    cappers = ['VR', 'sports insights', 'nfac', 'bigbetTiger', 'Fezzik', 'Fezzic', 'Fezzick', 
               'Jefferson sports', 'Phil Steele', 'IndianCowboy', 'Indian Cowboy', 
               'Teddy Covers', 'Jeff Ma', 'Warren Sharp', 'Hitman', 'Bet QL', "BetQL", 
               'Goodfella', 'GIANNI THE GREEK']

    divs = soup.find_all('article', class_='message--post')
    query = "select mid from temp.picks where mid = %s"

    for d in divs:
        post_id_attr = d.get('id')
        if post_id_attr:
            match = re.match(r'js-post-(.+)', post_id_attr)
            if match:
                mid = match.group(1)
                print(f"found id {mid}")
                
                c.execute(query, (int(mid),))
                row = c.fetchone()
                
                if c.rowcount == 0:
                    # Python 3: get_text() returns a string; no need to .encode('utf-8') for regex
                    message = d.find('div', class_='bbWrapper').get_text(separator=" ").strip()
                    print(message)
                    
                    if re.findall(r"(?=("+'|'.join(cappers)+r"))", message, flags=re.IGNORECASE):
                        message = message + " <matched capper> "
                    
                    if re.findall('Posting guidelines', message, flags=re.IGNORECASE):
                        print("posting guidelines, ignoring")
                    else:
                        # Ensure we call 'python3' for the subprocess
                        call(["python3", "slack.py", message, "service-plays"])
                    
                    c.execute("insert into temp.picks (mid) values (%s)", (int(mid),))
                else:
                    print("already have a record of this message")

driver.switch_to.window(driver.window_handles[0])
