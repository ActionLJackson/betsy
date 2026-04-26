#!/usr/bin/env bash

GAME=$1
MESSAGE_ID=$2

GEMINI_URL="https://www.google.com/search?sourceid=chrome&udm=50&aep=42"

# Google Drive markdown files to attach (must already be uploaded to your Drive)
DRIVE_FILES="pregame_ml.md,pregame_sides.md,pregame_totals.md,dk.all.md,circa.all.md"

# Build the full prompt (system instruction baked in for web UI)
FULL_PROMPT="These are Jonathan Davis' best bets for today in NHL. Extract mainly the 1+ unit plays and research those the most to see if it appears like a sharp play according to general side/total betting splits for NHL that are visible via DK, Circa and Pregame. Only take the betting splits seriously if there is at least a 20% gap and over 30K wagered (visible via Pregame), but consider it even more seriously if its significantly higher than average for the day for NHL. Also check general sentiment using other trusted nhl handicapping sources and latest injury news information from beat reporters on X or other social media platforms. If its a prop bet then the betting splits should just confirm whether the game should be expected to be higher or lower scoring and who should win the game will also be a slight indicator whether the prop has extra value.

$GAME"

# Use test6.py (Selenium → Gemini web UI) to generate the response
python3 ./test6.py "$GEMINI_URL" "jd_approval.html" "$FULL_PROMPT" "9222" "$DRIVE_FILES"

# test6.py writes the answer to answer_jd_approval.html — use that as jd_approval.md
cp -f answer_jd_approval.html jd_approval.md

perl -i -pe "print \"**== Gemini (web): JD Picks ===**\n\" if \$. == 1" jd_approval.md
cp -f jd_approval.md raw_response.txt

export API_RESPONSE=$(cat jd_approval.md)

SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?/10' jd_approval.md | head -1 | cut -d'/' -f1)
SCORE=${SCORE:-0}
echo "Posting to slack (score: $SCORE): $API_RESPONSE"
./post_slack.py "$API_RESPONSE" nhl --score "$SCORE"
