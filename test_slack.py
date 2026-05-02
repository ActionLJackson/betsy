from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
import os

slack_client = WebClient(token=os.environ.get("SLACK_BOT_TOKEN", "xoxb-dummy"))
print("Assuming token is valid in env if any")
