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
import re
import subprocess

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

import glob

TAR_PATHS = [
    os.path.expanduser("~/tmp/responses/raw_responses.tar.gz"),
    *sorted(glob.glob(os.path.expanduser("~/tmp/responses/raw_responses_*.tar.gz")), reverse=True),
    os.path.join(os.path.dirname(__file__), "gemini", "raw_responses.tar.gz"),
]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_text_from_tar(mid, tar_paths=None):
    """
    Look for raw_response_<mid>.txt (and zero-padded/provider variants) via
    `betsy_tar_store` (`raw_responses_*.tar.gz`) or explicit `tar_paths`.
    Returns `(content, filename)`, or `(None, None)` if not found or empty.
    """
    if tar_paths is None:
        try:
            from betsy_tar_store import read_response
            txt, src = read_response(
                mid,
                ext=".txt",
                extra_archives=[os.path.join(os.path.dirname(__file__), "gemini", "raw_responses.tar.gz")],
            )
            if txt and txt.strip():
                fname = src.split(":", 1)[-1] if src and ":" in src else f"raw_response_{mid}.txt"
                print(f"  ✅ Found {fname} in {src} ({len(txt.strip())} chars)")
                return txt.strip(), fname
        except Exception:
            pass
        tar_paths = TAR_PATHS

    mid_str = str(mid)
    candidates = [
        f"raw_response_{mid_str}.txt",
        f"raw_response_{mid_str}.openai.txt",
        f"raw_response_{mid_str.zfill(7)}.txt",
        f"raw_response_{mid_str.zfill(7)}.openai.txt",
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
                            return content, chosen
                        else:
                            print(f"  ⚠️  {chosen} exists but is empty — skipping.")
                            return None, None
        except Exception as e:
            print(f"  ⚠️  Error reading {tar_path}: {e}")

    print(f"  ❌ No raw_response_{mid_str}.txt found in any archive.")
    return None, None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Post raw_response_<mid>.txt files as Slack thread replies")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be posted without actually posting")
    parser.add_argument("--channel", default="ai-service-plays", help="Slack channel name (default: ai-service-plays)")
    parser.add_argument("--days-back", type=int, default=0, help="Number of days to look back (default: 0)")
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
        WHERE score >= 0
          AND slack_message_id IS NOT NULL
          AND DATE(created_at) >= CURRENT_DATE + INTERVAL '1 day' - CAST(%s AS INTEGER) * INTERVAL '1 day';
    """
    cur.execute(query, (args.days_back,))
    rows = cur.fetchall()

    if not rows:
        print(f"No rows found matching score=-1 going back {args.days_back} days.")
        return

    print(f"Found {len(rows)} row(s) with score=-1 going back {args.days_back} days.\n")

    for mid, slack_message_id in rows:
        print(f"[mid={mid}] slack_message_id={slack_message_id}")

        # Fetch raw response text from tar archive
        text, filename = get_text_from_tar(mid)
        if text is None:
            continue

        # slack_message_id is stored as double precision; format as a Slack ts string
        # e.g. 1746000000.123456  — keep full precis
        # ion
        thread_ts = f"{slack_message_id:.6f}"

        # Extract score from text so we can add the correct reactions to the original pick
        score = 0
        match = re.search(r'([0-9]+(?:\.[0-9]+)?)\s*/\s*10', text)
        if match:
            score = float(match.group(1))
        else:
            if "MAD_GOOD_BET" in text:
                score = 8
            elif "VERY_BAD_BET" in text:
                score = 2
            else:
                score = 0

        # Check if the response looks like an openai / openapi response
        is_openai = False
        if filename and "openai" in filename.lower():
            is_openai = True
        elif text:
            first_line = text.splitlines()[0] if text.splitlines() else ""
            if "openai" in first_line.lower() or "openapi" in first_line.lower():
                is_openai = True

        db_flag = "--update-score-db-openai" if is_openai else "--update-score-db-gemini"

        cmd = [
            "./post_slack.py",
            text,
            channel,
            "--reply-to", thread_ts,
            "--score", str(score),
            db_flag
        ]
        if dry_run:
            cmd.append("--dry-run")
            
        subprocess.call(cmd)
        print()

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
