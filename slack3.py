#import os
#import time
import sys
from slack_sdk import WebClient

# instantiate Slack client
slack_client = WebClient(token="xoxb-624891322981-1292743175765-ptU1fMYpDYOdhtIyImLfZgg7")
# starterbot's user ID in Slack: value is assigned after the bot starts up
#starterbot_id = None
#ch = "betsy"

try:
    ch = sys.argv[2]
except IndexError:
    ch = "betsy-bb"
except Exception as e:
    print(f"Error getting channel: {e}")
    ch = "betsy-bb"

try:
    text = sys.argv[1].replace("\\n", "\n")
except IndexError:
    text = "no message"
except Exception as e:
    print(f"Error getting text: {e}")
    text = "no message"

response = slack_client.api_call(
        "chat.postMessage",
        channel=ch,
        text=text
    )

if response["ok"]:
    ts = response["ts"]
    channel = response["channel"]
    if channel == "gemini":
        permalink_response = slack_client.api_call(
            "chat.getPermalink",
            channel=channel,
            message_ts=ts
        )
        if permalink_response["ok"]:
            permalink = permalink_response["permalink"]
            with open("gemini-link.txt", "w") as f:
                f.write(permalink)
        else:
            print(f"Error getting permalink: {permalink_response['error']}")
    else:
        print(f"Message posted to channel {channel} at {ts}")
else:
    print(f"Error posting message: {response['error']}")