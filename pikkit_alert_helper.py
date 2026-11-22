#!/usr/bin/env python3
"""
pikkit_alert_helper.py

Shared utility helper to handle HTTP 403 Forbidden errors from Pikkit API.
When 403 occurs:
- Posts a Slack alert to #betsy-knn notifying the user that the Pikkit session is expired.
- Does NOT attempt to automatically run refresh_pikkit_session.py.
"""

import os
import sys
import subprocess
from datetime import datetime

_ALERT_SENT = False


WATCHDOG_SLACK_CHANNEL = os.environ.get("BETSY_WATCHDOG_CHANNEL", "betsy-watchfrog")


def post_slack_msg(msg: str, channel: str = WATCHDOG_SLACK_CHANNEL):
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    post_slack_py = os.path.join(repo_dir, "post_slack.py")
    cmd = [sys.executable, post_slack_py, msg, channel]
    try:
        subprocess.run(cmd, cwd=repo_dir, check=False)
    except Exception as e:
        print(f"Failed to send Slack alert via post_slack.py: {e}", file=sys.stderr)


def handle_pikkit_403(script_name: str, details: str = "") -> bool:
    """
    Handles Pikkit HTTP 403 Forbidden error:
    - Posts a plain-English Slack notification to #betsy-watchfrog.
    - Returns False so callers do not proceed with invalid auth.
    """
    global _ALERT_SENT
    if _ALERT_SENT:
        return False
    _ALERT_SENT = True

    failure_msg = (
        "🐸 *Betsy Status Update*\n"
        "⚠️ Our Pikkit splits feed is temporarily paused atm while we refresh our session. "
        "We should be back up soon. For now, if you're making a big bet, check the Pikkit numbers manually."
    )
    print(f"\n⚠️  SENDING SLACK ALERT TO #{WATCHDOG_SLACK_CHANNEL} FOR PIKKIT 403: {script_name} - {details}", file=sys.stderr)
    post_slack_msg(failure_msg, channel=WATCHDOG_SLACK_CHANNEL)
    return False


def send_pikkit_403_slack_alert(script_name: str, details: str = "") -> bool:
    return handle_pikkit_403(script_name, details)

