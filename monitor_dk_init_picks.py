#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#from asyncio.unix_events import _UnixSelectorEventLoop
from bs4 import BeautifulSoup
import re
import urllib.parse
import datetime as dt
from datetime import datetime
import psycopg2
import sys
import os
import gzip
import time
import hashlib
import subprocess

def add_bold_encoding(text, use_gemini=False):
    t = text
    pattern = r'2 unit'
    if re.search(pattern, text, re.IGNORECASE):
        t = t.replace('2 unit', ' *2 unit* ')
    pattern = r'Somich'
    if re.search(pattern, text, re.IGNORECASE):
        t = t.replace('Somich', '*Somich*')
    return t

def score_game_gemini(text, use_gemini=True):
    file_path = "approval.md"
    #gemini_path = "gemini-link.txt"

    if os.path.isfile(file_path) and use_gemini:
        with open(file_path, "r") as f:
            contents = f.read()

        # Try to pull the exact numeric score, e.g. "8.5/10" or "9/10"
        score_match = re.search(r'(\d+(?:\.\d+)?)\s*/\s*10', contents)
        score = float(score_match.group(1)) if score_match else None

        if "MAD_GOOD_BET" in contents:
            print("approved")
            if score is not None:
                print(f"score: {score}/10")
                return score
            else:
                return -1 # fallback if no X/10 found
        elif "VERY_BAD_BET" in contents:
            print("not approved")
            if score is not None:
                print(f"score: {score}/10")
                return score  # will be < 5, triggering 👎
        elif score is None or ("Please try again later" in contents and "429" in contents) or "Resources Exhausted" in contents:
            return -1
        elif score is not None:
            print("neutral")
            return(score)
    else:
        # File does not exist
        print("no approval.md")
        return -1
   
   

def get_slack_message_ts(channel='ai-service-plays'):
    """Read the slack message ts saved by post_slack.py after a pick was posted."""
    # Try channel-specific file first, then fall back to generic
    for fname in [f'slack-msg-ts-{channel}.txt', 'slack-msg-ts.txt']:
        if os.path.isfile(fname):
            with open(fname) as f:
                parts = f.read().strip().split(':')
                if len(parts) == 2:
                    return parts[1]  # just the message ts portion
    return None


def extract_picks_with_experts(file_path):
    # Open and read the HTML file
    with gzip.open(file_path, 'rb') as fp:
        html_content = fp.read()

    # Parse the HTML using BeautifulSoup
    soup = BeautifulSoup(html_content, 'html.parser')
    
    extracted_data = []

    pp_rows = soup.select('tr.pp-row, div.pp-pcard')
    if pp_rows:
        for tr_row in pp_rows:
            for tag_el in tr_row.select('.pp-play .pp-tag'):
                tag_el.decompose()
            pick_a_tag = (
                tr_row.select_one('a.pick[href*="gameid="]')
                or tr_row.select_one('.pp-play a[href*="gameid="]')
                or tr_row.select_one('.pp-when a[href*="gameid="]')
            )
            gameid = ''
            if pick_a_tag and pick_a_tag.get('href'):
                parsed_url = urllib.parse.urlparse(pick_a_tag['href'])
                query_params = urllib.parse.parse_qs(parsed_url.query)
                gameid = query_params.get('gameid', [''])[0]
            play_div = tr_row.select_one('.pp-play')
            pick_text = play_div.get_text(' ', strip=True) if play_div else (pick_a_tag.get_text(strip=True) if pick_a_tag else '')
            expert_a_tag = tr_row.select_one('a[href*="vsinexpertid="]')
            expert_name = expert_a_tag.get_text(strip=True) if expert_a_tag else "Unknown Expert"
            outcome = None
            res_el = tr_row.select_one('.pp-side .res, .head .res')
            if res_el:
                res_txt = res_el.get_text(strip=True).upper()
                if 'WIN' in res_txt:
                    outcome = True
                elif 'LOSS' in res_txt:
                    outcome = False
            if gameid and pick_text:
                extracted_data.append({
                    'expert': expert_name,
                    'gameid': gameid,
                    'pick': pick_text,
                    'outcome': outcome,
                })
        return extracted_data

    # Find all anchor <a> tags that have an 'href' containing 'gameid='
    for pick_a_tag in soup.find_all('a', href=lambda href: href and 'gameid=' in href):
        href = pick_a_tag['href']
        
        # Parse the URL to cleanly extract the gameid value
        parsed_url = urllib.parse.urlparse(href)
        query_params = urllib.parse.parse_qs(parsed_url.query)
        gameid = query_params.get('gameid', [''])[0]
        
        # Extract the text inside the <a> tag for the pick
        pick_text = pick_a_tag.get_text(strip=True)
        
        # Find the nearest preceding <a> tag that contains 'vsinexpertid=' for the expert's name
        expert_a_tag = pick_a_tag.find_previous('a', href=lambda h: h and 'vsinexpertid=' in h)
        expert_name = expert_a_tag.get_text(strip=True) if expert_a_tag else "Unknown Expert"
        
        # Look for a WIN/LOSS outcome in the same <tr class="double-border"> row.
        # The outcome div lives in the first <td> of that row and has class
        # 'box_highlight_for'.  cell-highlight4 = WIN, cell-highlight3 = LOSS.
        # If the game hasn't finished yet the div is absent — we leave outcome as None.
        outcome = None
        tr_row = pick_a_tag.find_parent('tr', class_='double-border')
        if tr_row:
            result_div = tr_row.find('div', class_='box_highlight_for')
            if result_div:
                result_text = result_div.get_text(strip=True).upper()
                if 'WIN' in result_text:
                    outcome = True
                elif 'LOSS' in result_text:
                    outcome = False

        # Append to our list if we successfully grabbed the gameid and pick
        if gameid and pick_text:
            extracted_data.append({
                'expert': expert_name,
                'gameid': gameid,
                'pick': pick_text,
                'outcome': outcome,
            })

    return extracted_data

