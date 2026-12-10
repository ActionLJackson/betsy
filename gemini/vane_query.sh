#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"

GAME=$1
GAME_ID=$2
MESSAGE_ID=$3

# Google Drive markdown file to attach (must already be uploaded to your Drive)

# Build the full prompt (system instruction baked in for web UI)
FULL_PROMPT="If the play is within 8 hours of start time, you can use the combined betting split data as a basis to discover whether the selection is a sharp play: match the tournament name with the tournament section and look to the rightmost column to compare the handle and ticket %s to see if it's a sharp bet or not.

Dig deep and try to find some good hidden advantages in the following bet: $GAME. \
    Also consider the hidden advantages of the opposite side of the bet. \
    If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the very end of the output text.\
    If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. \
    Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! \
    Also, if you strongly agree or disagree with a play, at the end of the analysis also rank it on a scale of 0-10, with 10 being the strongest agreement, and 1 being the strongest disagreement. \
    You can use fractions to be more precise, for exampe, I would expect any bets that you strongly agree with would rank at a minimum of 7.5 on this scale, and a strong disagreement as a 2.5 or lower. \
    Lastly, if the player or team in question has a strong recent revenge narrative, or it's a starters birthday on the team, consider this a strong factor, but it has be their exact birthday, not week or month."

# POST to Vane search API
RESPONSE=$(curl -s -X POST http://localhost:3000/api/search \
  -H "Content-Type: application/json" \
  -d "{
    \"chatModel\": {
      \"providerId\": \"dbd03e82-289d-4f82-83eb-adf2baa2d351\",
      \"key\": \"llama3:70b\"
    },
    \"embeddingModel\": {
      \"providerId\": \"dbd03e82-289d-4f82-83eb-adf2baa2d351\",
      \"key\": \"llama3:70b\"
    },  
    \"optimizationMode\": \"quality\",
    \"sources\": [\"web\"],
    \"query\": $(echo "$FULL_PROMPT" | "$PYTHON_BIN" -c 'import json,sys; print(json.dumps(sys.stdin.read()))'),
    \"history\": [],
    \"systemInstructions\": \"Focus on providing technical and statistical analysis for sports betting value assessment.\",
    \"stream\": false
  }")

# Extract message + sources from the Vane JSON response
echo "$RESPONSE" | "$PYTHON_BIN" -c "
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

perl -i -pe "print \"*== Vane (web): $GAME ===*\n\" if \$. == 1" approval.md

# Archive raw response (plain text)
cp -f approval.md raw_response_${GAME_ID}.txt
tar -rvf ~/tmp/responses/raw_responses.tar.gz raw_response_*.txt
#rm -f raw_response_*.txt

export API_RESPONSE=$(cat approval.md)

# Send analysis to slack
# Extract score from approval.md so we can add the correct reactions to the original pick
SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?/10' approval.md | head -1 | cut -d'/' -f1)
SCORE=${SCORE:-5}
echo "printing to slack (score: $SCORE): $API_RESPONSE"
if [ -n "$MESSAGE_ID" ]; then
    ./post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE"
else
    ./post_slack.py "$API_RESPONSE" vane
fi
cp -f approval.md ../
