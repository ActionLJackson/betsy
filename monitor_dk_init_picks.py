# -*- coding: utf-8 -*-
#from asyncio.unix_events import _UnixSelectorEventLoop
from bs4 import BeautifulSoup
import re
import datetime as dt
from datetime import datetime
import psycopg2
import sys
import os
import gzip
import time
import re
import hashlib

def add_bold_encoding(text, use_gemini=True):
    t = text
    pattern = r'2 unit'
    if re.search(pattern, text, re.IGNORECASE):
        t = t.replace('2 unit', ' *2 unit* ')
    pattern = r'Somich'
    if re.search(pattern, text, re.IGNORECASE):
        t = t.replace('Somich', '*Somich*')
    
    file_path = "approval.html"
    gemini_path = "gemini-link.txt"

    if os.path.isfile(file_path) and os.path.isfile(gemini_path) and use_gemini:
        with open(file_path, "r") as f:
            contents = f.read()
        with open(gemini_path, "r") as f2:
            contents_gemini = f2.read()
        if "MAD_GOOD_BET" in contents:
            t = "*" + t + "*" + " <" + contents_gemini + "|Gemini Analysis>"
            if "9.5/10" in contents or "10/10" in contents:
                t = ":bomb: " + t
        elif "VERY_BAD_BET" in contents:
            t = "_" + t + "_" + " <" + contents_gemini + "|Gemini Analysis>"
        else:
            # File exists but does not contain the word
            t = t + " <" + contents_gemini + "|Gemini Analysis>"
            print("not approved")
        f.close()
        f2.close()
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
filename = "selenium/dk-" + strdate + ".picks"
if print_all:
    call(["python3", "test_dk_gz_cookie.py", "https://data.vsin.com/propicks/active/?", filename])
    call(["cp", filename + ".html", "todays_splits/vsin.picks.html"])
    try:
        call(["python3", "mdconvert.py"])
        call(["gcloud", "storage", "rsync", "./todays_splits", "gs://betsy-data/todays_splits", "--recursive"])
    except Exception as e:
        print("gcloud storage cp failed: ", e)
        try:
            call(["python3", "copy_todays_files.py"])
        except Exception as e:
            print("copy_todays_files.py failed: ", e)
        
    time.sleep(10)

with gzip.open(filename + ".html.gz", 'rb') as fp:
        soup = BeautifulSoup(fp, "html.parser")

fname = "django/sports/templates/sports/tennis-" + strdate + ".html"
table = soup.find('table', class_='mb-0')


query = "select mid from temp.picks where mid = %s"

handicapper_links = soup.find_all('span', class_='fw-bold txt-color-vsinred')

current_time = datetime.now()
print "Current Time: {}".format(current_time.strftime('%Y-%m-%d %H:%M:%S'))
print "--- Processing Picks for Today Only ---\n"

for link in handicapper_links:
    try:
        # The HTML nests each pick inside a <div class="row"> which contains:
        #   - <div class="col-xl-8"> → card → table → name/handicapper row
        #   - <tr class="double-border"> → the actual pick row
        # Both are children of the same row div, so we find it via find_parent.
        row_div = link.find_parent('div', class_='row')

        if not row_div:
            continue

        pick_row = row_div.find('tr', class_='double-border')
        if not pick_row:
            continue

        # Find the calendar link to extract the eventdate
        date_link = pick_row.find('a', class_='txt-color-blue')
        if date_link and date_link.has_attr('href') and 'eventdate=' in date_link['href']:
            date_str = date_link['href'].split('eventdate=')[-1]
            game_date = datetime.strptime(date_str, '%Y-%m-%d')

            # **MODIFIED FILTER:** Check if the game date is EXACTLY today's date
            if game_date.date() >= current_time.date():
                
                # --- This extraction logic remains the same ---
                name = link.text.strip()
                pick_spans = pick_row.find_all('span', class_='fw-bold')
                pickspan = len(pick_spans)-1
                pick = pick_spans[pickspan].text.strip()
                
                unique_id = None
                pick_link_tag = pick_spans[pickspan].find_parent('a')
                expert_id = ""
                full_game_id = ""
                
                if pick_link_tag and pick_link_tag.has_attr('href') and 'gameid=' in pick_link_tag['href']:
                    full_game_id = pick_link_tag['href'].split('gameid=')[-1]
                    print("full_game_id:", full_game_id)
                    unique_id = full_game_id
                    digits_only = "".join(char for char in unique_id if char.isdigit())
                else:
                    timestamp_span = row_div.find('span', class_='txt-color-blue')
                    expert_id = link['href'].split('vsinexpertid=')[-1]
                    timestamp = timestamp_span.text.strip() if timestamp_span else ""
                    composite_string = '{}{}{}'.format(expert_id, timestamp, pick)
                    unique_id = hashlib.md5(composite_string.encode('utf-8')).hexdigest()
                    digits_only = "".join(char for char in unique_id if char.isdigit())
                
                print 'ID: {}: {}'.format(name, pick)

                try:
                    message = name
                    midd= digits_only[:7]
                    print "data id: ",  midd
                    c.execute(query, (int(midd),))
                    row = c.fetchone()
                    if c.rowcount == 0:
                        message = message + " -- " + pick
                        if ("Dustin Swedelson" in message) or ("Jensen Lewis" in message) or ("Will Hill" in message) or ("Wes Reynolds" in message):
                            print "skipping Dustin and Jensen"
                        else:
                            print "run gemini"
                            if "TEN" in full_game_id:
                                call(["bash", "gemini3_ten310.sh", pick, midd], cwd="gemini/")
                            elif "CBASE" in full_game_id:
                                call(["bash", "gemini3_cbase310.sh", pick, midd], cwd="gemini/")
                            elif "MLB" in full_game_id:
                                call(["bash", "gemini3_major310.sh", pick, midd], cwd="gemini/")
                            elif "NBA" in full_game_id:
                                call(["bash", "gemini3_major310.sh", pick, midd], cwd="gemini/")
                            elif "NHL" in full_game_id:
                                call(["bash", "gemini3_major310.sh", pick, midd], cwd="gemini/")
                            elif "NFL" in full_game_id:
                                call(["bash", "gemini3_major310.sh", pick, midd], cwd="gemini/")
                            else:
                                call(["bash", "gemini3_test310.sh", pick, midd], cwd="gemini/")
                            message = add_bold_encoding(message)
                        message = message + "\n"
                        print message
                        call(["python", "slack.py", message, "ai-service-plays"])
                        c.execute("insert into temp.picks (mid) values (%s)", (midd,))
                    else:
                        print "already have a record of this message"
                except Exception as e:
                    print e

              
                
    except Exception as e:
        continue


