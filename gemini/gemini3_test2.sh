#!/bin/bash
export GAME="$1"
TEXT=$(cat <<'EOF' 
Dig deep and try to find some good hidden advantages in the following bet: $GAME. 
Also consider the hidden advantages of the opposite side of the bet. If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the very end of the output text. 
If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! 
Lastly, if the player or team in question has a revenge narrative, or it's someone's birthday on the team, consider this a very strong factor, but it has to be the exact day of their player or coaches birthday, and the revenge should be either their first opportunity for it after a trade or release, or revenge from a significant game in the past like a playoff loss or a big blowout loss.
EOF
)
echo $TEXT
API_KEY="AQ.Ab8RN6KR_2Dyx5k9kCobwANRNjjTY2lwjq0mjNNvPgxbVcj_ow"
API_ENDPOINT="aiplatform.googleapis.com"
MODEL_ID="gemini-3-flash-preview"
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
        \"googleSearch\": {}
       }
    ],
    \"generationConfig\": {
      \"temperature\": 0.0711,
      \"maxOutputTokens\": 65535,
      \"topP\": 0.95,
      \"thinkingConfig\": {
        \"thinkingLevel\": \"HIGH\"
      }
    }
  }")

# Export the response as an environment variable if needed
export API_RESPONSE="$response"
echo $API_RESPONSE | jq -r '[.. | .text? // empty] | join("")' > approval.html  
#sed -i '' "1s|^|*========================== Gemini 3.0-pro: $GAME =========================*\n|" approval.html
perl -i -pe 'print "*========= Gemini 3.0-pro: $ENV{GAME} =========*\n" if $. == 1' approval.html
echo $API_RESPONSE > raw_response.json 
#echo $API_RESPONSE | jq x-r '.candidates[0].content.parts[] | select(.text != null) | .text' > approval2.html
export API_RESPONSE=$(cat approval.html)

# Send it to Python script (pass as argument or read env in Python)
python ../slack.py "$API_RESPONSE" gemini
cp -f approval.html ../
cp -f gemini-link.txt ../
