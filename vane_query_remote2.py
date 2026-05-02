#!/usr/bin/env python3
"""
vane_query_remote.py — Python port of gemini/vane_query_remote.sh

Usage:
    python3 vane_query_remote.py <GAME> <GAME_ID> [MESSAGE_ID] [SPORT_MD]
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tarfilewe

import requests

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
VANE_URL = "http://10.0.0.239:3000/api/search"
PROVIDER_ID = "dbd03e82-289d-4f82-83eb-adf2baa2d351"
MODEL_KEY = "gemma4:latest"
BETSY_DIR = os.path.dirname(os.path.abspath(__file__))  # /path/to/betsy
POST_SLACK = os.path.join(BETSY_DIR, "post_slack.py")
RESPONSES_TAR = os.path.expanduser("~/tmp/responses/raw_responses.tar.gz")

# ---------------------------------------------------------------------------
# Args
# ---------------------------------------------------------------------------
args = sys.argv[1:]
if len(args) < 2:
    print(f"Usage: {sys.argv[0]} <GAME> <GAME_ID> [MESSAGE_ID] [SPORT_MD]", file=sys.stderr)
    sys.exit(1)

GAME       = args[0]
GAME_ID    = args[1]
MESSAGE_ID = args[2] if len(args) > 2 else ""
SPORT_MD   = args[3] if len(args) > 3 else ""

# ---------------------------------------------------------------------------
# Build prompt (mirrors the bash heredoc exactly)
# ---------------------------------------------------------------------------
FULL_PROMPT = (
    f"If the play is within 8 hours of start time, you can use the combined betting split data as a "
    f"basis to discover whether the selection is a sharp play: match the tournament name with the "
    f"tournament section and look to the rightmost column to compare the handle and ticket %s to see "
    f"if it's a sharp bet or not.\n"
    f"Betting split data will be found in the /home/vane/uploads folder as a markdown file named "
    f"{SPORT_MD}, unless its MAJOR.md which doesn't exist, it represents all the major spots "
    f"contained in: dk.all.md (DK), circa.all.md (circa), pregame_ml.md (pregame), "
    f"pregame_totals.md (pregame totals), pregame_sides.md (pregame sides), \n\n"
    f"Dig deep and try to find some good hidden advantages in the following bet: {GAME}. "
    f"Also consider the hidden advantages of the opposite side of the bet. "
    f"If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET "
    f"at the very end of the output text."
    f"If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. "
    f"Anything other than strong agreement or disagreement do not emit these keywords anywhere or "
    f"even discuss those words anywhere in the output becuase I'm grepping the output for it to see "
    f"if you strongly agree or disagree, thanks! "
    f"Also, if you strongly agree or disagree with a play, at the end of the analysis also rank it "
    f"on a scale of 0-10, with 10 being the strongest agreement, and 1 being the strongest "
    f"disagreement. "
    f"You can use fractions to be more precise, for exampe, I would expect any bets that you "
    f"strongly agree with would rank at a minimum of 7.5 on this scale, and a strong disagreement "
    f"as a 2.5 or lower. "
    f"Lastly, if the player or team in question has a strong recent revenge narrative, or it's a "
    f"starters birthday on the team, consider this a strong factor, but it has be their exact "
    f"birthday, not week or month."
)

# ---------------------------------------------------------------------------
# POST to Vane search API
# ---------------------------------------------------------------------------
payload = {
    "chatModel": {
        "providerId": PROVIDER_ID,
        "key": MODEL_KEY,
    },
    "embeddingModel": {
        "providerId": PROVIDER_ID,
        "key": MODEL_KEY,
    },
    "optimizationMode": "balanced",
    "sources": ["web"],
    "query": FULL_PROMPT,
    "history": [],
    "systemInstructions": (
        "Focus on analyzing the bet using the bet split data provided and then search the internet "
        "for fundamental analysis of finding out why the sharps might like the game."
    ),
    "stream": False,
}

print(f"Querying Vane for: {GAME} ...", file=sys.stderr)
resp = requests.post(VANE_URL, json=payload, timeout=300)
resp.raise_for_status()
data = resp.json()

# ---------------------------------------------------------------------------
# Parse response — extract message + sources
# ---------------------------------------------------------------------------
answer = data.get("message", "")
sources = data.get("sources", [])

output_lines = [answer]
if sources:
    output_lines.append("")
    output_lines.append("**Sources:**")
    for i, s in enumerate(sources, 1):
        title = s.get("metadata", {}).get("title", "Source")
        url   = s.get("metadata", {}).get("url", "")
        output_lines.append(f"[{i}] {title} - {url}")

raw_output = "\n".join(output_lines)

# ---------------------------------------------------------------------------
# Write answer_approval.html
# ---------------------------------------------------------------------------
answer_file = os.path.join(BETSY_DIR, "answer_approval.html")
with open(answer_file, "w") as f:
    f.write(raw_output)

# Copy to approval.md and prepend header (mirrors perl one-liner)
approval_file = os.path.join(BETSY_DIR, "approval.md")
shutil.copy2(answer_file, approval_file)

with open(approval_file, "r") as f:
    existing = f.read()
with open(approval_file, "w") as f:
    f.write(f"*== Vane (web): {GAME} ===*\n{existing}")

# ---------------------------------------------------------------------------
# Archive raw response
# ---------------------------------------------------------------------------
raw_response_file = os.path.join(BETSY_DIR, f"raw_response_{GAME_ID}.txt")
shutil.copy2(approval_file, raw_response_file)

os.makedirs(os.path.dirname(RESPONSES_TAR), exist_ok=True)
with tarfile.open(RESPONSES_TAR, "a:gz") as tar:
    tar.add(raw_response_file, arcname=os.path.basename(raw_response_file))
os.remove(raw_response_file)

# ---------------------------------------------------------------------------
# Extract score from approval.md (e.g. "8.5/10")
# ---------------------------------------------------------------------------
with open(approval_file, "r") as f:
    approval_text = f.read()

score_match = re.search(r"([0-9]+(?:\.[0-9]+)?)/10", approval_text)
score = score_match.group(1) if score_match else "0"

# ---------------------------------------------------------------------------
# Send to Slack via post_slack.py
# ---------------------------------------------------------------------------
print(f"Posting to Slack (score: {score}) ...", file=sys.stderr)
if MESSAGE_ID:
    subprocess.run(
        [sys.executable, POST_SLACK, approval_text, "--reply-to", MESSAGE_ID, "--score", score],
        cwd=BETSY_DIR,
        check=True,
    )
else:
    subprocess.run(
        [sys.executable, POST_SLACK, approval_text, "vane"],
        cwd=BETSY_DIR,
        check=True,
    )

# ---------------------------------------------------------------------------
# Copy approval.md to parent directory
# ---------------------------------------------------------------------------
parent_dir = os.path.dirname(BETSY_DIR)
shutil.copy2(approval_file, os.path.join(parent_dir, "approval.md"))

print("Done.", file=sys.stderr)