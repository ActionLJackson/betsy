import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone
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

    fields = [
        {
            "type": "mrkdwn",
            "text": f"*Refreshed gap*\n{gap} (detected {detected_gap})",
        },
        {"type": "mrkdwn", "text": f"*Site agreement*\n{alert.source_count} sources"},
        {"type": "mrkdwn", "text": f"*Average score*\n{average}"},
        {"type": "mrkdwn", "text": f"*Models complete*\n{complete}/{len(provider_results)}"},
    ]
    super_score = getattr(snapshot, "super_grok_fable_avg_score", None)
    if super_score is None:
        try:
            from sports.analysis import super_grok_fable_average_score
            super_score = super_grok_fable_average_score(snapshot)
        except Exception:
            super_score = None
    if super_score is not None:
        fields.append({
            "type": "mrkdwn",
            "text": f"*Super Grok/Fable*\n{super_score:.1f}/10",
        })

    actions = [
        {
            "type": "button",
            "text": {"type": "plain_text", "text": "View analysis", "emoji": True},
            "url": alert.detail_url,
            "style": "primary",
            "action_id": f"view_auto_analysis_{alert.pk}",
        }
    ]

    # If alert is in #betsy-knn, provide option to post to its sport channel
    norm_chan = (getattr(alert, "slack_channel", "") or "").strip().lstrip("#").lower()
    sport_chan = sport_alert_channel(sport)
    if norm_chan in ("betsy-knn", "c02l4qt5ggz") and sport_chan and sport_chan != "betsy-knn":
        actions.append({
            "type": "button",
            "text": {"type": "plain_text", "text": f"📢 Post to #{sport_chan}", "emoji": True},
            "action_id": f"clone_to_sport_{alert.pk}",
            "value": json.dumps({"target_channel": sport_chan, "alert_id": alert.pk, "snapshot_id": str(getattr(snapshot, "pk", ""))}),
        })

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
            "fields": fields,
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": context_text}],
        },
        {
            "type": "actions",
            "elements": actions,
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


def sport_alert_channel(sport):
    sport_upper = (sport or "").upper().strip()
    if sport_upper in ("MLB", "BASEBALL") or sport_upper.startswith("MLB"):
        return "mlb"
    if sport_upper in ("TEN", "TENNIS", "ATP", "WTA") or sport_upper.startswith("TEN"):
        return "tennis"
    if sport_upper in ("CFB", "NCAAF", "NCAAFB", "COLLEGE_FOOTBALL", "COLLEGE-FOOTBALL") or sport_upper.startswith("CFB") or sport_upper.startswith("NCAAF"):
        return "cfb"
    if sport_upper in ("NFL", "FOOTBALL", "XFB", "UFL", "XFL") or sport_upper.startswith("NFL") or sport_upper.startswith("XFB") or sport_upper.startswith("UFL"):
        return "nfl"
    if sport_upper in ("NHL", "HOCKEY") or sport_upper.startswith("NHL"):
        return "hockey"
    if sport_upper in ("NBA", "BASKETBALL") or sport_upper.startswith("NBA"):
        return "nba"
    if sport_upper in ("WNBA", "WNB") or sport_upper.startswith("WNB"):
        return "wnba"
    if sport_upper in ("CBB", "NCAAB", "COLLEGE_BASKETBALL", "COLLEGE-BASKETBALL") or sport_upper.startswith("CBB") or sport_upper.startswith("NCAAB"):
        return "cbb"
    if sport_upper in ("UFC", "MMA", "BOX", "BOXING") or sport_upper.startswith("UFC") or sport_upper.startswith("BOX"):
        return "ufc"
    if sport_upper in ("CBA", "CBASE", "COLLEGE_BASEBALL", "COLLEGE-BASEBALL") or sport_upper.startswith("CBA"):
        return "cbase"
    if sport_upper in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport_upper.startswith("SOC"):
        return "world-cup"
    if sport_upper in ("OLY", "OLYMPICS") or sport_upper.startswith("OLY"):
        return "olympics"
    return "betsy"


def build_second_half_alert_blocks(snapshot, game):
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    sport = (game.get("sport") or "SPORTS").upper()
    away_score = game.get("away_score")
    home_score = game.get("home_score")
    score_text = "Halftime score unavailable"
    if away_score is not None and home_score is not None:
        score_text = f"{away} {away_score} - {home} {home_score}"

    started = getattr(snapshot, "second_half_deep_think_started_at", None) or getattr(snapshot, "second_half_deep_think_detected_at", None)
    completed = getattr(snapshot, "second_half_deep_think_completed_at", None) or timezone.now()
    elapsed_str = ""
    if started and completed:
        try:
            if timezone.is_aware(started) and timezone.is_naive(completed):
                completed = timezone.make_aware(completed, started.tzinfo)
            elif timezone.is_naive(started) and timezone.is_aware(completed):
                started = timezone.make_aware(started, completed.tzinfo)
            secs = max(0, int((completed - started).total_seconds()))
            mins = secs // 60
            rem_secs = secs % 60
            elapsed_str = f"{mins}m {rem_secs:02d}s" if mins else f"{secs}s"
        except Exception:
            pass

    time_badge = f" | ⏱️ *Analysis Time:* {elapsed_str}" if elapsed_str else ""

    summary = (getattr(snapshot, "ai_summary", "") or "").strip()
    status = getattr(snapshot, "second_half_deep_think_status", "")
    error_msg = getattr(snapshot, "second_half_deep_think_error", "")
    detail_root = os.environ.get(
        "BETSY_ANALYSIS_BASE_URL",
        "https://betsy.gpt-bet.com/betsy/analysis",
    ).rstrip("/")
    detail_url = f"{detail_root}/{snapshot.pk}"

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"{sport} Halftime Deep Think", "emoji": True},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*{away} @ {home}*\n*Halftime:* {score_text}{time_badge}",
            },
        },
    ]
    if status == "error" and error_msg:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"⚠️ *Analysis Encountered Error ({elapsed_str}):*\n{error_msg}"},
            }
        )
    elif summary:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*2H Recommendation & Value Target*\n{summary[:2800]}"},
            }
        )
    blocks.append(
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "View Deep Think analysis", "emoji": True},
                    "url": detail_url,
                    "style": "primary",
                    "action_id": f"view_second_half_deep_think_{snapshot.pk}",
                }
            ],
        }
    )
    return blocks, detail_url


def post_second_half_alert(snapshot, game):
    blocks, detail_url = build_second_half_alert_blocks(snapshot, game)
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    sport = (game.get("sport") or "SPORTS").upper()
    summary = (getattr(snapshot, "ai_summary", "") or "Second-half analysis is ready.").strip()
    status = getattr(snapshot, "second_half_deep_think_status", "")
    if status == "error":
        alert_msg = f"{sport} Halftime Deep Think Error: {away} @ {home} - {getattr(snapshot, 'second_half_deep_think_error', 'Error')} {detail_url}"
    else:
        alert_msg = f"{sport} Halftime Deep Think: {away} @ {home} - {summary[:500]} {detail_url}"
    response = WebClient(token=resolve_slack_token()).chat_postMessage(
        channel=resolve_channel(sport_alert_channel(sport)),
        text=alert_msg,
        blocks=blocks,
    )
    return response["ts"]