if __name__ == "__main__":
    # Define the target file
    try:
        conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
    except Exception as e:
        print(("I am unable to connect to the database:", e))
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
        call(["./test_dk_gz_cookie.py", "https://data.vsin.com/propicks/active/?", filename])
        call(["cp", filename + ".html", "todays_splits/vsin.picks.html"])
        try:
            call(["./mdconvert.py"], stderr=subprocess.STDOUT)
            #call(["gcloud", "storage", "rsync", "./todays_splits", "gs://betsy-data/todays_splits", "--recursive"], stderr=subprocess.STDOUT)   
            call(["./upload_splits_to_drive.py"])
        except Exception as e:
            print(("gcloud storage cp failed:", e))
            try:
                call(["./copy_todays_files.py"], stderr=subprocess.STDOUT)
            except Exception as e:
                print(("copy_todays_files.py failed:", e))
        
    #time.sleep(10)
    html_file = filename + ".html.gz"
    
    # Run the extraction
    results = extract_picks_with_experts(html_file)
    
    # Print the results to the console
    print((f"Total picks found: {len(results)}\n" + "-"*50))
    for index, item in enumerate(results, start=1):
        print(f"Pick {index}:")
        print(f"Expert  : {item['expert']}")
        print(f"Game ID : {item['gameid']}")
        print(f"Pick    : {item['pick']}")
        print(("-" * 50))
    
        # Build a unique ID by hashing gameid + expert + pick text.
        # Using raw gameid digits[:7] collides for all same-day same-sport games
        # (e.g. 20260409NBA00072 and 20260409NBA00081 both → 2026040).
        composite = '{}{}{}'.format(item['gameid'], item['expert'], item['pick'])
        midd = hashlib.md5(composite.encode('utf-8')).hexdigest()
        midd = "".join(c for c in midd if c.isdigit())[:7]
        query = "select mid from temp.picks where mid = %s"

        try:
            message = item['expert']
            pick = item['pick']
            gameid = item['gameid']
            print(("data id:", midd))
            c.execute(query, (int(midd),))
            row = c.fetchone()
            if c.rowcount == 0:
                outcome = item.get('outcome')
                # If the game has now finished, update the won column
                if outcome is not None:
                    c.execute(
                        "UPDATE temp.picks SET result = %s WHERE mid = %s",
                        (outcome, int(midd))
                    )
                    print(f"Updated mid={midd} result={outcome}")
                else:
                    message = message + " -- " + item['pick']
                    if ("Dustin Swedelson" in message) or ("Jensen Lewis" in message) or ("Will Hill" in message) or ("Wes Reynolds" in message):
                        print("skipping Dustin and Jensen")
                        message = add_bold_encoding(message, False)
                        print(f"printing to slack: {message}")
                        call(["./post_slack.py", message, "ai-service-plays"])
                        c.execute("insert into temp.picks (mid) values (%s)", (int(midd),))
                    else:
                        print(f"run gemini for {gameid}")
                        # Post the pick first (no score/reactions yet — Gemini will add them after analysis)
                        message = add_bold_encoding(message)
                        print(f"printing to slack: {message}")
                        call(["./post_slack.py", message, "ai-service-plays"])
                        c.execute("insert into temp.picks (mid,score) values (%s,%s)", (int(midd), float(-1)))

                        # Read the message ID saved by post_slack.py
                        slack_msg_ts = get_slack_message_ts()
                        print(f"slack message ID for Gemini thread: {slack_msg_ts}")
                        gemini_args = [pick, midd] + ([slack_msg_ts] if slack_msg_ts else [])

                        # Run Gemini — shell script calls post_slack.py $MESSAGE_ID to reply in thread
                        if "TEN" in gameid:
                            print("TEN")
                            call(["bash", "gemini3_ten310.sh"] + gemini_args, cwd="gemini/", stderr=subprocess.STDOUT)
                        elif "CBASE" in gameid:
                            print("CBASE")
                            call(["bash", "gemini3_cbase310.sh"] + gemini_args, cwd="gemini/", stderr=subprocess.STDOUT)
                        elif "UFCf" in gameid:
                            print("UFC")
                            call(["bash", "gemini3_ufc310.sh"] + gemini_args, cwd="gemini/", stderr=subprocess.STDOUT)
                        elif "MLB" in gameid:
                            print("MLB")
                            call(["bash", "gemini3_major310.sh"] + gemini_args, cwd="gemini/", stderr=subprocess.STDOUT)
                        elif "NBA" in gameid:
                            print("NBA")
                            call(["bash", "gemini3_major310.sh"] + gemini_args, cwd="gemini/", stderr=subprocess.STDOUT)
                        elif "NHL" in gameid:
                            print("NHL")
                            call(["bash", "gemini3_major310.sh"] + gemini_args, cwd="gemini/", stderr=subprocess.STDOUT)
                        elif "NFL" in gameid:
                            print("NFL")
                            call(["bash", "gemini3_major310.sh"] + gemini_args, cwd="gemini/", stderr=subprocess.STDOUT)
                        elif "GOLF" in gameid:
                            print("skipping GOLF")
                            #call(["bash", "gemini3_golf310.sh"] + gemini_args, cwd="gemini/", stderr=subprocess.STDOUT)
                        else:
                            print("other")
                            call(["bash", "gemini3_test310.sh"] + gemini_args, cwd="gemini/", stderr=subprocess.STDOUT)

                        # Check if Gemini returned a 529 / Resources Exhausted response.
                        # If so, stop processing picks this cycle — don't mark the remaining
                        # picks as seen so they'll be retried when Gemini recovers.
                        approval_path = "gemini/approval.md"
                        if os.path.isfile(approval_path):
                            with open(approval_path) as af:
                                approval_contents = af.read()
                            if "Resources Exhausted" in approval_contents or "429" in approval_contents or "Please try again later" in approval_contents:
                                print("⚠️  Gemini is overloaded (429/Resources Exhausted). "
                                    "Stopping pick processing this cycle — remaining picks will retry next cycle.")
                                # Post notice in the thread of the pick that triggered the overload
                                if slack_msg_ts:
                                    call(["./post_slack.py", "😴 Gemini is tired, will retry in ~10m", "--reply-to", str(slack_msg_ts)])
                                break
            else:
                print("already have a record of this message")

        except Exception as e:
            print(e)




