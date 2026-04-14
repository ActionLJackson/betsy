#!/bin/bash

TEXT="Dig deep and try to find some good hidden advantages in the following bet: $1. Also consider the hidden advantages of the opposite side of the bet. If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the end of the conclusion paragraph. If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! One last note, if its a LIVE bet or 2H bet, please search for the halftime score and statistics and take this into account in your analysis."

# response=$(curl -s "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent" \
#   -H "X-goog-api-key: AIzaSyBZtnwhJU0fZ6vI_MbJKOi1hw-oESE0TKE" \
#   -H "Content-Type: application/json" \
#   -X POST \
#   -d "{
#     \"contents\": [
#       {
#         \"parts\": [
#           {
#             \"text\": \"$TEXT\"
#           }
#         ]
#       }
#     ],
#     \"tools\": [
#       {
#         \"google_search_retrieval\": {}
#        }
#     ]
#   }")


# Define your variables first for clarity
export PROJECT_ID="lunar-goal-219003"
export REGION="us-central1"
export MODEL="gemini-3.0-pro-preview"
export TOKEN=$(gcloud auth print-access-token)
#export TEXT="$1"

# The corrected cURL command
response=$(curl -X POST \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json; charset=utf-8" \
  "https://${REGION}-aiplatform.googleapis.com/v1beta/projects/${PROJECT_ID}/locations/${REGION}/publishers/google/models/${MODEL}:generateContent" \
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
echo $response
echo $API_RESPONSE | jq -r '.candidates[0].content.parts[0].text' > approval.html    

export API_RESPONSE=$(cat approval.html)

# Send it to Python script (pass as argument or read env in Python)
#python3 post_discord.py "$API_RESPONSE" gemini
