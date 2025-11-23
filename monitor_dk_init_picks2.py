# -*- coding: utf-8 -*-
#from asyncio.unix_events import _UnixSelectorEventLoop
from bs4 import BeautifulSoup
import re
import datetime as dt
import psycopg2
import sys
import os
import gzip
import time
import re
import hashlib

def add_bold_encoding(text):
    t = text
    pattern = r'2 unit'
    if re.search(pattern, text, re.IGNORECASE):
        t = t.replace('2 unit', ' *2 unit* ')
    pattern = r'Somich'
    if re.search(pattern, text, re.IGNORECASE):
        t = t.replace('Somich', '*Somich*')
    
    return t

try:
   conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
except Exception as e:
   print "I am unable to connect to the database: " , e
   exit(1)
conn.autocommit = True
c = conn.cursor()
try:
    print_all = bool(sys.argv[1] == "print")
except:
    print_all = False

from subprocess import call

today_ = dt.datetime.now()
strdate = today_.strftime("%Y-%m-%d")
date = strdate
filename = "selenium/dk-" + strdate + ".picks.html.gz"

if print_all:
    call(["python", "test_dk_gz_cookie.py", "https://data.vsin.com/propicks/eventdate/?eventdate="+strdate, filename])
    time.sleep(10)

with gzip.open(filename) as fp:
        soup = BeautifulSoup(fp, "html.parser")

fname = "django/sports/templates/sports/tennis-" + strdate + ".html"
#table = soup.find('table', id='propicks')

# query = "select mid from temp.picks where mid = %s"
# if table:
#     # Iterate over each row in the table
#     for row in table.find_all('tr'):
#         # Extract and print each cell in the row
#         cells = row.find_all('td')
#         try:
#             message = ""
#             midd= cells[0].get('data-sort')
#             print "data id: ",  midd
#             c.execute(query, (int(midd),))
#             row = c.fetchone()
#             cellcount=0
#             savepick=""
#             if c.rowcount == 0:
#                 for cell in cells:
#                     cellcount = cellcount + 1                
#                     pick = cell.get_text(strip=True).encode('utf-8') 
#                     if cellcount == 6:
#                         savepick = pick
#                         print "The pick: ", savepick,
#                     message = message + " -- " + pick
#                 if ("Zachary Cohen" in message) and ("TENNIS") in message and savepick != "":
#                     print "Querying Zachs pick through perplexity AI deep research"
#                     call(["python", "perplexity.py", "Any hidden advantages in the match: " + savepick, fname])
#                 message = message + "\n"
#                 print add_bold_encoding(message)       
#                 call(["python", "slack.py", add_bold_encoding(message), "service-plays"])
#                 c.execute("insert into temp.picks (mid) values (%s)", (midd,))
#             else:
#                 print "already have a record of this message"
#         except Exception as e:
#             print e
# else:
#     print("Table with id 'propicks' not found.")



# for row in soup.find_all('tr', class_='double-border'):
#     # In each of these rows, find the name and the pick
#     # The name is in the preceding sibling row
#     name_row = row.find_previous_sibling('tr')
#     name_element = name_row.find('a', class_='fw-bold txt-color-vsinred')
#     pick_element = row.find('span', class_='fw-bold')

#     if name_element and pick_element:
#         name = name_element.text.strip()
#         pick = pick_element.text.strip()
#         print '{}: {}'.format(name, pick)


for row in soup.find_all('tr', class_='double-border'):
    # Find the row with the handicapper's name and details
    name_row = row.find_previous_sibling('tr')
    
    # Extract the name
    name_element = name_row.find('a', class_='fw-bold txt-color-vsinred')
    
    # Find the element containing the pick text
    pick_span = row.find_all('span', class_='fw-bold')
    pick_span = pick_span[1]

    if name_element and pick_span:
        name = name_element.text.strip()
        pick = pick_span.text.strip()
        
        unique_id = None
        
        # Strategy 1: Look for a gameid
        pick_link = pick_span.find_parent('a')
        if pick_link and pick_link.has_attr('href') and 'gameid=' in pick_link['href']:
            # Extract the gameid from the href URL
            unique_id = pick_link['href'].split('gameid=')[-1]
        
        # Strategy 2: If no gameid, create a composite key
        else:
            # Get expert ID and timestamp from the name row
            expert_link = name_row.find('a', class_='txt-color-vsinred')
            timestamp_span = name_row.find('span', class_='txt-color-blue')
            
            if expert_link and timestamp_span:
                expert_id = expert_link['href'].split('vsinexpertid=')[-1]
                timestamp = timestamp_span.text.strip()
                
                # Create a composite string and hash it for a unique ID
                composite_string = '{}{}{}'.format(expert_id, timestamp, pick)
                unique_id = hashlib.md5(composite_string.encode('utf-8')).hexdigest()

                try:
                    message = ""
                    #midd= cells[0].get('data-sort')
                    midd = unique_id
                    print "data id: ",  midd
                    c.execute(query, (int(midd),))
                    row = c.fetchone()
                    cellcount=0
                    savepick=""
                    if c.rowcount == 0:
                        for cell in cells:
                            cellcount = cellcount + 1                
                            pick = cell.get_text(strip=True).encode('utf-8') 
                            if cellcount == 6:
                                savepick = pick
                                print "The pick: ", savepick,
                            message = message + " -- " + pick
                        if ("Zachary Cohen" in expert_id) and ("TENNIS") in message and savepick != "":
                            print "Querying Zachs pick through perplexity AI deep research"
                            call(["python", "perplexity.py", "Any hidden advantages in the match: " + savepick, fname])
                        message = message + "\n"
                        print add_bold_encoding(message)       
                        call(["python", "slack.py", add_bold_encoding(message), "service-plays"])
                        c.execute("insert into temp.picks (mid) values (%s)", (midd,))
                    else:
                        print "already have a record of this message"
                except Exception as e:
                    print e
