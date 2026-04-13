#import os
#import time
import sys
from slackclient import SlackClient
# instantiate Slack client
slack_client = SlackClient("xoxb-624891322981-10905874634738-fnf6yNN1XlC4ImKwnz6pQYXJ")
# starterbot's user ID in Slack: value is assigned after the bot starts up
#starterbot_id = None
#ch = "betsy"
try:
    ch = sys.argv[2]
except Exception as e:
    print(e)
    ch = "betsy-bb"

try:
    text = str(sys.argv[1]).replace("\\n", "\n")
except Exception as e:
    print(e)
    text = "no message"


response = slack_client.api_call(
        "chat.postMessage",
        channel=ch,
        text=text
    )

if response["ok"]:
    ts = response["ts"]
    channel = response["channel"]
    if channel == "C0AKB9MDDD2":
        permalink_response = slack_client.api_call(
            "chat.getPermalink",
            channel=channel,
            message_ts=ts
        )
        if permalink_response["ok"]:
            permalink = permalink_response["permalink"]
            with open("gemini-link.txt", "w") as f:
                f.write(permalink)
            f.close()
        
        else:
            print("Error getting permalink:", permalink_response["error"])
    else:
        print("Message posted to channel {} at {}".format(channel, ts))
else:
    print("Error posting message:", response["error"])