# fname = "django/sports/templates/sports/tennis-" + strdate + ".html"
# table = soup.find('table', class_='mb-0')

# query = "select mid from temp.picks where mid = %s"

# # Each pick card is an <a class="fw-bold txt-color-vsinred"> (the handicapper name link)
# handicapper_links = soup.find_all('div', class_='card-body')

# current_time = datetime.now()
# print("Current Time: {}".format(current_time.strftime('%Y-%m-%d %H:%M:%S')))
# print("--- Processing Picks for Today Only ---\n")
# print(f"Found {len(handicapper_links)} handicapper links")

# for link in handicapper_links:
#     try:
#         # The HTML nests each pick inside a <div class="row"> which contains:
#         #   - <div class="col-xl-8"> → card → table → name/handicapper row
#         #   - <tr class="double-border"> → the actual pick row
#         # Both are direct children of the same row div.
#         row_div = link.find_parent('div', class_='row')

#         if not row_div:
#             continue

#         pick_row = row_div.find('tr', class_='double-border')
#         if not pick_row:
#             continue

#         # Find the calendar link to extract the eventdate
#         date_link = pick_row.find('a', class_='txt-color-blue')
#         if not (date_link and date_link.has_attr('href') and 'eventdate=' in date_link['href']):
#             continue

#         date_str = date_link['href'].split('eventdate=')[-1]
#         game_date = datetime.strptime(date_str, '%Y-%m-%d')

