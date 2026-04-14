
GAME=$1
#API_KEY="AQ.Ab8RN6KR_2Dyx5k9kCobwANRNjjTY2lwjq0mjNNvPgxbVcj_ow" #joe.irgon
#API_KEY="AQ.Ab8RN6Jb-zukrAsa9Oa0OlO1js8WKoccTE-G6-O5yB7he4-S7w" #wallstsports
#API_KEY="AQ.Ab8RN6Kr12sDQpreITb6g_geZT8fO2befU5WwrDDIbztgXXz8Q" #nicoleberry310
API_KEY="AQ.Ab8RN6JSXjrRAiC8qJK3LyrZAYprR8x2jHRXXSukJXtuRvTQYg" #josephirgon
#API_KEY=$(gcloud auth print-access-token)
API_ENDPOINT="aiplatform.googleapis.com"
TEXT="The following is Jonathan Davis' best bets for today in NHL \n\n $1 \n \n. Extract mainly the 1+ unit plays and research those the most to see if it appears like a sharp play according to general side/total betting splits: https://pregame.com/game-center/?d=NaN&t=2&l=6&a=2&s=AwayRot&m=false&b=undefined&o=Current&c=All&k= . Only take the betting splits seriously if there is at least a 20% gap and over 30K wagered, but consider it more if its considerably higher than average for the day. Also check general sentiment using other trusted nhl handicapping sources and latest injury news information from beat reporters on X or other social media platforms."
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
      \"temperature\": 0.00,
      \"maxOutputTokens\": 65535,
      \"topP\": 0.0711,
      \"thinkingConfig\": {
        \"thinkingLevel\": \"HIGH\"
      }
    }
  }")

# Export the response as an environment variable if needed
export API_RESPONSE="$response"
#echo $API_RESPONSE | jq -r '[.. | .text? // empty] | join("")' > jd_approval.html  
echo $API_RESPONSE| tr -d '\000-\037' | jq -j '.[].candidates[].content.parts[].text' > jd_approval.html
#sed -i '' "1s|^|*========================== Gemini 3.0-pro: $GAME =========================*\n|" jd_approval.html
perl -i -pe "print \"*== Gemini 3.1-pro: JD Picks ===*\n\" if $. == 1" jd_approval.html
echo $API_RESPONSE > raw_response.json 
#echo $API_RESPONSE | jq -r '.candidates[0].content.parts[] | select(.text != null) | .text' > jd_approval2.html
export API_RESPONSE=$(cat jd_approval.html)

# Send it to Python script (pass as argument or read env in Python)=
echo "printing to slack: $API_RESPONSE"
python3 post_discord.py "$API_RESPONSE" nhl 
#cp -f jd_approval.html ../
#cp -f gemini-link.txt ../
