#!/usr/bin/env python3
"""
pikkit_alert_helper.py

Shared utility helper to handle HTTP 403 Forbidden errors from Pikkit API.
When 403 occurs:
1. Attempts to run refresh_pikkit_session.py --force (using stealth undetected-chromedriver).
2. If refresh succeeds, posts a positive Slack notification ("was successful in refreshing the authorization and was able to continue :)") and returns True so the caller can retry.
3. If refresh fails, posts a Slack alert warning that manual session refresh is needed and returns False.
"""

import os
import sys
import subprocess
from datetime import datetime

_ALERT_SENT = False


def verify_token_directly(session_id: str) -> bool:
    """Quickly tests a session_id against Pikkit API endpoint."""
    if not session_id:
        return False
    import requests
    url = "https://prod-website.pikkit.app/events/all"
    headers = {
        "Authorization": session_id,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
    }
    params = {
        "query_date": datetime.now().strftime("%Y-%m-%d"),
        "league_offset": 0
    }
    try:
        res = requests.get(url, headers=headers, params=params, timeout=10)
        return res.status_code == 200
    except Exception:
        return False


def post_slack_msg(msg: str):
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    post_slack_py = os.path.join(repo_dir, "post_slack.py")
    cmd = [sys.executable, post_slack_py, msg, "ai-service-plays"]
    try:
        subprocess.run(cmd, cwd=repo_dir, check=False)
    except Exception as e:
        print(f"Failed to send Slack alert via post_slack.py: {e}", file=sys.stderr)


def handle_pikkit_403(script_name: str, details: str = "") -> bool:
    """
    Handles Pikkit HTTP 403 Forbidden error:
    - Runs refresh_pikkit_session.py --force
    - Returns True if session was refreshed and verified (allowing caller to retry with new token)
    - Returns False if refresh failed, posting a Slack warning alert.
    """
    global _ALERT_SENT
    if _ALERT_SENT:
        return False
    _ALERT_SENT = True

    repo_dir = os.path.dirname(os.path.realpath(__file__))
    refresh_script = os.path.join(repo_dir, "refresh_pikkit_session.py")

    print(f"\n🔄 HTTP 403 encountered in {script_name}. Running refresh_pikkit_session.py --force --stealth...", file=sys.stderr)
    try:
        res = subprocess.run([sys.executable, refresh_script, "--force", "--stealth"], capture_output=True, text=True, cwd=repo_dir)
        print(f"refresh_pikkit_session output:\n{res.stdout}", file=sys.stderr)
    except Exception as e:
        print(f"Failed to execute refresh_pikkit_session.py: {e}", file=sys.stderr)

    # Re-read session ID from env or file
    new_token = None
    try:
        from refresh_pikkit_session import read_current_session_id
        new_token = read_current_session_id()
    except Exception:
        pass

    if new_token and verify_token_directly(new_token):
        os.environ["PIKKIT_SESSION_ID"] = new_token
        success_msg = (
            f"⚡ *PIKKIT AUTHORIZATION REFRESHED* ⚡\n"
            f"*Script:* `{script_name}`\n"
            f"*Status:* Encountered HTTP 403, but was successful in refreshing the authorization and was able to continue :) \n"
            f"*New Session ID:* `{new_token[:8]}...{new_token[-4:]}`"
        )
        print(f"\n✅  PIKKIT AUTHORIZATION REFRESHED SUCCESSFULLY FOR {script_name}", file=sys.stderr)
        post_slack_msg(success_msg)
        return True

    # Refresh failed
    failure_msg = (
        f"🚨 *PIKKIT SESSION EXPIRED / 403 FORBIDDEN* 🚨\n"
        f"*Script:* `{script_name}`\n"
        f"*Details:* {details or 'HTTP 403 Forbidden returned from Pikkit API.'}\n"
        f"*Status:* Automated session refresh attempt failed. Please refresh the Pikkit session token manually!"
    )
    print(f"\n⚠️  SENDING SLACK ALERT FOR FAILED PIKKIT 403 REFRESH: {script_name} - {details}", file=sys.stderr)
    post_slack_msg(failure_msg)
    return False


def send_pikkit_403_slack_alert(script_name: str, details: str = "") -> bool:
    return handle_pikkit_403(script_name, details)