#         # Only process today or future picks
#         if game_date.date() < current_time.date():
#             continue

#         # Extract handicapper name
#         name = link.text.strip()

#         # The pick text is in the last <span class="fw-bold"> inside the pick row
#         pick_spans = pick_row.find_all('span', class_='fw-bold')
#         if not pick_spans:
#             continue
#         pickspan = len(pick_spans) - 1
#         pick = pick_spans[pickspan].text.strip()

#         unique_id = None
#         pick_link_tag = pick_spans[pickspan].find_parent('a')
#         expert_id = ""
#         full_game_id = ""

#         if pick_link_tag and pick_link_tag.has_attr('href') and 'gameid=' in pick_link_tag['href']:
#             full_game_id = pick_link_tag['href'].split('gameid=')[-1]
#             print("full_game_id:", full_game_id)
#             unique_id = full_game_id
#             digits_only = "".join(char for char in unique_id if char.isdigit())
#         else:
#             # Fallback: build composite ID from expert ID + timestamp + pick text
#             timestamp_span = row_div.find('span', class_='txt-color-blue')
#             # link is the <a> tag so .get('href') works fine
#             expert_id = link.get('href', '').split('vsinexpertid=')[-1]
#             timestamp = timestamp_span.text.strip() if timestamp_span else ""
#             composite_string = '{}{}{}'.format(expert_id, timestamp, pick)
#             unique_id = hashlib.md5(composite_string.encode('utf-8')).hexdigest()
#             digits_only = "".join(char for char in unique_id if char.isdigit())

#         print('ID: {}: {}'.format(name, pick))

#         try:
#             message = name
#             midd = digits_only[:7]
#             print("data id:", midd)
#             c.execute(query, (int(midd),))
#             row = c.fetchone()
#             if c.rowcount == 0:
#                 message = message + " -- " + pick
#                 if ("Dustin Swedelson" in message) or ("Jensen Lewis" in message) or ("Will Hill" in message) or ("Wes Reynolds" in message):
#                     print("skipping Dustin and Jensen")
#                 else:
#                     print("run gemini")
#                     if "TEN" in full_game_id:
#                         call(["bash", "gemini3_ten310.sh", pick, midd], cwd="gemini/")
#                     elif "CBASE" in full_game_id:
#                         call(["bash", "gemini3_cbase310.sh", pick, midd], cwd="gemini/")
#                     elif "MLB" in full_game_id:
#                         call(["bash", "gemini3_major310.sh", pick, midd], cwd="gemini/")
#                     elif "NBA" in full_game_id:
#                         call(["bash", "gemini3_major310.sh", pick, midd], cwd="gemini/")
#                     elif "NHL" in full_game_id:
#                         call(["bash", "gemini3_major310.sh", pick, midd], cwd="gemini/")
#                     elif "NFL" in full_game_id:
#                         call(["bash", "gemini3_major310.sh", pick, midd], cwd="gemini/")
#                     else:
#                         call(["bash", "gemini3_test310.sh", pick, midd], cwd="gemini/")
#                     message = add_bold_encoding(message)
#                 message = message + "\n"
#                 print(message)
#                 call(["./slack.py", message, "ai-ai-service-plays"])
#                 c.execute("insert into temp.picks (mid) values (%s)", (midd,))
#             else:
#                 print("already have a record of this message")
#         except Exception as e:
#             print(e)

#     except Exception as e:
#         print("Error processing pick:", e)
#         continue
