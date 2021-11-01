#import os
#import time
import sys
from slackclient import SlackClient
# instantiate Slack client
slack_client = SlackClient("xoxb-624891322981-1292743175765-ptU1fMYpDYOdhtIyImLfZgg7")
# starterbot's user ID in Slack: value is assigned after the bot starts up
#starterbot_id = None
#ch = "betsy"
try:
    ch = sys.argv[2]
except:
    ch = "betsy"

slack_client.api_call(
        "chat.postMessage",
        channel=ch,
        text=sys.argv[1]
    )