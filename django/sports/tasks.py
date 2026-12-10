"""
Django 6.0+ Background Tasks Framework integration for Betsy.
"""
import logging
import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.tasks import task

from .slack_alerts import WebClient, resolve_channel, resolve_slack_token

logger = logging.getLogger(__name__)
REPO_DIR = Path(settings.BASE_DIR).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))
from venv_python import ensure_venv_env, resolve_venv_python  # noqa: E402


@task
def post_slack_alert_task(channel: str, message: str) -> dict:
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


@task
def check_starting_soon_alerts_task(dry_run: bool = False, channel: str = "ai-service-plays") -> dict:
    """
    Background task to evaluate upcoming games starting in < 45 minutes and post alerts.
    Runs immediately after monitor numbers are updated, or on-demand.
    """
    script = REPO_DIR / "check_starting_soon_alerts.py"
    if not script.exists():
        return {"status": "error", "message": f"Script not found at {script}"}

    py_bin = resolve_venv_python(REPO_DIR)
    cmd = [py_bin, "-u", str(script), "--channel", channel]
    if dry_run:
        cmd.append("--dry-run")

    env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
    env["PYTHONUNBUFFERED"] = "1"
    env["VSIN_CRON_ENABLED"] = "0"
    env["RUN_ALL_CRON"] = "0"

    logger.info("Executing check_starting_soon_alerts_task (cmd=%s)", cmd)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(REPO_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=900,
        )
        return {
            "status": "success" if proc.returncode == 0 else "failed",
            "exit_code": proc.returncode,
            "stdout_tail": proc.stdout[-500:] if proc.stdout else "",
            "stderr": proc.stderr[-500:] if proc.stderr else "",
        }
    except Exception as exc:
        logger.error("check_starting_soon_alerts_task failed: %s", exc, exc_info=True)
        return {"status": "error", "error": str(exc)}


@task
def run_all_monitors_task(force_morning: bool = False, dry_run: bool = False) -> dict:
    """
    Background task to run parallel monitors (Pikkit, DK/Circa, SBD, SICScore, Live Scores)
    and immediately execute check_starting_soon_alerts right after fresh numbers are written.
    """
    script = REPO_DIR / "run_all.py"
    if not script.exists():
        return {"status": "error", "message": f"Script not found at {script}"}

    py_bin = resolve_venv_python(REPO_DIR)
    cmd = [py_bin, "-u", str(script)]
    if force_morning:
        cmd.append("--force-morning")
    if dry_run:
        cmd.append("--dry-run")

    env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
    env["PYTHONUNBUFFERED"] = "1"
    env["VSIN_CRON_ENABLED"] = "0"
    env["RUN_ALL_CRON"] = "0"

    logger.info("Executing run_all_monitors_task (cmd=%s)", cmd)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(REPO_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=1500,
        )
        if proc.returncode != 0:
            logger.error("run_all_monitors_task failed with exit code %s:\nSTDOUT:\n%s\nSTDERR:\n%s",
                         proc.returncode, proc.stdout[-1000:] if proc.stdout else "", proc.stderr[-1000:] if proc.stderr else "")
        return {
            "status": "success" if proc.returncode == 0 else "failed",
            "exit_code": proc.returncode,
            "stdout_tail": proc.stdout[-500:] if proc.stdout else "",
            "stderr": proc.stderr[-500:] if proc.stderr else "",
        }
    except Exception as exc:
        logger.error("run_all_monitors_task failed: %s", exc, exc_info=True)
        return {"status": "error", "error": str(exc)}
