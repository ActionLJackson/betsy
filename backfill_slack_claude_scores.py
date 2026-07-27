#!/usr/bin/env python3
"""
Fast backfill script that scans recent Slack channel messages and thread replies,
extracting Claude scores & prediction text, and updating temp.picks in database.
"""
import os
import sys
import re
import psycopg2
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

EMOJI_TO_SCORE = {
    '0-0': 0.0, '0-5': 0.5, '1-0': 1.0, '1-5': 1.5, '2-0': 2.0, '2-5': 2.5,
    '3-0': 3.0, '3-5': 3.5, '4-0': 4.0, '4-5': 4.5, '5-0': 5.0, '5-5': 5.5,
    '6-0': 6.0, '6-5': 6.5, '7-0': 7.0, '7-5': 7.5, '8-0': 8.0, '8-5': 8.5,
    '9-0': 9.0, '9-5': 9.5, '10-0': 10.0
}

CHANNEL_ID_MAP = {
    "ai-service-plays": "C0AKB9QPHJ8",
    "nhl": "C0A6TNRUHS8"
}

def get_slack_client():
    token_envs = [
        "CLAUDE_SLACK_TOKEN", "SLACK_CLAUDE_TOKEN", "SLACK_CLAUDE_API_TOKEN",
        "PICKALERTS_SLACK_TOKEN", "PICKALERTS_BOT_TOKEN",
        "SLACK_API_KEY", "SLACK_API_TOKEN", "SLACK_BOT_TOKEN"
    ]
    for env in token_envs:
        tok = os.getenv(env)
        if tok:
            print(f"[backfill] Using Slack token from env var {env}")
            return WebClient(token=tok)
    
    dev_token = "xoxb-624891322981-11679024596246-Ta1AFpCXuChdYb2Fr5NCyVFA"
    return WebClient(token=dev_token)


def extract_score_from_text(text):
    if not text:
        return None
    m = re.search(r'(?:confidence_score|score|rating):\s*([0-9]+(?:\.[0-9]+)?)', text, re.IGNORECASE)
    if m:
        try:
            val = float(m.group(1))
            if 0 <= val <= 10:
                return val
        except ValueError:
            pass
    return None


def backfill_claude_scores(channel_id="C0AKB9QPHJ8", dry_run=False, limit=100):
    client = get_slack_client()
    db_dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
    
    try:
        conn = psycopg2.connect(db_dsn)
        conn.autocommit = True
        c = conn.cursor()
    except Exception as exc:
        print(f"[backfill] Failed to connect to DB: {exc}")
        return

    print(f"[backfill] Fetching recent messages from channel {channel_id}...")
    try:
        history = client.conversations_history(channel=channel_id, limit=limit)
        messages = history.get("messages", [])
    except SlackApiError as err:
        print(f"[backfill] Slack API error: {err}")
        return

    print(f"[backfill] Scanned {len(messages)} channel messages.")
    updated_count = 0

    for msg in messages:
        ts_str = msg.get("ts")
        if not ts_str:
            continue
        
        reply_count = msg.get("reply_count", 0)
        found_score = None
        found_text = None

        if reply_count > 0:
            try:
                replies = client.conversations_replies(channel=channel_id, ts=ts_str).get("messages", [])
                for reply in replies:
                    user = reply.get("user", "")
                    text = reply.get("text", "")
                    bot_name = (reply.get("bot_profile", {}).get("name") or "").lower()
                    
                    if "claude" in bot_name or "fable" in bot_name or "claude" in text.lower() or "confidence_score" in text:
                        found_text = text
                        score = extract_score_from_text(text)
                        if score is not None:
                            found_score = score
                            break
            except SlackApiError:
                pass

        if found_score is None:
            reactions = msg.get("reactions", [])
            for r in reactions:
                r_name = r.get("name", "")
                if r_name in EMOJI_TO_SCORE:
                    found_score = EMOJI_TO_SCORE[r_name]
                    break

        if found_score is not None or found_text is not None:
            try:
                slack_ts_float = float(ts_str)
            except ValueError:
                continue

            c.execute("""
                SELECT mid, score_claude FROM temp.picks
                WHERE ABS(slack_message_id - %s) < 0.001
            """, (slack_ts_float,))
            db_row = c.fetchone()
            
            if db_row:
                mid, curr_score = db_row
                print(f"[backfill] Matched ts={ts_str} to mid={mid} -> score_claude={found_score}")
                if not dry_run:
                    c.execute("""
                        UPDATE temp.picks
                        SET score_claude = COALESCE(%s, score_claude),
                            prediction_claude_text = COALESCE(%s, prediction_claude_text)
                        WHERE mid = %s
                    """, (found_score, found_text, mid))
                    updated_count += 1
            else:
                print(f"[backfill] Found Claude reply on ts={ts_str} (score={found_score}) but no matching mid in DB.")

    print(f"[backfill] Complete! Updated {updated_count} rows in temp.picks.")
    conn.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Fast backfill Claude scores from Slack into DB")
    parser.add_argument("--dry-run", action="store_true", help="Print updates without modifying DB")
    parser.add_argument("--channel", default="C0AKB9QPHJ8", help="Slack channel ID")
    parser.add_argument("--limit", type=int, default=100, help="Number of channel messages to scan")
    args = parser.parse_args()
    
    backfill_claude_scores(channel_id=args.channel, dry_run=args.dry_run, limit=args.limit)
