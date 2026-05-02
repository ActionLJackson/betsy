import sys
from slack_sdk import WebClient

TOKEN = "xoxb-624891322981-10905874634738-fnf6yNN1XlC4ImKwnz6pQYXJ"
slack_client = WebClient(token=TOKEN)

try:
    for page in slack_client.conversations_list(types="public_channel,private_channel"):
        for channel in page["channels"]:
            if channel["name"] == "ai-service-plays":
                print(f"Found! ID is {channel['id']}")
except Exception as e:
    print(f"Error: {e}")
