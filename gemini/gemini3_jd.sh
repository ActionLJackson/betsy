#!/usr/bin/env bash

SPLITS_DIR=../todays_splits
SPLITS_CONTEXT=""

# MAJOR.md: load the 5 combined source files
MAJOR_FILES=("dk.all.md" "circa.all.md" "pregame_ml.md" "pregame_totals.md" "pregame_sides.md")
for fname in "${MAJOR_FILES[@]}"; do
    f="$SPLITS_DIR/$fname"
    [ -f "$f" ] || continue
    content=$(head -c 2000 "$f")
    SPLITS_CONTEXT="${SPLITS_CONTEXT}[${fname}]:\n${content}\n\n"
done

JD_PICKS_FILES=("jd_picks.md")
for fname in "${JD_PICKS_FILES[@]}"; do
    f="$SPLITS_DIR/$fname"
    if [ -f "$f" ]; then
        content=$(head -c 2000 "$f")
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

RESPONSE=$(curl -s -X POST http://10.0.0.239:3000/api/search \
  -H "Content-Type: application/json" \
  -d "{
    \"chatModel\": {
      \"providerId\": \"dbd03e82-289d-4f82-83eb-adf2baa2d351\",
      \"key\": \"gemma4:31b\"
    },
    \"embeddingModel\": {
      \"providerId\": \"dbd03e82-289d-4f82-83eb-adf2baa2d351\",
      \"key\": \"gemma4:31b\"
    },  
    \"optimizationMode\": \"$QUALITY\",
    \"sources\": [\"web\"],
    \"query\": $(echo "$FULL_PROMPT" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))'),
    \"history\": [],
    \"systemInstructions\": \"Focus on analyzing the bet using the bet split data provided and then search the internet for fundamental analysis of finding out why the sharps might like the game.\",
    \"stream\": false
  }")

# Extract message + sources from the Vane JSON response
echo "$RESPONSE" | python3 -c "
import json, sys
data = json.load(sys.stdin)
answer = data.get('message', '')
sources = data.get('sources', [])
print(answer)
if sources:
    print()
    print('**Sources:**')
    for i, s in enumerate(sources, 1):
        title = s.get('metadata', {}).get('title', 'Source')
        url   = s.get('metadata', {}).get('url', '')
        print(f'[{i}] {title} - {url}')
" > answer_approval.html

cp -f answer_approval.html approval.md
# ollama_query.py writes the answer to answer_jd_approval.html — use that as jd_approval.md
cp -f answer_jd_approval.html jd_approval.md

perl -i -pe "print \"**== Gemini (web): JD Picks ===**\n\" if \$. == 1" jd_approval.md
cp -f jd_approval.md raw_response.txt

export API_RESPONSE=$(cat jd_approval.md)

SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?/10' jd_approval.md | head -1 | cut -d'/' -f1)
SCORE=${SCORE:-0}
echo "Posting to slack (score: $SCORE): $API_RESPONSE"
./post_slack.py "$API_RESPONSE" nhl --score "$SCORE"
