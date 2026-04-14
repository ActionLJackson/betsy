#!/bin/bash

TEXT="Navigate to https://vsin.com/nhl, navigate the latest blog post and read it, extract the selections that are 1 unit or higher. Summarize the author's possible reasons for choosing hese as his srongest selections. Then check the web ane see if you can corroborate that these are good selections. Rank them in your own confidence combined with how many units he put, but again only select the 1unit+ picks."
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
export MODEL="gemini-2.5-pro"
export TOKEN=$(gcloud auth print-access-token)
#export TEXT="$1"

# The corrected cURL command
response=$(curl -X POST \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json; charset=utf-8" \
  "https://${REGION}-aiplatform.googleapis.com/v1/projects/${PROJECT_ID}/locations/${REGION}/publishers/google/models/${MODEL}:generateContent" \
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

export API_RESPONSE=$(cat approval.html)

# Send it to Python script (pass as argument or read env in Python)
python3 post_discord.py "$API_RESPONSE" gemini
