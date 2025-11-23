#import os
#import time
import sys
from slackclient import SlackClient
# instantiate Slack client
slack_client = SlackClient("xoxb-624891322981-1292743175765-ptU1fMYpDYOdhtIyImLfZgg7")
# starterbot's user ID in Slack: value is assigned after the bot starts up
#starterbot_id = None
#ch = "betsy"

# 1. Handle the channel argument
try:
    ch = sys.argv[2]
except Exception as e:
    print(e)  # Python 3 requires parentheses
    ch = "betsy-bb"

# 2. Handle the text argument
try:
    # In Python 3, sys.argv is already a unicode string, but str() is safe to keep.
    text = str(sys.argv[1]).replace("\\n", "\n")
except Exception as e:
    print(e)  # Python 3 requires parentheses
    text = "no message"

# 3. Call the Slack API
# Note: Ensure slack_client is initialized before this block
slack_client.api_call(
    "chat.postMessage",
    channel=ch,
    text=text
)