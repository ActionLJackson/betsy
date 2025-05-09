import requests
import sys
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

call(["python", "slack.py", response.text, "perplexity"])
