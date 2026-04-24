
GAME=$1
#API_KEY="AQ.Ab8RN6KR_2Dyx5k9kCobwANRNjjTY2lwjq0mjNNvPgxbVcj_ow" #joe.irgon
#API_KEY="AQ.Ab8RN6Jb-zukrAsa9Oa0OlO1js8WKoccTE-G6-O5yB7he4-S7w" #wallstsports
API_KEY="AQ.Ab8RN6Kr12sDQpreITb6g_geZT8fO2befU5WwrDDIbztgXXz8Q" #nicoleberry310
API_ENDPOINT="aiplatform.googleapis.com"
TEXT="Navigate to https://vsin.com/nhl/ and check if the newest blog post for today's date has been published yet. If so, read the article and analyze if it has any strong betting insights for today's NHL games. \
Please extract all 1 unit or higher plays and check your best sources to see if they are good +EV plays.  please share them in the output. If you find the article is not published yet, please output NO_UPDATES_YET."
MODEL_ID="gemini-3.1-pro-preview"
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
          },{ 
            \"fileData\": {
              \"fileUri\": \"gs://betsy-gpt-data/todays_splits/pregame_ml.md\",
              \"mimeType\": \"text/markdown\"
            }
          },
          { 
            \"fileData\": {
              \"fileUri\": \"gs://betsy-gpt-data/todays_splits/pregame_sides.md\",
              \"mimeType\": \"text/markdown\"
            }
          },
          { 
            \"fileData\": {
              \"fileUri\": \"gs://betsy-gpt-data/todays_splits/pregame_totals.md\",
              \"mimeType\": \"text/markdown\"
            }
          },
          { 
            \"fileData\": {
              \"fileUri\": \"gs://betsy-gpt-data/todays_splits/dk.all.md\",
              \"mimeType\": \"text/markdown\"
            }
          },
          { 
            \"fileData\": {
              \"fileUri\": \"gs://betsy-gpt-data/todays_splits/circa.all.md\",
              \"mimeType\": \"text/markdown\"
            }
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
      \"temperature\": 0.00,xm
      \"maxOutputTokens\": 65535,
      \"topP\": 0.00,
      \"thinkingConfig\": {
        \"thinkingLevel\": \"HIGH\"
      }
    }
  }")

# Export the response as an environment variable if needed
export API_RESPONSE="$response"
echo $API_RESPONSE | jq -r '[.. | .text? // empty] | join("")' > approval.md  
#sed -i '' "1s|^|*========================== Gemini 3.0-pro: $GAME =========================*\n|" approval.md
perl -i -pe "print \"*== Gemini 3.0-pro: $GAME ===*\n\" if $. == 1" approval.md
echo $API_RESPONSE > raw_response.json 
#echo $API_RESPONSE | jq -r '.candidates[0].content.parts[] | select(.text != null) | .text' > approval2.html
export API_RESPONSE=$(cat approval.md)

# Send it to Python script (pass as argument or read env in Python)=
python3 post_slack.py "$API_RESPONSE" nhl