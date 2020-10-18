import pickle
import time
import os
import sys
import re
import datetime as dt
import sys
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.support.ui import Select

from subprocess import call

chrome_options = Options()
chrome_options.add_argument('--no-sandbox')
chrome_options.add_argument('--window-size=1420,1080')
chrome_options.add_argument('--headless')
chrome_options.add_argument('--disable-gpu')
#chrome_options.add_argument('--no-first-run')r
#chrome_options.add_argument("--window-size=1920x1080")
chrome_options.add_argument("user-data-dir=selenium")   
driver = webdriver.Chrome(chrome_options=chrome_options)
driver.get("http://www.therxforum.com/forumdisplay.php?f=216")
datetime_ = dt.datetime.now().strftime("%m/%d/%Y")
print datetime_
time.sleep(3)
soup = BeautifulSoup(driver.page_source.encode('utf-8'), "html.parser")
links = soup.find_all('a', class_='title')
for l in links:
    match = re.match('(.+)Service Play Thread ' + datetime_ ,l.contents[0])
    if match:
        print "forum found",
        forum = l['href']
    # else:
    #     print l.contents[0]

website = "http://www.therxforum.com/" + forum + "&page=100"
driver.get(website)
time.sleep(3)
soup = BeautifulSoup(driver.page_source.encode('utf-8'), "html.parser")
divs = soup.find_all('div')

# with open("serviceplays.html", 'w') as f:
#     f.write(driver.page_source.encode('utf-8'))

# with open("serviceplays.html") as fp:
#     soup = BeautifulSoup(fp, "html.parser")

cappers = ['VR', 'sports insights', 'nfac', 'bigbetTiger', 'tiger', 'Fezzik', 'Fezzic', 'Fezzick', 'Jefferson sports',
    'IndianCowboy', 'Teddy Covers', 'Jeff Ma' ]
#p = re.compile(r"\L<cappers>", cappers)
divs = soup.find_all('div')

with open('selenium/picks.txt') as f:
    mid_old = f.readline()
f.close()
for d in divs:
    if d.get('id'):
        match = re.match('post_message_(.+)' , d.get('id'))
        if match:
            print "found id",
            print match.group(1) 
            mid = match.group(1)
            if mid_old != mid:
                message = d.find('blockquote').contents[0]
                if re.findall(r"(?=("+'|'.join(cappers)+r"))",message):
                    print 'matched', message
                    with open("selenium/picks.txt", 'w') as f:
                        f.write(str(mid))
                    f.close()
                    call(["python", "slack.py", message])
            # else:
            #     #print str(d)


# try: 
#     cookies = pickle.load(open("selenium/cookies.pkl", "rb"))
#     for cookie in cookies:
#         driver.add_cookie(cookie)
# except:
#     print "no cookies exist"
#     quit()

# for sport in sys.argv[1:]:
#     website = "https://www.actionnetwork.com/" + sport + "/sharp-report"
#     driver.get(website)
#     #clickable = '//span[@class="pggc-games-bar-date"]'
#     #clickable = '//span[text()="TOTAL"]'
#     # clickable = '//button[@aria-label="Previous Date"]'
#     # WebDriverWait(driver, 100).until(EC.element_to_be_clickable((By.XPATH, clickable)))
#     time.sleep(5)
#     with open("selenium/action_side_" + sport + ".html", 'w') as f:
#         f.write(driver.page_source.encode('utf-8'))

#     f.close()
    
driver.quit()