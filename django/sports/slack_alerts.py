import os
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from dotenv import load_dotenv
from slack_sdk import WebClient


REPO_DIR = Path(__file__).resolve().parents[2]
SLACK_TOKEN_ENVS = (
    "PICKALERTS_SLACK_TOKEN",
    "PICKALERTS_BOT_TOKEN",
    "SLACK_API_KEY",
    "SLACK_API_TOKEN",
    "SLACK_BOT_TOKEN",
)


def load_betsy_environment():
    for filename in (".env", ".env.local", "env.txt"):
        load_dotenv(REPO_DIR / filename, override=False)


def resolve_slack_token():
    load_betsy_environment()
    for name in SLACK_TOKEN_ENVS:
        token = os.environ.get(name)
        if token:
            return token
    raise RuntimeError(
        "Slack token is not configured. Set PICKALERTS_SLACK_TOKEN or SLACK_BOT_TOKEN."
    )


def resolve_channel(channel):
    if not channel:
        override = os.environ.get("SLACK_CHANNEL_OVERRIDE")
        channel = override or "betsy"
    if channel.startswith(("#", "C", "G", "D")):
        return channel
    return f"#{channel}"


def slack_timestamp(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=ZoneInfo(settings.TIME_ZONE))
    return int(value.timestamp())


def build_auto_alert_blocks(alert, snapshot, provider_results):
    game = snapshot.raw_data.get("game") or {}
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    sport = game.get("sport_prefix") or game.get("sport") or ""
    start_timestamp = slack_timestamp(alert.game_start)
    gap = f"{alert.combined_gap:+.1f}"
    detected_gap = (
        f"{alert.detected_combined_gap:+.1f}"
        if alert.detected_combined_gap is not None
        else "N/A"
    )
    average = f"{alert.average_score:.2f}/10"
    complete = sum(1 for result in provider_results if result["status"] == "complete")
    failures = [result["label"] for result in provider_results if result["status"] != "complete"]
    fallback_time = alert.game_start.strftime("%b %-d at %-I:%M %p")

    context_text = (
        f"{sport} | <!date^{start_timestamp}^{{date_short_pretty}} at {{time}}|{fallback_time}>"
    )
    if failures:
        context_text += f" | Unavailable: {', '.join(failures)}"

    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "Betsy model alert", "emoji": True},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*{away} @ {home}*\n*Pick:* {snapshot.selection_text}",
            },
        },
        {
            "type": "section",
            "fields": [
                {
                    "type": "mrkdwn",
                    "text": f"*Refreshed gap*\n{gap} (detected {detected_gap})",
                },
                {"type": "mrkdwn", "text": f"*Site agreement*\n{alert.source_count} sources"},
                {"type": "mrkdwn", "text": f"*Average score*\n{average}"},
                {"type": "mrkdwn", "text": f"*Models complete*\n{complete}/{len(provider_results)}"},
            ],
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": context_text}],
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "View analysis", "emoji": True},
                    "url": alert.detail_url,
                    "style": "primary",
                    "action_id": f"view_auto_analysis_{alert.pk}",
                }
            ],
        },
    ]


def post_auto_alert(alert, snapshot, provider_results):
    client = WebClient(token=resolve_slack_token())
    text = (
        f"Betsy model alert: {snapshot.selection_text} "
        f"({alert.average_score:.2f}/10, gap {alert.combined_gap:+.1f})"
    )
    response = client.chat_postMessage(
        channel=resolve_channel(alert.slack_channel),
        text=text,
        blocks=build_auto_alert_blocks(alert, snapshot, provider_results),
    )
    return response["ts"]
