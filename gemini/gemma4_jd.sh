#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"
# Read arguments
PICKS_FILE=$1
if [ -z "$PICKS_FILE" ]; then
    PICKS_FILE="jd_picks.md"
fi
MESSAGE_ID=$2

SPLITS_DIR=../todays_splits
SPLITS_CONTEXT=""

# MAJOR.md: load the 5 combined source files
MAJOR_FILES=("dk.all.md" "circa.all.md" "pikkit_nhl.md")
for fname in "${MAJOR_FILES[@]}"; do
    f="$SPLITS_DIR/$fname"
    [ -f "$f" ] || continue
    content=$(cat "$f")
    SPLITS_CONTEXT="${SPLITS_CONTEXT}[${fname}]:\n${content}\n\n"
done

JD_PICKS_CONTEXT=""
# Try current directory first, then fallback to splits directory
if [ -f "$PICKS_FILE" ]; then
    content=$(cat "$PICKS_FILE")
    JD_PICKS_CONTEXT="${JD_PICKS_CONTEXT}[${PICKS_FILE}]:\n${content}\n\n"
elif [ -f "$SPLITS_DIR/$PICKS_FILE" ]; then
    content=$(cat "$SPLITS_DIR/$PICKS_FILE")
    JD_PICKS_CONTEXT="${JD_PICKS_CONTEXT}[${PICKS_FILE}]:\n${content}\n\n"
fi

# Build the full prompt (system instruction baked in for web UI)
FULL_PROMPT="--- Splits Context ---
$SPLITS_CONTEXT
--- End Context ---
These are Jonathan Davis' best bets for today in NHL:
--- JD Picks Context ---
$JD_PICKS_CONTEXT
--- End Context ---

Extract mainly the 1+ unit plays and research those the most to see if it appears like a sharp play according to the betting splits for NHL that are provided from DraftKings (DK), Circa, and Pikkit. It should ONLY be looking at the DK, Circa, and Pikkit data provided (do NOT look for Pregame data). Only take the betting splits seriously if there is a significant divergence or gap (e.g. at least a 20% gap between cash/handle and tickets) or substantial handle in the provided DK, Circa, and Pikkit data. Also check general sentiment using other trusted NHL handicapping sources and latest injury news information from beat reporters on X or other sports media platforms. If it's a prop bet then the betting splits should just confirm whether the game should be expected to be higher or lower scoring and who should win the game will also be a slight indicator whether the prop has extra value."

"$PYTHON_BIN" gemini-free.py "$FULL_PROMPT"

cp -f answer_approval.html jd_approval.md
export API_RESPONSE=$(cat jd_approval.md)
perl -i -pe "print \"*== Gemini: JD's pick analysis ===*\n\" if $. == 1" jd_approval.md
# Archive raw response (plain text)
cp -f jd_approval.md raw_response_jd.txt
"$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" response --rm raw_response_jd.txt 2>/dev/null || rm -f raw_response_*.txt

echo "$FULL_PROMPT" > full_prompt_jd.md
"$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" prompt --rm full_prompt_jd.md 2>/dev/null || rm -f full_prompt_jd.md
export API_RESPONSE=$(cat jd_approval.md)

echo "printing to slack $API_RESPONSE"
if [ -n "$MESSAGE_ID" ]; then
    ./post_slack.py --reply-to "$MESSAGE_ID" "$API_RESPONSE" "nhl"
else
    ./post_slack.py "$API_RESPONSE" "nhl"  
fi
