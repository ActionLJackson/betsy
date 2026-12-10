#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"
if [ "${ALLOW_OLLAMA:-0}" != "1" ] && [ "${OLLAMA_PAUSED:-1}" != "0" ]; then
  echo "PAUSED: Local Ollama script is paused (security hold). Set ALLOW_OLLAMA=1 to re-enable." >&2
  exit 42
fi

GAME=$1
MESSAGE_ID=$2


# Build the full prompt (system instruction baked in for web UI)
FULL_PROMPT="Dig deep and try to find some good hidden advantages in the following bet: $GAME. \
    Also consider the hidden advantages of the opposite side of the bet. \
    If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the very end of the output text.\
    If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. 
    Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! \
    Also, if you strongly agree or disagree with a play, at the end of the analysis also rank it on a scale of 0-10, with 10 being the strongest agreement, and 1 being the strongest disagreement. \
    You can use fractions to be more precise, for exampe, I would expect any bets that you strongly agree with would rank at a minimum of 7.5 on this scale, and a strong disagreement as a 2.5 or lower. \
    Lastly, if the player or team in question has a recent revenge narrative, or it's someone's birthday on the team, consider this a very strong factor, but it has be their exact birthday, not week or month."

# Use ollama_query.py (local Ollama endpoint, OpenAI-compatible API)
"$PYTHON_BIN" ./ollama_query.py "approval.html" "$FULL_PROMPT"

# ollama_query.py writes the answer to answer_approval.html — use that as approval.md
cp -f answer_approval.html approval.md

perl -i -pe "print \"*== Gemini (web): $GAME ===*\n\" if \$. == 1" approval.md
cp -f approval.md raw_response.txt

export API_RESPONSE=$(cat approval.md)

# Send Gemini analysis to slack
# If MESSAGE_ID is set, reply into the thread of the original pick post;
# otherwise fall back to posting directly in the gemini channel.
if [ -n "$MESSAGE_ID" ]; then
    ./post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID"
else
    ./post_slack.py "$API_RESPONSE" gemini
fi
cp -f approval.md ../
cp -f gemini-link.txt ../