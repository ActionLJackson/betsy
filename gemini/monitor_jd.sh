#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"

GAME=$1

GEMINI_URL="https://www.google.com/search?sourceid=chrome&udm=50&aep=42"

# Google Drive markdown files to attach (must already be uploaded to your Drive)
DRIVE_FILES="dk.all.md,circa.all.md,pikkit_nhl.md"

# Build the full prompt
FULL_PROMPT="Navigate to https://vsin.com/nhl/ and check if the newest blog post for today's date (which during the Stanley Cup Playoffs is typically titled with game names, e.g. '[Teams] Game [N]: NHL Expert Picks on [Date]') has been published yet. If so, read the article and analyze if it has any strong betting insights for today's NHL games. \
Please extract all 1 unit or higher plays and check your best sources to see if they are good +EV plays.  please share them in the output. If you find the article is not published yet, please output NO_UPDATES_YET."

# Use test6.py (Selenium → Gemini web UI) to generate the response
"$PYTHON_BIN" ./test6.py "$GEMINI_URL" "approval.html" "$FULL_PROMPT" "9222" "$DRIVE_FILES"

# test6.py writes the answer to answer_approval.html — use that as approval.md
cp -f answer_approval.html approval.md

perl -i -pe "print \"*== Gemini (web): $GAME ===*\n\" if \$. == 1" approval.md
cp -f approval.md raw_response.txt

export API_RESPONSE=$(cat approval.md)

# Send it to Python script (pass as argument or read env in Python)
./post_slack.py "$API_RESPONSE" nhl