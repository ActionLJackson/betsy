source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/betsy_venv_python.sh"
export GATEDATE=$(date +%Y-%m-%d)
export FILENAME="jd-picks-$GATEDATE.html"
if [ -f "$FILENAME" ] && grep -q "NOT_YET_FOUND" "$FILENAME"; then
  echo "Keyword 'NOT_YET_FOUND' found in $FILENAME. Exiting."
  exit 0
fi



TEXT="Dig deep and try to find some good hidden advantages in the bets posted by Johnahtan Davis on this blog https://vsin.com/nhl. The first entry should be for todays games, if it not then ignore it, it hasnt been posted yet just return the keyword NOT_YET_POSTED. Take only the 1 unit or higher plays, take into consideration his reasoning, but also consider the hidden advantages of the opposite side of the bet. If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the end of the conclusion paragraph. If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! Lastly, if the player or team in question has a revenge narrative, or it's someone's birthday on the team, consider this a very strong factor."
API_KEY="AQ.Ab8RN6KR_2Dyx5k9kCobwANRNjjTY2lwjq0mjNNvPgxbVcj_ow"
API_ENDPOINT="aiplatform.googleapis.com"
MODEL_ID="gemini-3-pro-preview"
GENERATE_CONTENT_API="streamGenerateContent"

response=$(curl -X POST \
-H "Content-Type: application/json" \
"https://${API_ENDPOINT}/v1/publishers/google/models/${MODEL_ID}:${GENERATE_CONTENT_API}?key=${API_KEY}" \
  -d "{
    \"contents\": [
      {
        \"role\": \"user\",
        \"parts\": [
          {
            \"text\": \"$TEXT\"
          }
        ]
      }
    ],
    \"tools\": [
      {
        \"google_search\": {}
       }
    ]
  }")

# Export the response as an environment variable if needed
export GATEDATE=$(date +%Y-%m-%d)
export API_RESPONSE="$response"
echo $API_RESPONSE | jq -r '[.. | .text? // empty] | join("")' > jd-picks-$GATEDATE.html    

export API_RESPONSE=$(cat jd-picks-$GATEDATE.html)
export GATEDATE=$(date +%Y-%m-%d)

# Send it to Python script (pass as argument or read env in Python)
"$PYTHON_BIN" post_slack.py "$API_RESPONSE" hockey