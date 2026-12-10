source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"
if [ "${ALLOW_OLLAMA:-0}" != "1" ] && [ "${OLLAMA_PAUSED:-1}" != "0" ]; then
  echo "PAUSED: Local Ollama script is paused (security hold). Set ALLOW_OLLAMA=1 to re-enable." >&2
  exit 42
fi

GAME=$1
GAME_ID=$2
MESSAGE_ID=$3
#API_KEY="AQ.Ab8RN6KR_2Dyx5k9kCobwANRNjjTY2lwjq0mjNNvPgxbVcj_ow" #joe.irgon
#API_KEY="AQ.Ab8RN6Jb-zukrAsa9Oa0OlO1js8WKoccTE-G6-O5yB7he4-S7w" #wallstsports
#API_KEY="AQ.Ab8RN6Kr12sDQpreITb6g_geZT8fO2befU5WwrDDIbztgXXz8Q" #nicoleberry310
#API_KEY="AQ.Ab8RN6JSXjrRAiC8qJK3LyrZAYprR8x2jHRXXSukJXtuRvTQYg" #josephirgon
#API_KEY=$(gcloud auth print-access-token)
#API_ENDPOINT="aiplatform.googleapis.com"
TEXT="Dig deep and try to find some good hidden advantages in the following bet: $1. \
    Also consider the hidden advantages of the opposite side of the bet. \
    If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the very end of the output text.\
    If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. 
    Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! \
    Also, if you strongly agree or disagree with a play, at the end of the analysis also rank it on a scale of 0-10, with 10 being the strongest agreement, and 1 being the strongest disagreement. \
    You can use fractions to be more precise, for exampe, I would expect any bets that you strongly agree with would rank at a minimum of 7.5 on this scale, and a strong disagreement as a 2.5 or lower. \
    Lastly, if the player or team in question has a strong recent revenge narrative, or it's a starters birthday on the team, consider this a strong factor, but it has be their exact birthday, not week or month."
MODEL_ID="llama-3.3-70b-versatile"
#ENERATE_CONTENT_API="streamGenerateContent"

#export GROQ_API_KEY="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"
"$PYTHON_BIN" run_ollama.py "$MODEL_ID" "$TEXT"

# Export the response as an environment variable if needed
export API_RESPONSE="$response"
#echo $API_RESPONSE | jq -r '[.. | .text? // empty] | join("")' > approval.md  
#echo $API_RESPONSE| tr -d '\000-\037' | jq -j '.[].candidates[].content.parts[].text' > approval.md
sed -i '' "1s|^|*========================== Gemini 3.0-pro: $GAME =========================*\n|" approval.md
#perl -i -pe "print \"*== Gemini 3.1-pro-preview: $GAME ===*\n\" if $. == 1" approval.md
echo $API_RESPONSE > raw_response_$GAME_ID.json 
tar -rvf ~/tmp/responses/raw_responses.tar.gz raw_response_*.json
rm raw_response_*.json
#echo $API_RESPONSE | jq -r '.candidates[0].content.parts[] | select(.text != null) | .text' > approval2.md
export API_RESPONSE=$(cat approval.md)

# Send Gemini analysis to slack
# Extract score from approval.md so we can add the correct reactions to the original pick
SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?/10' approval.md | head -1 | cut -d'/' -f1)
SCORE=${SCORE:-5}
echo "Posting to slack (score: $SCORE): $API_RESPONSE"
if [ -n "$MESSAGE_ID" ]; then
    ./post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE"
else
    ./post_slack.py "$API_RESPONSE" gemini310
fi
cp -f approval.md ../
