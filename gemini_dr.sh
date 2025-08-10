#!/bin/bash

# TEXT="Dig deep and try to find some good hidden advantages in the following bet: $1"

# response=$(curl -s "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent" \
#   -H "X-goog-api-key: AIzaSyBZtnwhJU0fZ6vI_MbJKOi1hw-oESE0TKE" \
#   -H "Content-Type: application/json" \
#   -X POST \
#  -d "{
#     \"contents\": [
#       {
#         \"parts\": [
#           {
#             \"text\": \"$TEXT\"
#           }
#         ]
#       },
#     \"answerGenerationMode\": \"research\"
#     ]
#   }")


# curl -X POST  \
# -H "Content-Type: application/json" \
# "https://discoveryengine.googleapis.com/v1alpha/projects/190354523206/locations/global/collections/default_collection/engines/betsy_1753971337302/servingConfigs/default_search:search" \
# -d '{"grant_type"="client_credential",client_id="190354523206-0emclr9picf3dofdp6uklo100d0tnodm.apps.googleusercontent.com","client_secret"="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","query":"Dig deep and try to find some good hidden advantages in the following bet: Learner Tien ( -125 ) vs Reilly Opelka","pageSize":10,"queryExpansionSpec":{"condition":"AUTO"}, "answerGenerationMode": "research", "spellCorrectionSpec":{"mode":"AUTO"},"languageCode":"en-US","contentSearchSpec":{"extractiveContentSpec":{"maxExtractiveAnswerCount":1}},"userInfo":{"timeZone":"America/New_York"}}'

#  response=$(curl -s curl -X POST \
#  -H "Authorization: Bearer AIzaSyBZtnwhJU0fZ6vI_MbJKOi1hw-oESE0TKE" \
#  -H "Content-Type: application/json" \
#  -H "X-Goog-User-Project: capable-arbor-200815" \
# "https://discoveryengine.googleapis.com/v1alpha/projects/capable-arbor-200815/locations/global/collections/default_collection/engines/betsy_1753971337302/assistants/default_assistant:streamAssist" \
#  -d '{
#        "query": {
#          "text": "Dig deep and try to find some good hidden advantages in the following bet: Learner Tien ( -125 ) vs Reilly Opelka"
#          },
#        "answerGenerationMode": "research"
#      }')

# curl -X POST \
# -H "Authorization: Bearer AIzaSyBZtnwhJU0fZ6vI_MbJKOi1hw-oESE0TKE \
# -H "Content-Type: application/json" \
# -H "X-Goog-User-Project: capable-arbor-200815" \
# "https://discoveryengine.googleapis.com/v1/projects/capable-arbor-200815/locations/global/collections/default_collection/engines/betsy_1753971337302/assistants/default_assistant:streamAssist" \
# -d '{
#      "query": {
#        "text": "Dig deep and try to find some good hidden advantages in the following bet: Learner Tien vs Reilly Opelka"
#      },
#      "agentsSpec": {
#        "agentSpecs": {
#          "agentId": "deep_research"
#        }
#      },
#      "toolsSpec": {
#        "vertexAiSearchSpec": {
#          "dataStoreSpecs": {
#            "dataStore": "projects/capable-arbor-200815/locations/global/collections/default_collection/datastores/DATA_STORE_ID"
#          }
#        },
#        "webGroundingSpec": {}
#      }
#     }'


# curl -X POST -H "Authorization: Bearer AIzaSyBZtnwhJU0fZ6vI_MbJKOi1hw-oESE0TKE" \
# -H "Content-Type: application/json" \
# "https://discoveryengine.googleapis.com/v1alpha/projects/190354523206/locations/global/collections/default_collection/engines/betsy_1753971337302/servingConfigs/default_search:search" \
# -d '{"query":"<QUERY>","pageSize":10,"queryExpansionSpec":{"condition":"AUTO"},"spellCorrectionSpec":{"mode":"AUTO"},"languageCode":"en-US","contentSearchSpec":{"extractiveContentSpec":{"maxExtractiveAnswerCount":1}},"userInfo":{"timeZone":"America/New_York"}}'
7CLLLcw6u2_Yi.Y$


# response=$(curl -X POST \
#       -d "grant_type=client_credentials&client_id=190354523206-0emclr9picf3dofdp6uklo100d0tnodm.apps.googleusercontent.com&client_secret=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" \
#       "https://oauth2.googleapis.com/token")

# Export the response as an environment variable if needed
export API_RESPONSE="$response"
echo $response
# Send it to Python script (pass as argument or read env in Python)
#python slack.py "$API_RESPONSE" gemini
