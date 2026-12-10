#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"
if [ "${ALLOW_OLLAMA:-0}" != "1" ] && [ "${OLLAMA_PAUSED:-1}" != "0" ]; then
  echo "PAUSED: Local Ollama script is paused (security hold). Set ALLOW_OLLAMA=1 to re-enable." >&2
  exit 42
fi

GAME=$1
GAME_ID=$2
MESSAGE_ID=$3


# Google Drive markdown files to attach (must already be uploaded to your Drive)

# Build the full prompt (system instruction baked in for web UI)
FULL_PROMPT="If the play is within a few hours of start time, you can use betting splits data as a basis to discover whether the selection is a major sport play — look at the total amount wagered, % of handle and tickets, and the opening/closing lines. If the total amount wagered is not well below average for that sport (use 30K as a baseline for low volume bets like totals, ML/RL/PL totals and 50K for sides) and/or the line movement and the handle is in the favor of the pick vs the tickets by at least 10% on every source then this should be considered a great sign. If it's a prop bet you can still use this data to affirm whether it lines up with a high or low scoring game and if the players side is more likely to overperform then the derivative markets should be positively affected.

Dig deep and try to find some good hidden advantages in the following bet: $GAME. \
    Also consider the hidden advantages of the opposite side of the bet. \
    If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the very end of the output text.\
    If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. 
    Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! \
    Also, if you strongly agree or disagree with a play, at the end of the analysis also rank it on a scale of 0-10, with 10 being the strongest agreement, and 1 being the strongest disagreement. \
    You can use fractions to be more precise, for exampe, I would expect any bets that you strongly agree with would rank at a minimum of 7.5 on this scale, and a strong disagreement as a 2.5 or lower. \
    Lastly, if the player or team in question has a strong recent revenge narrative, or it's a starters birthday on the team, consider this a strong factor, but it has be their exact birthday, not week or month."

# Use ollama_query.py (local Ollama endpoint, OpenAI-compatible API)
"$PYTHON_BIN" ./ollama_query.py "approval.html" "$FULL_PROMPT"

# ollama_query.py writes the answer to answer_approval.html — use that as approval.md
cp -f answer_approval.html approval.md

perl -i -pe "print \"*== Gemini (web): $GAME ===*\n\" if \$. == 1" approval.md

# Archive raw response (plain text)
cp -f approval.md raw_response_${GAME_ID}.txt
tar -rvf ~/tmp/responses/raw_responses.tar.gz raw_response_*.txt
rm -f raw_response_*.txt

export API_RESPONSE=$(cat approval.md)

# Send Gemini analysis to slack
# Extract score from approval.md so we can add the correct reactions to the original pick
SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' approval.md | head -1 | sed 's/\/.*//' | tr -d ' ')
if [ -z "$SCORE" ]; then
    if grep -q "MAD_GOOD_BET" approval.md; then
        SCORE=8
    elif grep -q "VERY_BAD_BET" approval.md; then
        SCORE=2
    else
        SCORE=5
    fi
fi
SCORE=${SCORE:-5}
echo "printing to slack (score: $SCORE): $API_RESPONSE"
if [ -n "$MESSAGE_ID" ]; then
    ./post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE"
else
    ./post_slack.py "$API_RESPONSE" gemini310
fi
cp -f approval.md ../
