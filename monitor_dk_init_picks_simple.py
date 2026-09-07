#!/usr/bin/env python3
# -*- coding: utf-8 -*-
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

def clear_slack_message_ts(channel='ai-service-plays'):
    """Remove stale post_slack.py ts files before posting a new parent message."""
    for fname in [f'slack-msg-ts-{channel}.txt', 'slack-msg-ts.txt']:
        if os.path.isfile(fname):
            try:
                os.remove(fname)
            except OSError as exc:
                print(f"Error removing stale Slack ts file {fname}: {exc}")

def extract_picks_with_experts(file_path):
    # Open and read the HTML file
    with gzip.open(file_path, 'rb') as fp:
        html_content = fp.read()

    # Parse the HTML using BeautifulSoup
    soup = BeautifulSoup(html_content, 'html.parser')
    
    extracted_data = []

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
        game_datetime = None
        tr_row = pick_a_tag.find_parent('tr', class_='double-border')
        if tr_row:
            result_div = tr_row.find('div', class_='box_highlight_for')
            if result_div:
                result_text = result_div.get_text(strip=True).upper()
                if 'WIN' in result_text:
                    outcome = True
                elif 'LOSS' in result_text:
                    outcome = False

            # Extract game datetime from the card
            date_link = tr_row.find('a', href=lambda h: h and 'eventdate=' in h)
            if date_link:
                date_str = date_link['href'].split('eventdate=')[-1].strip()
                time_span = tr_row.find('span', class_='font-11')
                time_text = time_span.get_text(strip=True) if time_span else ""
                time_clean = re.sub(r'\s*(?:ET|EST|EDT)\s*$', '', time_text, flags=re.IGNORECASE).strip()
                if date_str and time_clean:
                    try:
                        game_datetime = datetime.strptime(f"{date_str} {time_clean}", "%Y-%m-%d %I:%M %p")
                    except Exception as parse_err:
                        print(f"Error parsing game datetime: {parse_err}")

                # Date-only fallback if start time is not specified in the HTML (e.g. tennis)
                if not game_datetime and date_str:
                    try:
                        game_datetime = datetime.strptime(date_str, "%Y-%m-%d")
                    except Exception:
                        pass

        # Fallback: parse date from gameid prefix (e.g. 20260906CFB...)
        if not game_datetime and gameid and len(gameid) >= 8 and gameid[:8].isdigit():
            try:
                game_datetime = datetime.strptime(gameid[:8], "%Y%m%d")
            except Exception:
                pass

        # Append to our list if we successfully grabbed the gameid and pick
        if gameid and pick_text:
            extracted_data.append({
                'expert': expert_name,
                'gameid': gameid,
                'pick': pick_text,
                'outcome': outcome,
                'game_datetime': game_datetime,
            })

    return extracted_data

if __name__ == "__main__":
    # Define the target file
    try:
        pghost = os.environ.get("PGHOST", "localhost")
        pgport = os.environ.get("PGPORT", "5432")
        pguser = os.environ.get("PGUSER", "postgres")
        pgdb = os.environ.get("PGDATABASE", "sports")
        conn = psycopg2.connect(f"dbname='{pgdb}' user='{pguser}' host='{pghost}' port='{pgport}'")
    except Exception as e:
        print("I am unable to connect to the database:", e)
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
    os.makedirs("selenium", exist_ok=True)
    filename = "selenium/dk-" + strdate + ".picks"
    
    if print_all:
        call([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/propicks/active/?", filename])
        call(["cp", filename + ".html", "todays_splits/vsin.picks.html"])
        
    html_file = filename + ".html.gz"
    
    if not os.path.exists(html_file):
        print(f"Html file {html_file} does not exist. Exiting.")
        exit(0)

    # Run the extraction
    results = extract_picks_with_experts(html_file)
    
    # Print the results to the console
    print(f"Total picks found: {len(results)}\n" + "-"*50)
    for index, item in enumerate(results, start=1):
        print(f"Pick {index}:")
        print(f"Expert  : {item['expert']}")
        print(f"Game ID : {item['gameid']}")
        print(f"Pick    : {item['pick']}")
        print("-" * 50)
    
        # Build a unique ID by hashing gameid + expert + pick text.
        composite = '{}{}{}'.format(item['gameid'], item['expert'], item['pick'])
        midd = hashlib.md5(composite.encode('utf-8')).hexdigest()
        midd = "".join(c for c in midd if c.isdigit())[:7]
        query = "select mid, result, slack_message_id from temp.picks where mid = %s"

        try:
            message = item['expert']
            pick = item['pick']
            gameid = item['gameid']
            recorded_result = item.get('outcome')
            game_datetime = item.get('game_datetime')
            
            warning_text = ""
            if game_datetime and game_datetime.time() != datetime.min.time():
                if game_datetime <= datetime.now() + dt.timedelta(minutes=30):
                    warning_text = " *Starting within 30 min! or less!*"

            print("data id:", midd)
            c.execute(query, (int(midd),))
            row = c.fetchone()
            is_new = (row is None)

            if is_new:
                message = message + " -- " + item['pick'] + warning_text
                message = add_bold_encoding(message)
                print(f"printing to slack: {message}")
                clear_slack_message_ts()
                call([sys.executable, "./post_slack.py", message, "ai-service-plays"])
                slack_msg_ts = get_slack_message_ts()
                
                db_ts = None
                if slack_msg_ts is not None:
                    try:
                        db_ts = float(slack_msg_ts)
                    except Exception:
                        pass
                
                c.execute(
                    "insert into temp.picks (mid, slack_message_id) values (%s,%s)",
                    (int(midd), db_ts)
                )
            else:
                print("already have a record of this message")
                outcome = item.get('outcome')
                # If the game has now finished, update the won column
                if row[1] != outcome:
                    print(f"recorded outcome is different than real outcome for mid={midd}, {item['expert']} {item['pick']}: {row[1]} vs {outcome}")
                if outcome is not None and row[1] is None:
                    c.execute(
                        "UPDATE temp.picks SET result = %s WHERE mid = %s returning slack_message_id",
                        (outcome, int(midd))
                    )
                    o_row = c.fetchone()
                    slack_message_id = o_row[0] if o_row and o_row[0] is not None else 0
                    t = 0
                    if outcome:
                        t = 1
                    else:
                        t = -1
                    print(f"Updated mid={midd} result={outcome}, slack_message_id={slack_message_id}")
                    if slack_message_id > 0:
                        # Convert float to exactly 6 decimal places to ensure Slack API accepts it
                        str_ts = f"{slack_message_id:.6f}"
                        call([sys.executable, "./post_slack.py", "", "ai-service-plays", "--reply-to", str_ts, "--result", str(t)])

        except Exception as e:
            print("Error processing pick:", e)