# for row in table.find_all('tr', class_='double-border'):
#     # Find the row with the handicapper's name and details
#     name_row = row.find_previous_sibling('tr')
    
#     # Extract the name
#     name_element = name_row.find('a', class_='fw-bold txt-color-vsinred')
    
#     # Find the element containing the pick text
#     pick_span = row.find_all('span', class_='fw-bold')
#     pick_span = pick_span[1]
#     unique_id = 1
#     if name_element and pick_span:
#         name = name_element.text.strip()
#         pick = pick_span.text.strip()
        
#         unique_id = unique_id +1 
        
#         # Strategy 1: Look for a gameid
#         pick_link = pick_span.find_parent('a')
#         if pick_link and pick_link.has_attr('href') and 'gameid=' in pick_link['href']:
#             # Extract the gameid from the href URL
#             unique_id = pick_link['href'].split('gameid=')[-1]
#             full_game_id = pick_link['href'].split('gameid=')[-1]
            
#             # **NEW:** Use regex to find the trailing integer part
#             match = re.search(r'\d+$', full_game_id)
#             if match:
#                 unique_id = match.group(0) # Extracts the matched digits
#             else:
#                 unique_id = full_game_id # Fallback to full ID if no numbers at the end
        
#         # Strategy 2: If no gameid, create a composite key
#         else:
#             # Get expert ID and timestamp from the name row
#             expert_link = name_row.find('a', class_='txt-color-vsinred')
#             timestamp_span = name_row.find('span', class_='txt-color-blue')
            
#             if expert_link and timestamp_span:
#                 expert_id = expert_link['href'].split('vsinexpertid=')[-1]
#                 timestamp = timestamp_span.text.strip()
                
#                 # Create a composite string and hash it for a unique ID
#                 composite_string = '{}{}{}'.format(expert_id, timestamp, pick)
#                 unique_id = hashlib.md5(composite_string.encode('utf-8')).hexdigest()
#                 digits_only = "".join(char for char in unique_id if char.isdigit())

#             try:
#                 message = expert_id
#                 midd= digits_only[:7]
#                 print "data id: ",  midd
#                 c.execute(query, (int(midd),))
#                 row = c.fetchone()
#                 if c.rowcount == 0:
#                     message = message + " -- " + pick
#                     if ("Dustin Swedelson" in message) or ("Jensen Lewis" in message):
#                         print "skipping Dustin and Jensen"
#                     else:
#                         call(["bash", "gemini.sh", pick])
#                         message = add_bold_encoding(message)
#                     message = message + "\n"
#                     print message
#                     call(["python", "slack.py", message, "service-plays"])
#                     c.execute("insert into temp.picks (mid) values (%s)", (midd,))
#                 else:
#                     print "already have a record of this message"
#             except Exception as e:
#                 print e
#     else:
#         print("Table with id 'propicks' not found.")

# # if table:
# #     # Iterate over each row in the table
# #     for row in table.find_all('tr'):
# #         # Extract and print each cell in the row
# #         cells = row.find_all('td')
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
#                 # if ("Zachary Cohen" in message) and ("TENNIS") in message and savepick != "":
#                 #     print "Querying Zachs pick through perplexity AI deep research"
#                 #     #call(["python", "perplexity.py", "Any hidden advantages in the match: " + savepick, fname])
#                 #     call(["bash", "gemini.sh", savepick])
#                 #     message = add_bold_encoding(message)
#                 if ("Dustin Swedelson" in message) or ("Jensen Lewis" in message):
#                     print "skipping Dustin and Jesnsen"
#                 else:
#                     call(["bash", "gemini.sh", savepick])
#                     message = add_bold_encoding(message)
#                 message = message + "\n"
#                 print message
#                 call(["python", "slack.py", message, "service-plays"])
#                 c.execute("insert into temp.picks (mid) values (%s)", (midd,))
#             else:
#                 print "already have a record of this message"
#         except Exception as e:
#             print e
# else:
#     print("Table with id 'propicks' not found.")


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
