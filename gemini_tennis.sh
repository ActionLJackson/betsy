#!/bin/bash

TEXT="Dig deep and try to find some good hidden advantages in the following match: $1"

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

# Send it to Python script (pass as argument or read env in Python)
python3 post_discord.py "$API_RESPONSE" gemini
