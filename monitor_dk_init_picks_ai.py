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
from threading import Timer

os.environ.setdefault("PYTHON_BIN", sys.executable)

def env_timeout(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default

OPENAI_ANALYSIS_TIMEOUT = env_timeout("OPENAI_ANALYSIS_TIMEOUT", 900)
GEMINI_ANALYSIS_TIMEOUT = env_timeout("GEMINI_ANALYSIS_TIMEOUT", 1800)
CLAUDE_ANALYSIS_TIMEOUT = env_timeout("CLAUDE_ANALYSIS_TIMEOUT", 1800)



def add_bold_encoding(text, use_gemini=False):
    t = text
    pattern = r'2 unit'
    if re.search(pattern, text, re.IGNORECASE):
        t = t.replace('2 unit', ' *2 unit* ')
    pattern = r'Somich'
    if re.search(pattern, text, re.IGNORECASE):
        t = t.replace('Somich', '*Somich*')
    return t

def run_with_timeout(cmd, timeout_sec, cwd=None):
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd)
    timer = Timer(timeout_sec, proc.kill)
    try:
        timer.start()
        stdout, stderr = proc.communicate()
    finally:
        timer.cancel()
    return proc.returncode, stdout, stderr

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
    
    

def resolve_pick_slack_channel(sport_code, gameid="", pick=""):
    combined = f"{sport_code} {gameid} {pick}".upper()
    if "MLB" in combined or "BASEBALL" in combined:
        return "mlb"
    elif "TEN" in combined or "ATP" in combined or "WTA" in combined:
        return "tennis"
    elif "CFB" in combined or "NCAAF" in combined:
        return "cfb"
    elif "NFL" in combined:
        return "nfl"
    elif "NHL" in combined or "HOCKEY" in combined:
        return "hockey"
    elif "WNBA" in combined or "WNB" in combined:
        return "wnba"
    elif "NBA" in combined:
        return "nba"
    elif "CBB" in combined or "NCAAB" in combined:
        return "cbb"
    elif "UFC" in combined or "MMA" in combined or "BOX" in combined or "BOXING" in combined:
        return "ufc"
    elif "CBASE" in combined or "CBA" in combined:
        return "cbase"
    elif "SOC" in combined or "WORLD-CUP" in combined or "SOCCER" in combined or "WORLDCUP" in combined:
        return "worldcup"
    elif "OLY" in combined or "OLYMPICS" in combined:
        return "olympics"
    elif sport_code == "MAJOR":
        return "mlb"
    return "ai-service-plays"


def slack_ts_file_candidates(channel='ai-service-plays'):
    candidates = [f'slack-msg-ts-{channel}.txt', 'slack-msg-ts.txt']
    override_channel = os.getenv("SLACK_CHANNEL_OVERRIDE")
    if override_channel:
        candidates.append(f'slack-msg-ts-{override_channel}.txt')
        stripped_override = override_channel.lstrip('#')
        if stripped_override != override_channel:
            candidates.append(f'slack-msg-ts-{stripped_override}.txt')
    return list(dict.fromkeys(candidates))


def get_slack_message_ts(channel='ai-service-plays'):
    """Read the slack message ts saved by post_slack.py after a pick was posted."""
    # Try channel-specific files first, then fall back to generic/override files.
    for fname in slack_ts_file_candidates(channel):
        if os.path.isfile(fname):
            with open(fname) as f:
                parts = f.read().strip().split(':')
                if len(parts) == 2:
                    return parts[1]  # just the message ts portion
    return None

def clear_slack_message_ts(channel='ai-service-plays'):
    """Remove stale post_slack.py ts files before posting a new parent message."""
    for fname in slack_ts_file_candidates(channel):
        if os.path.isfile(fname):
            try:
                os.remove(fname)
            except OSError as exc:
                print(f"Error removing stale Slack ts file {fname}: {exc}")

def check_and_update_ratelimit(sport_code, timeout_sec=300):
    marker_file = f".last_{sport_code}_update"
    current_time = time.time()
    last_update = 0
    if os.path.exists(marker_file):
        last_update = os.path.getmtime(marker_file)
    if (current_time - last_update) > timeout_sec:
        with open(marker_file, "w") as f:
            f.write(str(current_time))
        return True
    else:
        print(f"Skipping {sport_code} split updates (last update < {timeout_sec//60}m ago)")
        return False
