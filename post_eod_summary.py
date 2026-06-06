#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import sys
import gzip
import datetime as dt
from datetime import datetime
import hashlib
import urllib.parse
import argparse
import psycopg2
from bs4 import BeautifulSoup
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

# Configuration
SLACK_TOKEN = "xoxb-624891322981-10905874634738-fnf6yNN1XlC4ImKwnz6pQYXJ"
DEFAULT_CHANNEL = "ai-service-plays"

SPORT_EMOJIS = {
    "MLB": "⚾ MLB",
    "NBA": "🏀 NBA",
    "WNB": "🏀 WNBA",
    "CBB": "🏀 CBB",
    "CFB": "🏈 CFB",
    "NFL": "🏈 NFL",
    "NHL": "🏒 NHL",
    "UFC": "🥊 UFC",
    "TEN": "🎾 TEN",
    "SOC": "⚽ SOC",
    "CBA": "⚾ CBASE"
}

def extract_picks_from_html(file_path):
    """Parses vsin html.gz pick file to retrieve expert name and pick text for joining."""
    if not os.path.exists(file_path):
        print(f"Warning: HTML file not found: {file_path}")
        return {}

    try:
        with gzip.open(file_path, 'rb') as fp:
            html_content = fp.read()
    except Exception as e:
        print(f"Error reading {file_path}: {e}")
        return {}

    soup = BeautifulSoup(html_content, 'html.parser')
    extracted_data = {}

    for pick_a_tag in soup.find_all('a', href=lambda href: href and 'gameid=' in href):
        href = pick_a_tag['href']
        parsed_url = urllib.parse.urlparse(href)
        query_params = urllib.parse.parse_qs(parsed_url.query)
        gameid = query_params.get('gameid', [''])[0]
        pick_text = pick_a_tag.get_text(strip=True)

        expert_a_tag = pick_a_tag.find_previous('a', href=lambda h: h and 'vsinexpertid=' in h)
        expert_name = expert_a_tag.get_text(strip=True) if expert_a_tag else "Unknown Expert"

        if gameid and pick_text:
            # Build unique ID using hashing logic from monitor_dk_init_picks_ai.py
            composite = '{}{}{}'.format(gameid, expert_name, pick_text)
            midd = hashlib.md5(composite.encode('utf-8')).hexdigest()
            midd = "".join(c for c in midd if c.isdigit())[:7]
            try:
                extracted_data[int(midd)] = {
                    'expert': expert_name,
                    'pick': pick_text,
                    'gameid': gameid
                }
            except ValueError:
                pass

    return extracted_data

def format_record(wins, losses):
    return f"{wins}-{losses}"

def format_pct(wins, losses):
    total = wins + losses
    if total == 0:
        return "0.0%"
    return f"{(wins / total) * 100:.1f}%"

def get_stats_row(picks, condition):
    wins = 0
    losses = 0
    pending = 0
    for p in picks:
        if condition(p):
            if p['result'] is True:
                wins += 1
            elif p['result'] is False:
                losses += 1
            else:
                pending += 1
    total = wins + losses + pending
    return wins, losses, pending, total

