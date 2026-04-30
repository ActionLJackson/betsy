#!/usr/bin/env python3
"""
post_raw_responses.py

Queries temp.picks for rows where score = -1 and created today.
For each row, checks gemini/raw_responses.tar.gz for a file named
raw_response_<mid>.txt.  If that file exists and is non-empty, posts
its content as a thread reply to the original Slack message.

Usage:
    ./post_raw_responses.py [--dry-run]
"""

import sys
import os
import tarfile
import argparse
import psycopg2
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

TOKEN = "xoxb-624891322981-10905874634738-fnf6yNN1XlC4ImKwnz6pQYXJ"
slack_client = WebClient(token=TOKEN)

TAR_PATHS = [
    os.path.expanduser("~/tmp/responses/raw_responses.tar.gz"),
    os.path.join(os.path.dirname(__file__), "gemini", "raw_responses.tar.gz"),
]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_text_from_tar(mid, tar_paths=None):
    """
    Look for raw_response_<mid>.txt (and zero-padded variants) in each
    tar.gz archive.  Returns the decoded text string, or None if not found
    or empty.
    """
    if tar_paths is None:
        tar_paths = TAR_PATHS

    mid_str = str(mid)
    candidates = [
        f"raw_response_{mid_str}.txt",
        f"raw_response_{mid_str.zfill(7)}.txt",
    ]

    for tar_path in tar_paths:
        if not os.path.isfile(tar_path):
            print(f"  [skip] archive not found: {tar_path}")
            continue
        try:
            with tarfile.open(tar_path, "r:*") as tf:
                members = tf.getnames()
                chosen = None
                for c in candidates:
                    if c in members:
                        chosen = c
                        break
                # Partial-match fallback
                if chosen is None:
                    for m in members:
                        if mid_str in m and m.endswith(".txt"):
                            chosen = m
                            break
                if chosen:
                    f = tf.extractfile(chosen)
                    if f:
                        content = f.read().decode("utf-8", errors="replace").strip()
                        if content:
                            print(f"  ✅ Found {chosen} in {tar_path} ({len(content)} chars)")
                            return content
                        else:
                            print(f"  ⚠️  {chosen} exists but is empty — skipping.")
                            return None
        except Exception as e:
            print(f"  ⚠️  Error reading {tar_path}: {e}")

    print(f"  ❌ No raw_response_{mid_str}.txt found in any archive.")
    return None


def post_thread_reply(channel, thread_ts, text, dry_run=False):
    """Post text as a thread reply.  channel should be the channel ID or name."""
    if dry_run:
        print(f"  [dry-run] Would post {len(text)} chars to thread {thread_ts} in {channel}")
        return True
    try:
        response = slack_client.chat_postMessage(
            channel=channel,
            text=text,
            thread_ts=str(thread_ts),
        )
        if response["ok"]:
            print(f"  ✅ Thread reply posted (ts={response['ts']})")
            return True
        else:
            print(f"  ❌ Slack error: {response.get('error')}")
            return False
    except SlackApiError as e:
        print(f"  ❌ SlackApiError: {e.response['error']}")
        return False


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Post raw_response_<mid>.txt files as Slack thread replies")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be posted without actually posting")
    parser.add_argument("--channel", default="ai-service-plays", help="Slack channel name (default: ai-service-plays)")
    args = parser.parse_args()

    dry_run = args.dry_run
    channel = args.channel

    # DB connection
    try:
        conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
    except Exception as e:
        print(f"Unable to connect to the database: {e}")
        sys.exit(1)

    conn.autocommit = True
    cur = conn.cursor()

    query = """
        SELECT mid, slack_message_id
        FROM temp.picks
        WHERE score = -1
          AND created_at::date = now()::date
          AND slack_message_id IS NOT NULL
    """
    cur.execute(query)
    rows = cur.fetchall()

    if not rows:
        print("No rows found matching score=-1 for today.")
        return

    print(f"Found {len(rows)} row(s) with score=-1 today.\n")

    for mid, slack_message_id in rows:
        print(f"[mid={mid}] slack_message_id={slack_message_id}")

        # Fetch raw response text from tar archive
        text = get_text_from_tar(mid)
        if text is None:
            continue

        # slack_message_id is stored as double precision; format as a Slack ts string
        # e.g. 1746000000.123456  — keep full precision
        thread_ts = f"{slack_message_id:.6f}"

        post_thread_reply(channel, thread_ts, text, dry_run=dry_run)
        print()

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
