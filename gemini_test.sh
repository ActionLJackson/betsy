#!/bin/bash

TEXT="Dig deep and try to find some good hidden advantages in the following bet: $1. Also consider the hidden advantages of the opposite side of the bet. If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the end of the conclusion paragraph. If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! "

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
export MODEL="gemini-2.5-pro"
export TOKEN="ya29.A0AS3H6Nyyevja8w7GZRTgNccvHd4K2mmg3Wrpfyjs_hfYt2ccZk_iW7vDPBYWXCo9DgahVg7t36ibcZbY1yMHymWUDFd6RcbwiXqTF--wY_zks71vtAuwugMvtWt7mT7r07UM6iGL4V5fosp7XPGcaTx95HQEkMLfOKwlGZfNs-dRsoppWH5qK_grreCJGM_Lf07czp_pH9noaCgYKAbkSARASFQHGX2MiLHxhABNxgvkmIumP4w6lhw0211"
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
echo $API_RESPONSE > approval.html

# Send it to Python script (pass as argument or read env in Python)
python slack.py "$API_RESPONSE" gemini
