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

def add_bold_encoding(text):
    t = text
    pattern = r'2 unit'
    if re.search(pattern, text, re.IGNORECASE):
        t = t.replace('2 unit', ' *2 unit* ')
    pattern = r'Somich'
    if re.search(pattern, text, re.IGNORECASE):
        t = t.replace('Somich', '*Somich*')
    
    file_path = "approval.html"

    if os.path.isfile(file_path):
        with open(file_path, "r") as f:
            contents = f.read()
        if "MAD_GOOD_BET" in contents:
            t = "*" + t + "*"            
        else:
            # File exists but does not contain the word
            print("not approved")
        f.close()
    else:
        # File does not exist
        print("no approval.html")
    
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
    call(["python", "test_dk_gz_cookie.py", "https://stats.vsinstats.com/pageviewer/vsinstats.php?pageid=propicks&filter=all", filename])
    time.sleep(10)

with gzip.open(filename) as fp:
        soup = BeautifulSoup(fp, "html.parser")

fname = "django/sports/templates/sports/tennis-" + strdate + ".html"
table = soup.find('table', id='propicks')

query = "select mid from temp.picks where mid = %s"
if table:
    # Iterate over each row in the table
    for row in table.find_all('tr'):
        # Extract and print each cell in the row
        cells = row.find_all('td')
        try:
            message = ""
            midd= cells[0].get('data-sort')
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
                # if ("Zachary Cohen" in message) and ("TENNIS") in message and savepick != "":
                #     print "Querying Zachs pick through perplexity AI deep research"
                #     #call(["python", "perplexity.py", "Any hidden advantages in the match: " + savepick, fname])
                #     call(["bash", "gemini.sh", savepick])
                #     message = add_bold_encoding(message)
                if ("Dustin Swedelson" in message) or ("Jensen Lewis" in message):
                    print "skipping Dustin and Jesnsen"
                else:
                    call(["bash", "gemini.sh", savepick])
                    message = add_bold_encoding(message)
                message = message + "\n"
                print message
                call(["python", "slack.py", message, "service-plays"])
                c.execute("insert into temp.picks (mid) values (%s)", (midd,))
            else:
                print "already have a record of this message"
        except Exception as e:
            print e
else:
    print("Table with id 'propicks' not found.")


#query = "INSERT into sports.data as rd (date, rot, tickects_dk, tickets_dk_t, tickets_dk_ml, cash_dk, cash_dk_t, cash_dk_ml) VALUES (%s::date, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (date,rot)" \
#       " DO UPDATE SET tickets_dk=%s, tickets_dk_t=%s, tickets_dk_ml=%s, cash_dk=%s, cash_dk_t=%s, cash_dk_ml=%s where rd.date::date=%s::date and rd.rot=%s"
# #query = "UPDATE sports.data SET tickets_dk=%s, tickets_dk_t=%s, tickets_dk_ml=%s, cash_dk=%s, cash_dk_t=%s, cash_dk_ml=%s, dk_id=%s where left(sport, 3)=%s and (date::date=%s::date and (position(away_team in %s)>0 or position(home_team in %s)>0)) or dk_id=%s returning id"

# for row in table.find_all('tr'):
#     if row.get('data-sort'):
#         midd = int(d.get('data-sort').text)
#         c.execute(query, (int(midd,)))
#         row = c.fetchone()
#         if c.rowcount == 0:  
#             message = row.find_all('td')[5].get_text().encode('utf-8')
#             print message       
#             call(["python", "slack.py", message, "service-plays"])
#             c.execute("insert into temp.picks (mid) values (%s)", (int(mid),))
#         else:
#             print "already have a record of this message"
