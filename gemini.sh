#!/bin/bash

TEXT="Dig deep and try to find some good hidden advantages in the following bet: $1. If you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the end of the conclusion paragraph. Anything other than strong agreement do not emit this keyword, thanks! "

response=$(curl -s "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent" \
  -H "X-goog-api-key: AIzaSyBZtnwhJU0fZ6vI_MbJKOi1hw-oESE0TKE" \
  -H "Content-Type: application/json" \
  -X POST \
  -d "{
    \"contents\": [
      {
        \"parts\": [
          {
            \"text\": \"$TEXT\"
          }
        ]
      }
    ]
  }")

# Export the response as an environment variable if needed
export API_RESPONSE="$response"
echo $API_RESPONSE > approval.html
if grep -q MAD_GOOD_BET approval.html; then
    echo "approved" > approval.html
    #python slack.py "GEMINI APPROVED BET^^^" service-plays
else
    echo "Not found" > apporval.html
fi
# Send it to Python script (pass as argument or read env in Python)
python slack.py "$API_RESPONSE" gemini
