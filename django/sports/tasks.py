"""
Django 6.0+ Background Tasks Framework integration for Betsy.
"""
import logging
from django.tasks import task
from .slack_alerts import WebClient, resolve_channel, resolve_slack_token

logger = logging.getLogger(__name__)


@task
def post_slack_alert_task(channel: str, message: str):
    """
    Background task to post notifications to Slack without blocking HTTP request threads.
    """
    try:
        token = resolve_slack_token()
        client = WebClient(token=token)
        chan = resolve_channel(channel)
        response = client.chat_postMessage(channel=chan, text=message)
        logger.info("Slack task delivered to %s: %s", chan, response.get("ts"))
        return {"status": "success", "ts": response.get("ts")}
    except Exception as exc:
        logger.error("Slack task failed: %s", exc, exc_info=True)
        return {"status": "error", "error": str(exc)}
