
TEXT="Dig deep and try to find some good hidden advantages in the following bet: $1. Also consider the hidden advantages of the opposite side of the bet. If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the end of the conclusion paragraph. If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! One last note, if its a LIVE bet or 2H bet, please search for the halftime score and statistics and take this into account in your analysis. Lastly, if the player or team in question has a revenge narrative, or it's someone's birthday on the team, consider this a very strong factor."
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
        \"google_search\": {}
       }
    ]
  }")

# Export the response as an environment variable if needed
export API_RESPONSE="$response"
echo $API_RESPONSE | jq -r '[.. | .text? // empty] | join("")' > approval.html  
echo $API_RESPONSE > raw_response.json 
#echo $API_RESPONSE | jq -r '.candidates[0].content.parts[] | select(.text != null) | .text' > approval2.html
export API_RESPONSE=$(cat approval.html)

# Send it to Python script (pass as argument or read env in Python)
$(pyenv which python3) slack3.py "$API_RESPONSE" gemini