def get_time_until_start(date_str, time_str):
    if not date_str or not time_str:
        return None
    try:
        # Clean time_str: e.g. "4:10 PM ET" -> "4:10 PM"
        time_clean = time_str.replace("ET", "").strip()
        # Parse game datetime (assumed to be in ET, matching local system timezone)
        game_dt = dt.datetime.strptime(f"{date_str} {time_clean}", "%Y-%m-%d %I:%M %p")
        
        # Current local time (naive comparison since both are ET)
        now = dt.datetime.now()
        
        diff_minutes = (game_dt - now).total_seconds() / 60.0
        return diff_minutes
    except Exception as e:
        print(f"Error parsing game start time ({date_str} {time_str}): {e}")
        return None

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
            date_link = tr_row.find('a', class_='txt-color-blue')
            if date_link and date_link.has_attr('href') and 'eventdate=' in date_link['href']:
                date_str = date_link['href'].split('eventdate=')[-1]
                time_span = tr_row.find('span', class_='font-11')
                if time_span:
                    time_text = time_span.get_text(strip=True)
                    if time_text:
                        time_clean = re.sub(r'\s*(?:ET|EST|EDT)\s*$', '', time_text, flags=re.IGNORECASE).strip()
                        if time_clean:
                            try:
                                game_datetime = datetime.strptime(f"{date_str} {time_clean}", "%Y-%m-%d %I:%M %p")
                            except Exception as parse_err:
                                print(f"Error parsing game datetime: {parse_err}")

        # Append to our list if we successfully grabbed the gameid and pick
        if gameid and pick_text:
            extracted_data.append({
                'expert': expert_name,
                'gameid': gameid,
                'pick': pick_text,
                'outcome': outcome,
                'game_datetime': game_datetime,
                'date': date_str,
                'time': time_text,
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
    os.makedirs("selenium", exist_ok=True)
    filename = "selenium/dk-" + strdate + ".picks"
    if print_all:
        call([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/propicks/active/?", filename])
        call(["cp", filename + ".html", "todays_splits/vsin.picks.html"])
        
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
        query = "select mid, result, score_openai, score_gemini, slack_message_id, vsingameid, score_claude from temp.picks where mid = %s"

        try:
            message = item['expert']
            pick = item['pick']
            gameid = item['gameid']
            recorded_result = item.get('outcome')
            
            # Fetch/check game time
            game_datetime = item.get('game_datetime')
            if not game_datetime:
                try:
                    c.execute("select date from sports.data where dk_id = %s limit 1", (gameid,))
                    row_date = c.fetchone()
                    if row_date and row_date[0]:
                        game_datetime = row_date[0]
                except Exception as db_err:
                    print(f"Error fetching game date from DB: {db_err}")

            warning_text = ""
            if game_datetime:
                if game_datetime <= datetime.now() + dt.timedelta(minutes=30):
                    warning_text = " *Starting within 30 min! or less!*"

            skip_ai_expert = ("Dustin Swedelson" in message) or ("Jensen Lewis" in message)
            
            # Resolve sport code
            sport_code = "MAJOR"
            sport_md_map = {"CFB": "CFB.md", "SOC": "SOCCER.md", "TEN": "TEN.md", "UFC": "UFC.md"}
            for code in sport_md_map:
                if code in gameid.upper() or code in pick.upper():
                    sport_code = code
                    break
            
            print(("data id:", midd))
            c.execute(query, (int(midd),))
            row = c.fetchone()
            is_new = (row is None)
            is_passed = False
            if not is_new:
                c.execute(
                    "UPDATE temp.picks SET expert_name = %s, pick_text = %s, vsingameid = %s WHERE mid = %s",
                    (item['expert'], item['pick'], gameid, int(midd)),
                )
            
            if not is_new:
                openai_score = float(row[2]) if row[2] is not None else None
                gemini_score = float(row[3]) if row[3] is not None else None
                claude_score = float(row[6]) if (row and len(row) > 6 and row[6] is not None) else None
                is_passed = (openai_score == -99.0 or gemini_score == -99.0 or claude_score == -99.0)
                
                if is_passed:
                    print(f"mid={midd} is marked as PASS in DB; skipping retry/run.")
                    continue
                
                is_failed_pending_openai = (openai_score is None or (openai_score <= -1.0 and openai_score != -99.0))
                is_failed_pending_gemini = (gemini_score is None or (gemini_score <= -1.0 and gemini_score != -99.0))
                is_failed_pending_claude = (claude_score is None or (claude_score <= -1.0 and claude_score != -99.0))
                
                if recorded_result is not None or row[1] is not None:
                    if is_failed_pending_openai or is_failed_pending_gemini or is_failed_pending_claude:
                        print(
                            f"mid={midd} is already graded; skipping AI retry for missing provider scores"
                        )
                    is_failed_pending_openai = False
                    is_failed_pending_gemini = False
                    is_failed_pending_claude = False
            else:
                openai_score = None
                gemini_score = None
                claude_score = None
                is_failed_pending_openai = False
                is_failed_pending_gemini = False
                is_failed_pending_claude = False

            # Check time remaining until game starts
            time_until_start = get_time_until_start(item.get('date'), item.get('time'))
            print(f"Game starts in: {f'{time_until_start:.1f} minutes' if time_until_start is not None else 'Unknown'}")

            # Determine if analysis needs to run automatically
            should_run_analysis = False
            if is_new:
                # Run automatically if within 1 hour
                should_run_analysis = (time_until_start is not None and time_until_start <= 60.0)
            else:
                # Run pending automatically if within 30 minutes
                should_run_analysis = (is_failed_pending_openai or is_failed_pending_gemini or is_failed_pending_claude) and (time_until_start is not None and time_until_start <= 30.0)

            target_channel = resolve_pick_slack_channel(sport_code, gameid, item.get('pick') or '')

            if is_new or ((is_failed_pending_openai or is_failed_pending_gemini or is_failed_pending_claude) and should_run_analysis):
                if is_new:
                    message = message + " -- " + item['pick'] + warning_text
                    if skip_ai_expert:
                        print("skipping Dustin and Jensen")
                        clear_slack_message_ts(target_channel)
                        call([
                            sys.executable, "./post_slack.py",
                            "--expert-name", item['expert'],
                            "--pick-text", item['pick'],
                            "--game-time", item.get('time') or "N/A",
                            "--mid", str(midd),
                            "--game-id", gameid,
                            "--sport", sport_code,
                            target_channel
                        ])
                        slack_msg_ts = get_slack_message_ts(target_channel)
                        c.execute(
                            "insert into temp.picks (mid, expert_name, pick_text, score_openai, score_gemini, score_claude, slack_message_id, vsingameid) values (%s,%s,%s,%s,%s,%s,%s,%s)",
                            (int(midd), item['expert'], item['pick'], float(5), float(5), float(5), slack_msg_ts, gameid)
                        )
                        continue
                    
                    elif not should_run_analysis:
                        print("Game starts in > 60 minutes. Posting card with interactive buttons but skipping auto-analysis.")
                        clear_slack_message_ts(target_channel)
                        # Call post_slack.py to post the card with buttons
                        call([
                            sys.executable, "./post_slack.py",
                            "--expert-name", item['expert'],
                            "--pick-text", item['pick'],
                            "--game-time", item.get('time') or "N/A",
                            "--mid", str(midd),
                            "--game-id", gameid,
                            "--sport", sport_code,
                            target_channel
                        ])
                        slack_msg_ts = get_slack_message_ts(target_channel)
                        # Insert new pick record in DB with NULL scores (represented as None in Python)
                        c.execute(
                            "insert into temp.picks (mid, expert_name, pick_text, vsingameid, slack_message_id) values (%s,%s,%s,%s,%s)",
                            (int(midd), item['expert'], item['pick'], gameid, slack_msg_ts)
                        )
                        continue
                    
                    else:
                        print(f"Game starts in <= 60 minutes. Running automatic analysis for {gameid}")
                        clear_slack_message_ts(target_channel)
                        # Post standard block card
                        call([
                            sys.executable, "./post_slack.py",
                            "--expert-name", item['expert'],
                            "--pick-text", item['pick'],
                            "--game-time", item.get('time') or "N/A",
                            "--mid", str(midd),
                            "--game-id", gameid,
                            "--sport", sport_code,
                            target_channel
                        ])
                        slack_msg_ts = get_slack_message_ts(target_channel)
                        # Insert as pending analysis (score = -1)
                        c.execute("insert into temp.picks (mid, expert_name, pick_text, score_openai, score_gemini, score_claude, slack_message_id, vsingameid) values (%s,%s,%s,%s,%s,%s,%s,%s)", 
                                  (int(midd), item['expert'], item['pick'], float(-1), float(-1), float(-1), slack_msg_ts, gameid))
                else:
                    # Retry flow: retrieve existing timestamp and check if we should proceed
                    slack_msg_ts = row[4] if (row and len(row) > 4 and row[4] is not None) else None
                    if not should_run_analysis:
                        print("Pending retry is > 30 minutes from start. Skipping retry.")
                        continue
                        
                    print(f"Retrying failed/pending analysis run for {gameid} (within 30m start threshold) using existing slack_message_id {slack_msg_ts}")
                    if skip_ai_expert:
                        print("Skipping AI retry for skipped expert and marking provider scores neutral")
                        c.execute("UPDATE temp.picks SET score_openai = 5, score_gemini = 5, score_claude = 5 WHERE mid = %s", (int(midd),))
                        continue
                    if slack_msg_ts is None:
                        message = add_bold_encoding(f"{message} -- {item['pick']}{warning_text}")
                        print("Retry row has no Slack parent; posting a fresh parent message before AI replies")
                        clear_slack_message_ts(target_channel)
                        call([
                            sys.executable, "./post_slack.py",
                            "--expert-name", item['expert'],
                            "--pick-text", item['pick'],
                            "--game-time", item.get('time') or "N/A",
                            "--mid", str(midd),
                            "--game-id", gameid,
                            "--sport", sport_code,
                            target_channel
                        ])
                        slack_msg_ts = get_slack_message_ts(target_channel)
                        if slack_msg_ts:
                            c.execute("UPDATE temp.picks SET slack_message_id = %s WHERE mid = %s", (slack_msg_ts, int(midd)))
                        else:
                            print("Unable to capture Slack parent ts; model analysis will run without threaded Slack/score DB update")

                # Format slack_msg_ts to string with 6 decimal places if it's a float/number
                if slack_msg_ts is not None:
                    try:
                        slack_msg_ts = f"{float(slack_msg_ts):.6f}"
                    except Exception:
                        slack_msg_ts = str(slack_msg_ts)

                # Read the message ID saved by post_slack.py or retrieved from database
                print(f"slack message ID for AI thread: {slack_msg_ts}")
                gemini_args = [pick, midd, slack_msg_ts or ""]

                sport_md_map = {"CFB": "CFB.md", "SOC": "SOCCER.md", "TEN": "TEN.md", "UFC": "UFC.md"}
                filename = "selenium/dk-" + strdate + ".splits"
                if "TEN" in gameid:
                    sport_code = "TEN"
                    if check_and_update_ratelimit(sport_code):
                        call([sys.executable, "./monitor_dk_tennis.py", "print"])
                        call([sys.executable, "./pikkit_get_league.py", "--sport", "tennis", "--today"],stderr=subprocess.STDOUT)
                elif "CFB" in gameid:
                    sport_code = "CFB"
                elif "SOC" in gameid or "EPL" in gameid or "UCL" in gameid or "WC" in gameid:
                    sport_code = "SOC"
                    if check_and_update_ratelimit(sport_code):
                        call([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&sport=SOC&league=40253", filename])
                        call(["cp", filename + ".html", "todays_splits/SOC.EPL.html"])
                        call([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&sport=SOC&league=40817", filename])
                        call(["cp", filename + ".html", "todays_splits/SOC.UCL.html"])
                        call([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&sport=SOC&league=209533", filename])
                        call(["cp", filename + ".html", "todays_splits/SOC.WC.html"])
                        call([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=CIRCA&sport=WC", filename])
                        call(["cp", filename + ".html", "todays_splits/SOC.WC_CIRCA.html"])
                        call([sys.executable, "./pikkit_get_league.py", "--sport", "WORLDCUP", "--today"],stderr=subprocess.STDOUT)
                    
                elif "UFC" in gameid:
                    sport_code = "UFC"
                    if check_and_update_ratelimit(sport_code):
                        call([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&sport=UFC", filename])
                        call(["cp", filename + ".html", "todays_splits/UFC.splits.html"])
                        call([sys.executable, "./pikkit_get_league.py", "--sport", "ufc", "--today"], stderr=subprocess.STDOUT)
                elif "NBA" in gameid:
                    sport_code = "nba"
                    if check_and_update_ratelimit(sport_code):
                        call([sys.executable, "./pikkit_get_league.py", "--sport", "nba", "--today"],stderr=subprocess.STDOUT)
                        pass
                elif "CBB" in gameid:
                    sport_code = "cbb"
                    if check_and_update_ratelimit(sport_code):
                        call([sys.executable, "./pikkit_get_league.py", "--sport", "ncaam", "--today"],stderr=subprocess.STDOUT)
                        pass
                elif "NFL" in gameid:
                    sport_code = "nfl"
                    if check_and_update_ratelimit(sport_code):
                        call([sys.executable, "./pikkit_get_league.py", "--sport", "nfl", "--today"],stderr=subprocess.STDOUT)
                        pass
                elif "MLB" in gameid:
                    sport_code = "mlb"
                    if check_and_update_ratelimit(sport_code):
                        call([sys.executable, "./pikkit_get_league.py", "--sport", "mlb", "--today"],stderr=subprocess.STDOUT)
                        pass
                elif "NHL" in gameid:
                    sport_code = "nhl"
                    if check_and_update_ratelimit(sport_code):
                        call([sys.executable, "./pikkit_get_league.py", "--sport", "nhl", "--today"],stderr=subprocess.STDOUT)
                        pass
                elif "CBASE" in gameid:
                    sport_code = "ncaabaseball"
                    if check_and_update_ratelimit(sport_code):
                        call([sys.executable, "./pikkit_get_league.py", "--sport", "ncaabaseball", "--today"],stderr=subprocess.STDOUT)
                        pass
                else:
                    sport_code = "MAJOR"

                # Generate splits-free Fundamental + Blinded-KNN context from DB
                from fundamental_knn_helper import generate_game_fundamental_knn_context
                db_splits_file = generate_game_fundamental_knn_context(
                    c,
                    gameid,
                    strdate,
                    sport_code,
                    pick,
                    write_missing_context=True,
                )
                if db_splits_file:
                    gemini_args.append(db_splits_file)
                    print(f"Using DB-queried fundamental+KNN context: {db_splits_file}")
                else:
                    # An explicit non-MAJOR filename prevents provider wrappers
                    # from silently attaching the full-board files.
                    gemini_args.append("NO_DB_CONTEXT.md")
                    print(f"DB context generation failed for {gameid}; broad split files were not attached.")

                if "GOLF" in gameid:
                    print("skipping GOLF")
                    
                else:
                    try:
                        call([sys.executable, "./mdconvert.py"], stderr=subprocess.STDOUT)
                        #print("Syncing splits with GCS bucket...")
                        #call(["gcloud", "storage", "rsync", "./todays_splits", "gs://betsy-gpt-data/todays_splits", "--recursive"], stderr=subprocess.STDOUT)
                    except Exception as e:
                        print(f"Error running mdconvert.py {e}")
                    # Clean up any stale approval files before running the new cycle
                    for fpath in ["gemini/approval.md", "gemini/answer_approval.html", "claude/approval.md", "claude/answer_approval.html", "approval.md", "answer_approval.html"]:
                        if os.path.exists(fpath):
                            try:
                                os.remove(fpath)
                            except Exception as ex:
                                print(f"Error removing stale file {fpath}: {ex}")

                    if is_failed_pending_openai or is_new:
                        cmd = ["bash", "openai-business-v2.sh"] + gemini_args
                        returncode, stdout, stderr = run_with_timeout(cmd, OPENAI_ANALYSIS_TIMEOUT, cwd="openai/")
                        if returncode is None:
                            print("Process openai-business killed due to timeout.")
                        else:
                            if stdout:
                                print(stdout.decode(errors="replace"))
                            if stderr:
                                print(stderr.decode(errors="replace"))
                            if returncode != 0:
                                print(
                                    "OpenAI analysis failed. Stopping pick processing this cycle "
                                    "so remaining picks can retry next run."
                                )
                                if openai_score is None:   
                                    openai_score_sub = -1
                                else:
                                    openai_score_sub = openai_score - 1
                                if slack_msg_ts and is_new:
                                    call([
                                        "./post_slack.py",
                                        "OpenAI analysis failed, will retry next run pausing to avoid rate-limiting",
                                        "--reply-to",
                                        str(slack_msg_ts),
                                        "--score",
                                        float(openai_score_sub),
                                        "--update-score-db-openai"
                                    ])
                                    time.sleep(20)

                    if is_failed_pending_gemini or is_new:
                        cmd = ["bash", "gemini3-free-v2.sh"] + gemini_args
                        returncode, stdout, stderr = run_with_timeout(cmd, GEMINI_ANALYSIS_TIMEOUT, cwd="gemini/")
                        if returncode is None:
                            print("Process gemini3-free killed due to timeout.")
                        else:
                            if stdout:
                                print(stdout.decode(errors="replace"))
                            if stderr:
                                print(stderr.decode(errors="replace"))
                            if returncode != 0:
                                print(
                                    "Gemini3-Flash analysis failed, waiting some time to retry"
                                )
                                if gemini_score is None:
                                    gemini_score_sub = -1
                                else:
                                    gemini_score_sub = gemini_score - 1
                                if slack_msg_ts and is_new:
                                    call([
                                        "./post_slack.py",
                                        "Gemini3-Flash analysis failed, will retry next run pausing to avoid rate-limiting",
                                        "--reply-to",
                                        str(slack_msg_ts),
                                        "--score",
                                        float(gemini_score_sub),
                                        "--update-score-db-gemini"
                                    ])
                                    time.sleep(20)

                    if is_failed_pending_claude or is_new:
                        cmd = ["bash", "claude-agy-v2.sh"] + gemini_args
                        returncode, stdout, stderr = run_with_timeout(cmd, CLAUDE_ANALYSIS_TIMEOUT, cwd="claude/")
                        if returncode is None:
                            print("Process claude-agy killed due to timeout.")
                        else:
                            if stdout:
                                print(stdout.decode(errors="replace"))
                            if stderr:
                                print(stderr.decode(errors="replace"))
                            if returncode != 0:
                                print(
                                    "Claude-3.5-Sonnet analysis failed, waiting some time to retry"
                                )
                                if claude_score is None:
                                    claude_score_sub = -1
                                else:
                                    claude_score_sub = claude_score - 1
                                if slack_msg_ts and is_new:
                                    call([
                                        "./post_slack.py",
                                        "Claude-3.5-Sonnet analysis failed, will retry next run pausing to avoid rate-limiting",
                                        "--reply-to",
                                        str(slack_msg_ts),
                                        "--score",
                                        float(claude_score_sub),
                                        "--update-score-db-claude"
                                    ])
                                    time.sleep(20)
                    

                    # Clean up temporary DB splits file if created
                    if db_splits_file:
                        try:
                            os.remove(f"./todays_splits/{db_splits_file}")
                            print(f"Cleaned up temporary splits file: {db_splits_file}")
                        except Exception as e:
                            print(f"Error removing temporary splits file: {e}")

                    # Rate limit sleep to prevent hitting limits and overspending
                    time.sleep(2)

                    # Check if the model provider returned a rate-limit/overload response.
                    # If so, stop processing picks this cycle — don't mark the remaining
                    # picks as seen so they'll be retried when Gemini recovers.
                    approval_path = "gemini/approval.md"
                    if os.path.isfile(approval_path):
                        with open(approval_path) as af:
                            approval_contents = af.read()
                        if "Resources Exhausted" in approval_contents or "429" in approval_contents or "Please try again later" in approval_contents:
                            print("GEmini3-Flash is overloaded or rate-limited (429/Resources Exhausted). "
                                "Stopping pick processing this cycle — remaining picks will retry next cycle.")
                            # Post notice in the thread of the pick that triggered the overload
                            if slack_msg_ts:
                                call([sys.executable, "./post_slack.py", "Gemini3-Flash is rate-limited, will retry in ~10m", "--reply-to", str(slack_msg_ts)])
                            break
            else:
                print("already have a record and result of this message")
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
                        call([sys.executable, "./post_slack.py", "", target_channel, "--reply-to", str_ts, "--result", str(t)])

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
#                 call(["./slack.py", message, "ai-gemini"])
#                 c.execute("insert into temp.picks (mid) values (%s)", (midd,))
#             else:
#                 print("already have a record of this message")
#         except Exception as e:
#             print(e)

#     except Exception as e:
#         print("Error processing pick:", e)
#         continue
