#!/usr/bin/env python3
import requests
import sys
import os
from subprocess import call

url = "https://api.perplexity.ai/chat/completions"

payload = {
    "model": "sonar-deep-research",
    "messages": [
        {
            "role": "system",
            "content": "Dig deep and try to find some good hidden advantages in these matches I'm going to ask you about"
        },
        {
            "role": "user",
            "content": sys.argv[1]
        }
    ]
}
headers = {
    "Authorization": "Bearer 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",
    "Content-Type": "application/json"
}

response = requests.request("POST", url, json=payload, headers=headers)

call(["python3", "post_slack.py", response.text.encode('utf-8'), "perplexity"])

try:
    with open(sys.argv[2], 'w') as f:
        f.write(response.text.encode('utf-8'))
except Exception as e:
    print(e)
