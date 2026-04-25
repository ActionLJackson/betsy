
GAME=$1
MESSAGE_ID=$2
#API_KEY="AQ.Ab8RN6KR_2Dyx5k9kCobwANRNjjTY2lwjq0mjNNvPgxbVcj_ow" #joe.irgon
#API_KEY="AQ.Ab8RN6Jb-zukrAsa9Oa0OlO1js8WKoccTE-G6-O5yB7he4-S7w" #wallstsports
#API_KEY="AQ.Ab8RN6Kr12sDQpreITb6g_geZT8fO2befU5WwrDDIbztgXXz8Q" #nicoleberry310
API_KEY="AQ.Ab8RN6JSXjrRAiC8qJK3LyrZAYprR8x2jHRXXSukJXtuRvTQYg" #josephirgon
#API_KEY=$(gcloud auth print-access-token)
API_ENDPOINT="aiplatform.googleapis.com"
TEXT="These are the Jonathan Davis' best bets for today in NHL (in attached jd_picks.md file). Extract mainly the 1+ unit plays and research those the most to see if it appears like a sharp play according to general side/total betting splits for NHL that are attached via markdown from DK, Circa and Pregame. Only take the betting splits seriously if there is at least a 20% gap and over 30K wagered (visible via Pregame), but consider it even more seriously if its significantly higher than average for the day for NHL. Also check general sentiment using other trusted nhl handicapping sources and latest injury news information from beat reporters on X or other social media platforms. If its a prop bet then the betting splits should just confirm whether the game should be expected to be higher or lower scoring and who should win the game will also be a slight indicator whether the prop has extra value."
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
            \"text\": \"$1\"
          },
          { 
            \"fileData\": {
              \"fileUri\": \"file://Users/joe/git/betsy/jd_picks.md\",
              \"mimeType\": \"text/markdown\"
            }
          },
          { 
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
    \"systemInstruction\": {
        \"parts\": [
        {
            \"text\": \"$TEXT\"
        }
      ]
    },
    \"generationConfig\": {
      \"temperature\": 0.00,
      \"maxOutputTokens\": 65535,
      \"topP\": 0.0,
      \"thinkingConfig\": {
        \"thinkingLevel\": \"HIGH\"
      }
    }
  }")

# Export the response as an environment variable if needed
export API_RESPONSE="$response"
#echo $API_RESPONSE | jq -r '[.. | .text? // empty] | join("")' > jd_approval.md  
echo $API_RESPONSE| tr -d '\000-\037' | jq -j '.[].candidates[].content.parts[].text' > jd_approval.md
#sed -i '' "1s|^|*========================== Gemini 3.0-pro: $GAME =========================*\n|" jd_approval.md
perl -i -pe "print \"**== Gemini 3.1-pro: JD Picks ===**\n\" if $. == 1" jd_approval.md
echo $API_RESPONSE > raw_response.json 
#echo $API_RESPONSE | jq -r '.candidates[0].content.parts[] | select(.text != null) | .text' > jd_approval2.html
export API_RESPONSE=$(cat jd_approval.md)


SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?/10' jd_approval.md | head -1 | cut -d'/' -f1)
SCORE=${SCORE:-0}
echo "Posting to slack (score: $SCORE): $API_RESPONSE"
python3 post_slack.py "$API_RESPONSE" nhl --score "$SCORE"