def main():
    parser = argparse.ArgumentParser(description="Generate and post end of day picks summary to Slack")
    parser.add_argument('--date', type=str, default=None, help="Date in YYYY-MM-DD format (defaults to today)")
    parser.add_argument('--dry-run', action='store_true', help="Print the summary to stdout instead of posting to Slack")
    args = parser.parse_args()

    # Determine targeted date
    if args.date:
        target_date_str = args.date
    else:
        target_date_str = datetime.now().strftime("%Y-%m-%d")

    print(f"Generating End-Of-Day picks summary for: {target_date_str}")

    # 1. Extract pick details from gzip html file
    html_file = f"selenium/dk-{target_date_str}.picks.html.gz"
    html_picks = extract_picks_from_html(html_file)
    print(f"Extracted {len(html_picks)} picks from HTML file.")

    # 2. Connect to database and retrieve today's picks records
    try:
        conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
        cursor = conn.cursor()
    except Exception as e:
        print(f"Database connection error: {e}")
        sys.exit(1)

    query = """
        SELECT mid, result, score_openai, score_gemini, average_score, vsingameid, sport
        FROM temp.picks
        WHERE created_at::date = %s
    """
    try:
        cursor.execute(query, (target_date_str,))
        rows = cursor.fetchall()
    except Exception as e:
        print(f"Database query error: {e}")
        conn.close()
        sys.exit(1)

    print(f"Retrieved {len(rows)} picks from the database.")
    if not rows:
        print("No picks recorded in the database for this date. Exiting.")
        conn.close()
        return

    # Process records
    db_picks = []
    for row in rows:
        mid, result, score_openai, score_gemini, average_score, vsingameid, sport = row
        
        # Determine sport code (using fallback parsing if db column is null)
        if not sport and vsingameid:
            import re
            m = re.search(r'([A-Za-z]+)', vsingameid)
            sport = m.group(1).upper()[:3] if m else None
            
        # Leave sport out if it wasn't present
        if not sport:
            continue
            
        sport = sport.upper()
        
        # Enrich with parsed HTML details
        details = html_picks.get(mid, {})
        expert = details.get('expert', 'Unknown Expert')
        pick_text = details.get('pick', 'Unknown Pick')
        
        db_picks.append({
            'mid': mid,
            'result': result,
            'score_openai': score_openai if score_openai is not None else -1.0,
            'score_gemini': score_gemini if score_gemini is not None else -1.0,
            'average_score': average_score if average_score is not None else -1.0,
            'vsingameid': vsingameid,
            'sport': sport,
            'expert': expert,
            'pick': pick_text
        })

    conn.close()

    # 3. Calculate metrics for the markdown table
    categories = [
        ("🔵 OpenAI >= 7 (👍)", lambda p: p['score_openai'] >= 7.5),
        ("🔵 OpenAI >= 5.5", lambda p: p['score_openai'] >= 5.5),
        ("🔵 OpenAI < 5.5", lambda p: p['score_openai'] >= 0.0 and p['score_openai'] < 5.5),
        ("🔵 OpenAI <= 3 (👎)", lambda p: p['score_openai'] >= 0.0 and p['score_openai'] <= 3),
        ("🟢 Gemini >= 7.5 (👍)", lambda p: p['score_gemini'] >= 7.5),
        ("🟢 Gemini >= 5.5", lambda p: p['score_gemini'] >= 5.5),
        ("🟢 Gemini < 5.5", lambda p: p['score_gemini'] >= 0.0 and p['score_gemini'] < 5.5),
        ("🟢 Gemini < 2.5 (👎)", lambda p: p['score_gemini'] >= 0.0 and p['score_gemini'] < 2.5),
        ("🔸 Average >= 7.5 (👍)", lambda p: p['average_score'] >= 7.5),
        ("🔸 Average >= 5.5", lambda p: p['average_score'] >= 5.5),
        ("🔸 Average < 5.5", lambda p: p['average_score'] >= 0.0 and p['average_score'] < 5.5),
        ("👑 Double 👍 (Both >= 5.5)", lambda p: p['score_openai'] >= 5.5 and p['score_gemini'] >= 5.5),
        ("🏆 Double 👍 (Both >= 7.5)", lambda p: p['score_openai'] >= 7.5 and p['score_gemini'] >= 7.5),
    ]

    # 4. Group picks by sport
    sports_map = {}
    for p in db_picks:
        sport = p['sport']
        if sport not in sports_map:
            sports_map[sport] = []
        sports_map[sport].append(p)

    # 5. Build final message markdown
    message_lines = [
        f"📅 *Betsy End of Day Summary: {target_date_str}*",
        ""
    ]

    # For each sport, generate a table of results breakdown by score
    for sport in sorted(sports_map.keys()):
        s_picks = sports_map[sport]
        sport_emoji_name = SPORT_EMOJIS.get(sport, sport)
        
        message_lines.append(f"### {sport_emoji_name} - Results Breakdown by Model Score")
        message_lines.append("| Score Category | Record | Win % | Total (Pending) |")
        message_lines.append("| :--- | :--- | :--- | :--- |")
        
        for label, condition in categories:
            w, l, p, t = get_stats_row(s_picks, condition)
            record = format_record(w, l)
            pct = format_pct(w, l)
            total_str = f"{t}" if p == 0 else f"{t} ({p} pend)"
            message_lines.append(f"| {label} | {record} | {pct} | {total_str} |")
        
        message_lines.append("")

    # 6. Group picks by expert and generate summary table
    experts_map = {}
    for p in db_picks:
        expert = p['expert']
        if expert not in experts_map:
            experts_map[expert] = []
        experts_map[expert].append(p)

    message_lines.append("### 👤 Expert Results Breakdown")
    message_lines.append("| Expert | Overall | Avg >= 7.0 | Double 👍 |")
    message_lines.append("| :--- | :--- | :--- | :--- |")

    for expert in sorted(experts_map.keys()):
        e_picks = experts_map[expert]
        w_all, l_all, p_all, t_all = get_stats_row(e_picks, lambda x: True)
        w_high, l_high, p_high, t_high = get_stats_row(e_picks, lambda x: x['average_score'] >= 7.0)
        w_db, l_db, p_db, t_db = get_stats_row(e_picks, lambda x: x['score_openai'] >= 5.5 and x['score_gemini'] >= 5.5)
        
        overall_str = f"{w_all}-{l_all} ({format_pct(w_all, l_all)})"
        if p_all > 0:
            overall_str += f" ({p_all} pend)"
            
        high_str = f"{w_high}-{l_high}" if t_high > 0 else "-"
        if p_high > 0:
            high_str += f" ({p_high} pend)"
            
        db_str = f"{w_db}-{l_db}" if t_db > 0 else "-"
        if p_db > 0:
            db_str += f" ({p_db} pend)"
            
        message_lines.append(f"| *{expert}* | {overall_str} | {high_str} | {db_str} |")
        
    message_lines.append("")

    # 7. Get double thumbsup games (both OpenAI and Gemini >= 5.5)
    double_thumbsup_games = []
    for p in db_picks:
        if p['score_openai'] >= 5.5 and p['score_gemini'] >= 5.5:
            # Result emoji
            if p['result'] is True:
                res_emoji = "🟢 WIN"
            elif p['result'] is False:
                res_emoji = "🔴 LOSS"
            else:
                res_emoji = "⏳ PEND"
                
            sport_label = f"[{p['sport']}]" if p['sport'] else ""
            double_thumbsup_games.append(
                f"• {sport_label} *{p['expert']}* -- {p['pick']} (OpenAI: {p['score_openai']}, Gemini: {p['score_gemini']}, Avg: {p['average_score']}) -> {res_emoji}"
            )

    message_lines.append("### 🔥 Double Thumbsup Games (Both >= 5.5)")
    if double_thumbsup_games:
        message_lines.extend(double_thumbsup_games)
    else:
        message_lines.append("No double thumbsup games >= 5.5 today.")

    slack_message = "\n".join(message_lines)

    # 7. Post to Slack or print
    if args.dry_run:
        print("\n--- DRY RUN SUMMARY OUTPUT ---")
        print(slack_message)
        print("------------------------------")
    else:
        print("Posting summary to Slack...")
        client = WebClient(token=SLACK_TOKEN)
        try:
            client.chat_postMessage(
                channel=f"#{DEFAULT_CHANNEL}",
                text=slack_message
            )
            print("Successfully posted to Slack!")
        except SlackApiError as e:
            print(f"Error posting to Slack: {e.response['error']}")
            sys.exit(1)

if __name__ == "__main__":
    main()
