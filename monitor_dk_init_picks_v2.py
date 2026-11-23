#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
monitor_dk_init_picks_v2.py

Revised version of monitor_dk_init_picks.py.

Key changes vs. original:
  1. Before running Gemini for a pick, check if its midd is listed in
     gemini/retry_picks.txt.
  2. If it IS in retry_picks.txt:
       - Post the pick to slack as usual.
       - Do NOT call Gemini.
       - Instead extract raw_response_<midd>.json from
         ~/tmp/responses/raw_responses.tar.gz (also falls back to
         gemini/raw_responses.tar.gz), sanitise it the same way the
         shell scripts do (jq .[].candidates[].content.parts[].text),
         and post the resulting markdown as a thread reply to the
         original pick message — but ONLY for Eric Cohen / Zachary Cohen
         picks (the same experts that previously triggered full Gemini
         analysis).
  3. If the midd is NOT in retry_picks.txt, behaviour is identical to
     the original script.
"""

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
import glob
import tarfile
import json
import subprocess

# ---------------------------------------------------------------------------
# Helpers copied / adapted from the original script
# ---------------------------------------------------------------------------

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
    if os.path.isfile(file_path) and use_gemini:
        with open(file_path, "r") as f:
            contents = f.read()

        score_match = re.search(r'(\d+(?:\.\d+)?)\s*/\s*10', contents)
        score = float(score_match.group(1)) if score_match else None

        if "MAD_GOOD_BET" in contents:
            print("approved")
            if score is not None:
                print(f"score: {score}/10")
                return score
            return 7
        elif "VERY_BAD_BET" in contents:
            print("not approved")
            if score is not None:
                print(f"score: {score}/10")
                return score
        elif score is None or ("Please try again later" in contents and "429" in contents) or "Resources Exhausted" in contents:
            return -1
        elif score is not None:
            print("neutral")
            return score
    else:
        print("no approval.md")
        return -1


def get_slack_message_ts(channel="ai-service-plays"):
    """Read the slack message ID saved by post_slack.py after a pick was posted."""
    filename = f"slack-msg-ts-{channel}.txt"
    if os.path.isfile(filename):
        with open(filename) as f:
            parts = f.read().strip().split(":")
            if len(parts) == 2:
                return parts[1]
    return None


# ---------------------------------------------------------------------------
# NEW: retry_picks.txt helpers
# ---------------------------------------------------------------------------

def load_retry_midds(retry_path="gemini/retry_picks.txt"):
    """Return a set of midd strings from retry_picks.txt (one per line)."""
    if not os.path.isfile(retry_path):
        return set()
    with open(retry_path) as f:
        return {line.strip() for line in f if line.strip()}


def extract_raw_json_from_tar(midd, tar_paths=None):
    """
    Try to extract raw_response_<midd>.json from `raw_responses_*.tar.gz` via
    `betsy_tar_store` (or explicit `tar_paths`). Returns raw JSON string or None.
    """
    if tar_paths is None:
        try:
            from betsy_tar_store import read_response
            raw, src = read_response(midd, ext=".json", extra_archives=["gemini/raw_responses.tar.gz"])
            if raw:
                print(f"  ✅ Found in {src}")
                return raw
        except Exception:
            pass
        tar_paths = [
            os.path.expanduser("~/tmp/responses/raw_responses.tar.gz"),
            *sorted(glob.glob(os.path.expanduser("~/tmp/responses/raw_responses_*.tar.gz")), reverse=True),
            "gemini/raw_responses.tar.gz",
        ]

    target_filename = f"raw_response_{midd}.json"
    # Also try zero-padded variants (e.g. 7-digit padded)
    target_padded = f"raw_response_{midd.zfill(7)}.json"

    for tar_path in tar_paths:
        if not os.path.isfile(tar_path):
            continue
        try:
            with tarfile.open(tar_path, "r:*") as tf:
                members = tf.getnames()
                # Try exact match first, then padded
                chosen = None
                for candidate in [target_filename, target_padded]:
                    if candidate in members:
                        chosen = candidate
                        break
                # Fallback: partial match (midd anywhere in the name)
                if chosen is None:
                    for m in members:
                        if midd in m or midd.zfill(7) in m:
                            chosen = m
                            break
                if chosen:
                    f = tf.extractfile(chosen)
                    if f:
                        raw = f.read().decode("utf-8", errors="replace")
                        print(f"  ✅ Found {chosen} in {tar_path}")
                        return raw
        except Exception as e:
            print(f"  ⚠️ Error reading {tar_path}: {e}")

    print(f"  ❌ raw_response_{midd}.json not found in any archive.")
    return None


def sanitize_raw_json_to_md(raw_json_str, game_label=""):
    """
    Replicate the shell-script pipeline:
        echo $API_RESPONSE | tr -d '\000-\037' | jq -j '.[].candidates[].content.parts[].text'

    Returns the extracted markdown text, or None on failure.
    """
    # Step 1: strip control characters except \n (0x0a) and \r (0x0d)
    # tr -d '\000-\037' removes 0x00-0x1f; we keep newline (0x0a) \r (0x0d) and tab (0x09)
    # Python equivalent: delete chars in [\x00-\x1f] but keep \t \n \r
    cleaned = ""
    for ch in raw_json_str:
        code = ord(ch)
        if code < 0x20 and ch not in ('\t', '\n', '\r'):
            continue
        cleaned += ch

    # Step 2: parse JSON and pull text parts
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as e:
        print(f"  ⚠️ JSON parse error: {e}")
        # Attempt to collect text with a simple regex fallback
        texts = re.findall(r'"text"\s*:\s*"((?:[^"\\]|\\.)*)"', cleaned)
        if not texts:
            return None
        md = "".join(t.replace("\\n", "\n").replace('\\"', '"') for t in texts)
        if game_label:
            md = f"*== Cached Gemini Analysis: {game_label} ===*\n" + md
        return md.strip()

    # jq path: .[].candidates[].content.parts[].text
    parts_texts = []
    if isinstance(data, list):
        for item in data:
            candidates = item.get("candidates", [])
            for cand in candidates:
                content = cand.get("content", {})
                parts = content.get("parts", [])
                for part in parts:
                    t = part.get("text")
                    if t and not part.get("thoughtSignature"):
                        parts_texts.append(t)
    elif isinstance(data, dict):
        # Single-object response
        candidates = data.get("candidates", [])
        for cand in candidates:
            content = cand.get("content", {})
            parts = content.get("parts", [])
            for part in parts:
                t = part.get("text")
                if t and not part.get("thoughtSignature"):
                    parts_texts.append(t)

    if not parts_texts:
        # Check for error payload
        if isinstance(data, list) and data and "error" in data[0]:
            err = data[0]["error"]
            print(f"  ⚠️ API error in raw JSON: {err.get('message', str(err))}")
        return None

    md = "".join(parts_texts)
    if game_label:
        md = f"*== Cached Gemini Analysis: {game_label} ===*\n" + md
    return md.strip()


# ---------------------------------------------------------------------------
# Pick extraction (unchanged from original)
# ---------------------------------------------------------------------------

def extract_picks_with_experts(file_path):
    with gzip.open(file_path, 'rb') as fp:
        html_content = fp.read()

    soup = BeautifulSoup(html_content, 'html.parser')
    extracted_data = []

    for pick_a_tag in soup.find_all('a', href=lambda href: href and 'gameid=' in href):
        href = pick_a_tag['href']
        parsed_url = urllib.parse.urlparse(href)
        query_params = urllib.parse.parse_qs(parsed_url.query)
        gameid = query_params.get('gameid', [''])[0]
        pick_text = pick_a_tag.get_text(strip=True)
        expert_a_tag = pick_a_tag.find_previous('a', href=lambda h: h and 'vsinexpertid=' in h)
        expert_name = expert_a_tag.get_text(strip=True) if expert_a_tag else "Unknown Expert"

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

        if gameid and pick_text:
            extracted_data.append({
                'expert': expert_name,
                'gameid': gameid,
                'pick': pick_text,
                'outcome': outcome,
            })

    return extracted_data


# ---------------------------------------------------------------------------
# Target experts — picks from these folks get full Gemini analysis
# (or cached-JSON replay for retry midds)
# ---------------------------------------------------------------------------

SKIP_EXPERTS = {"Dustin Swedelson", "Jensen Lewis", "Will Hill", "Wes Reynolds"}

# Only Zachary and Eric Cohen get a threaded Gemini/cached-analysis reply
COHEN_EXPERTS = {"eric cohen", "zachary cohen"}


def is_cohen(expert_name):
    return expert_name.lower().strip() in COHEN_EXPERTS


def is_skip(expert_name):
    return any(skip in expert_name for skip in SKIP_EXPERTS)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    try:
        conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
    except Exception as e:
        print(("Unable to connect to the database:", e))
        sys.exit(1)

    conn.autocommit = True
    c = conn.cursor()

    try:
        print_all = bool(sys.argv[1] == "print")
    except:
        print_all = False

    from subprocess import call

    today_ = dt.datetime.now()
    strdate = today_.strftime("%Y-%m-%d")
    filename = "selenium/dk-" + strdate + ".picks"

    if print_all:
        call(["./test_dk_gz_cookie.py",
              "https://data.vsin.com/propicks/active/", filename])
        call(["cp", filename + ".html", "todays_splits/vsin.picks.html"])
        try:
            call(["./mdconvert.py"])
            call(["gcloud", "storage", "rsync",
                  "./todays_splits", "gs://betsy-data/todays_splits", "--recursive"])
        except Exception as e:
            print(("gcloud storage cp failed:", e))
            try:
                call(["./copy_todays_files.py"])
            except Exception as e2:
                print(("copy_todays_files.py failed:", e2))

    html_file = filename + ".html.gz"
    results = extract_picks_with_experts(html_file)

    print((f"Total picks found: {len(results)}\n" + "-" * 50))
    for index, item in enumerate(results, start=1):
        print(f"Pick {index}:")
        print(f"Expert  : {item['expert']}")
        print(f"Game ID : {item['gameid']}")
        print(f"Pick    : {item['pick']}")
        print(("-" * 50))

    # Load retry midds once for this run
    retry_midds = load_retry_midds("gemini/retry_picks.txt")
    print(f"Loaded {len(retry_midds)} midd(s) from retry_picks.txt")

    for index, item in enumerate(results, start=1):
        composite = '{}{}{}'.format(item['gameid'], item['expert'], item['pick'])
        midd = hashlib.md5(composite.encode('utf-8')).hexdigest()
        midd = "".join(ch for ch in midd if ch.isdigit())[:7]

        query = "select mid from temp.picks where mid = %s"

        try:
            message = item['expert']
            pick    = item['pick']
            gameid  = item['gameid']
            print(f"\n[{index}] data id: {midd}")

            c.execute(query, (int(midd),))
            c.fetchone()

            if c.rowcount == 0:
                # ---- NEW LOGIC: check retry_picks.txt -------------------------
                in_retry = midd in retry_midds

                message_full = message + " -- " + pick
                message_full = add_bold_encoding(message_full, False)

                if is_skip(message):
                    # ---- Skip experts: post to slack, no Gemini, no thread ----
                    print(f"Skipping Gemini for {message}")
                    call(["./post_slack.py", message_full, "ai-service-plays"])
                    c.execute("insert into temp.picks (mid) values (%s)", (int(midd),))

                elif in_retry:
                    # ---- Retry mode: post pick, then replay cached JSON --------
                    print(f"🔄 midd {midd} found in retry_picks.txt — using cached raw JSON")

                    # Post the pick to slack first
                    print(f"Posting to slack: {message_full}")
                    call(["./post_slack.py", message_full, "ai-service-plays"])

                    # Read back the message ID so we can thread-reply
                    slack_msg_ts = get_slack_message_ts()
                    print(f"slack message ID: {slack_msg_ts}")

                    # Only thread-reply for Cohen experts
                    if is_cohen(message) and slack_msg_ts:
                        raw_json = extract_raw_json_from_tar(midd)
                        if raw_json:
                            md_text = sanitize_raw_json_to_md(raw_json, game_label=pick)
                            if md_text:
                                print(f"  Posting cached analysis as thread under {slack_msg_ts}")
                                call([
                                    "./post_slack.py",
                                    md_text,
                                    "--reply-to", str(slack_msg_ts),
                                ])
                            else:
                                print("  ⚠️  Sanitized MD is empty — not posting thread.")
                        else:
                            print("  ⚠️  No cached raw JSON found — not posting thread.")
                    elif is_cohen(message):
                        print("  ⚠️  Cohen expert but no slack_msg_ts — cannot thread.")
                    else:
                        print(f"  ℹ️  Not a Cohen expert ({message}) — skipping thread reply.")

                    # Mark as seen (no score since we're not scoring fresh)
                    c.execute("insert into temp.picks (mid) values (%s)", (int(midd),))

                else:
                    # ---- Normal mode: post pick then run Gemini ---------------
                    print(f"Running Gemini for {gameid}")
                    print(f"Posting to slack: {message_full}")
                    call(["./post_slack.py", message_full, "ai-service-plays",
                          "--score", "-1"])
                    c.execute("insert into temp.picks (mid,score) values (%s,%s)",
                              (int(midd), -1))

                    slack_msg_ts = get_slack_message_ts()
                    print(f"slack message ID for Gemini thread: {slack_msg_ts}")
                    gemini_args = [pick, midd] + ([slack_msg_ts] if slack_msg_ts else [])

                    if "TEN" in gameid:
                        call(["bash", "gemini3_ten310.sh"]    + gemini_args, cwd="gemini/")
                    elif "CBASE" in gameid:
                        call(["bash", "gemini3_cbase310.sh"]  + gemini_args, cwd="gemini/")
                    elif "UFCf" in gameid:
                        call(["bash", "gemini3_ufc310.sh"]    + gemini_args, cwd="gemini/")
                    elif "MLB" in gameid:
                        call(["bash", "gemini3_major310.sh"]  + gemini_args, cwd="gemini/")
                    elif "NBA" in gameid:
                        call(["bash", "gemini3_major310.sh"]  + gemini_args, cwd="gemini/")
                    elif "NHL" in gameid:
                        call(["bash", "gemini3_major310.sh"]  + gemini_args, cwd="gemini/")
                    elif "NFL" in gameid:
                        call(["bash", "gemini3_major310.sh"]  + gemini_args, cwd="gemini/")
                    elif "GOLF" in gameid:
                        print("skipping GOLF")
                    else:
                        call(["bash", "gemini3_test310.sh"]   + gemini_args, cwd="gemini/")

                    # Check for Gemini overload
                    approval_path = "gemini/approval.md"
                    if os.path.isfile(approval_path):
                        with open(approval_path) as af:
                            approval_contents = af.read()
                        if ("Resources Exhausted" in approval_contents
                                or "429" in approval_contents
                                or "Please try again later" in approval_contents):
                            print("⚠️  Gemini overloaded (429). Stopping this cycle.")
                            if slack_msg_ts:
                                call(["./post_slack.py",
                                      "😴 Gemini is tired, will retry in ~10m",
                                      "--reply-to", str(slack_msg_ts)])
                            break

            else:
                print("Already have a record of this message")
                outcome = item.get('outcome')
                if outcome is not None:
                    c.execute(
                        "UPDATE temp.picks SET result = %s WHERE mid = %s",
                        (outcome, int(midd))
                    )
                    print(f"Updated mid={midd} result={outcome}")

        except Exception as e:
            print(f"Error processing pick {midd}: {e}")
