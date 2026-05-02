import sys
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

TOKEN = "xoxb-624891322981-10905874634738-fnf6yNN1XlC4ImKwnz6pQYXJ"
slack_client = WebClient(token=TOKEN)

try:
    # Just grab any message from the channel to get a TS
    resp = slack_client.conversations_history(channel="C06PFL12345") # Wait, I don't know the ID!
except Exception as e:
    pass

try:
    # Let's try to post a message first
    resp = slack_client.chat_postMessage(channel="#ai-service-plays", text="test")
    ts = resp["ts"]
    channel_id = resp["channel"]
    print(f"Posted message. TS: {ts}, Channel ID: {channel_id}")
    
    # Try reacting with the channel name
    try:
        slack_client.reactions_add(channel="#ai-service-plays", name="thumbsup", timestamp=ts)
        print("Reactions add works with channel name!")
    except SlackApiError as e:
        print(f"Reactions add with name failed: {e}")
        
    # Clean up
    slack_client.chat_delete(channel=channel_id, ts=ts)
except Exception as e:
    print(f"Error: {e}")
