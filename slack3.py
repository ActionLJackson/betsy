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
except Exception as e:
    print (e)  
    ch = "betsy-bb"

try:
    text = str(sys.argv[1]).replace("\\n", "\n")
except Exception as e:
    print (e)
    text = "no message"


response = slack_client.chat_postMessage(
    channel=ch,
    text=text
)


permalink_response = slack_client.chat_getPermalink(
    channel=response["channel"],
    message_ts=response["ts"]
)
print(permalink_response["permalink"])