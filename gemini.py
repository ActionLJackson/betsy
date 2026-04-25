#!/usr/bin/env python3
import requests
import sys
import os
from subprocess import call
from google import genai

client = genai.Client(api_key="AIzaSyACaYx6o_Ee-bKFMkp6Gzdd4lG4ccGynSE")

response = client.models.generate_content(
    model="gemini-2.5-flash", contents="Dig deep and try to find some good hidden advantages in the following match: " + sys.argv[1]
)
print((response.text))

response = requests.request("POST", url, json=payload, headers=headers)

call(["python3", "post_slack.py", response.text.encode('utf-8'), "perplexity"])

try:
    with open(sys.argv[2], 'w') as f:
        f.write(response.text.encode('utf-8'))
except Exception as e:
    print(e)
