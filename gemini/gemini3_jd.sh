#!/usr/bin/env bash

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

JD_PICKS_FILES=("jd_picks.md")
for fname in "${JD_PICKS_FILES[@]}"; do
    f="$SPLITS_DIR/$fname"
    if [ -f "$f" ]; then
        content=$(cat"$f")
        JD_PICKS_CONTEXT="${JD_PICKS_CONTEXT}[${fname}]:\n${content}\n\n"
    fi
done

# Build the full prompt (system instruction baked in for web UI)
FULL_PROMPT="--- Splits Context ---
$SPLITS_CONTEXT
--- End Context ---
These are Jonathan Davis' best bets for today in NHL:
--- JD Picks Context ---
$JD_PICKS_CONTEXT
--- End Context ---

Extract mainly the 1+ unit plays and research those the most to see if it appears like a sharp play according to general side/total betting splits for NHL that are visible via DK, Circa and Pregame. Only take the betting splits seriously if there is at least a 20% gap and over 30K wagered (visible via Pregame), but consider it even more seriously if its significantly higher than average for the day for NHL. Also check general sentiment using other trusted nhl handicapping sources and latest injury news information from beat reporters on X or other social media platforms. If its a prop bet then the betting splits should just confirm whether the game should be expected to be higher or lower scoring and who should win the game will also be a slight indicator whether the prop has extra value."

python3 gemini-free.py "$FULL_PROMPT"

cp -f answer_approval.html jd_approval.md
export API_RESPONSE=$(cat jd_approval.md)
perl -i -pe "print \"*== Gemini: JD's pick analysis ===*\n\" if $. == 1" jd_approval.md
# Archive raw response (plain text)
cp -f jd_approval.md raw_response_${GAME_ID}.txt
tar -rvf ~/tmp/responses/raw_responses.tar.gz raw_response_*.txt
rm -f raw_response_*.txt

echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
tar -rvf ~/tmp/responses/raw_prompts.tar.gz full_prompt_$GAME_ID.md
rm full_prompt_$GAME_ID.md
export API_RESPONSE=$(cat jd_approval.md)

# Send analysis to slack
# Extract score from approval.md so we can add the correct reactions to the original pick
SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' jd_approval.md | head -1 | sed 's/\/.*//' | tr -d ' ')
if [ -z "$SCORE" ]; then
    if grep -q "MAD_GOOD_BET" jd_approval.md; then
        SCORE=8
    elif grep -q "VERY_BAD_BET" jd_approval.md; then
        SCORE=2
    else
        SCORE=0
    fi
fi
export API_RESPONSE=$(cat jd_approval.md)
SCORE=${SCORE:-0}
echo "printing to slack (score: $SCORE): $API_RESPONSE"
if [ -n "$MESSAGE_ID" ]; then
    ./post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db-gemini
else
    ./post_slack.py "$API_RESPONSE"  
fi
cp -f jd_approval.md ../
