import hashlib
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Lock, Thread

import fcntl

from django.db import close_old_connections, connection, transaction
from django.utils import timezone


REPO_DIR = Path(__file__).resolve().parents[2]
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from splits_helper import CONTEXT_COLUMNS, generate_markdown  # noqa: E402

from .board import MARKET_PICK_OPTIONS, normalize_board_row
from .models import GameAnalysisSnapshot, GameDataRefresh, ModelAnalysisAttempt


PROVIDERS = {
    "openai": {
        "label": "OpenAI",
        "directory": "openai",
        "script": "openai-business.sh",
        "timeout_env": "OPENAI_ANALYSIS_TIMEOUT",
        "default_timeout": 900,
    },
    "gemini": {
        "label": "Gemini",
        "directory": "gemini",
        "script": "gemini3-free.sh",
        "timeout_env": "GEMINI_ANALYSIS_TIMEOUT",
        "default_timeout": 900,
    },
    "claude": {
        "label": "Claude",
        "directory": "claude",
        "script": "claude-fable.sh",
        "timeout_env": "CLAUDE_ANALYSIS_TIMEOUT",
        "default_timeout": 1800,
    },
}
PROVIDER_ORDER = tuple(PROVIDERS)
ACTIVE_STATUSES = (
    ModelAnalysisAttempt.STATUS_PENDING,
    ModelAnalysisAttempt.STATUS_RUNNING,
)
TERMINAL_STATUSES = (
    ModelAnalysisAttempt.STATUS_COMPLETE,
    ModelAnalysisAttempt.STATUS_FAILED,
    ModelAnalysisAttempt.STATUS_TIMED_OUT,
)
ANALYSIS_EXECUTION_LOCK = Lock()
ANALYSIS_LOCK_PATH = REPO_DIR / ".analysis-execution.lock"


@contextmanager
def analysis_execution_lock():
    with ANALYSIS_EXECUTION_LOCK:
        with ANALYSIS_LOCK_PATH.open("a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def env_timeout(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def json_safe(value):
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def fetch_game_context(sports_data_id):
    columns = list(CONTEXT_COLUMNS) + ["pk_id", "modified_at"]
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {', '.join(columns)} FROM sports.data WHERE id = %s",
            [sports_data_id],
        )
        row = cursor.fetchone()
    if not row:
        return None
    return dict(zip(columns, row))


def selection_text(game, market, pick):
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    matchup = f"{away} @ {home}"
    if market == "total":
        selection = pick.title()
    elif pick == "away":
        selection = away
    elif pick == "home":
        selection = home
    else:
        selection = pick.title()
    return f"{matchup} - {selection} {market.title()}"


def create_snapshot(sports_data_id, market, pick, requested_by=None):
    if market not in MARKET_PICK_OPTIONS or pick not in MARKET_PICK_OPTIONS[market]:
        raise ValueError("Invalid market or pick for analysis snapshot.")
    context = fetch_game_context(sports_data_id)
    if not context:
        raise ValueError(f"sports.data row {sports_data_id} was not found.")

    markdown = generate_markdown(context)
    normalized = normalize_board_row(context)
    pick_text = selection_text(context, market, pick)
    digest = hashlib.sha256(
        (markdown + "\n" + market + "\n" + pick).encode("utf-8")
    ).hexdigest()
    return GameAnalysisSnapshot.objects.create(
        sports_data_id=sports_data_id,
        market=market,
        pick=pick,
        selection_text=pick_text,
        context_hash=digest,
        context_markdown=markdown,
        raw_data={"database": json_safe(context), "game": json_safe(normalized)},
        requested_by=requested_by,
    )


def latest_snapshot(sports_data_id, market, pick):
    return (
        GameAnalysisSnapshot.objects.filter(
            sports_data_id=sports_data_id,
            market=market,
            pick=pick,
        )
        .order_by("-created_at")
        .first()
    )


def get_or_create_shared_snapshot(sports_data_id, market, pick, requested_by=None):
    snapshot = latest_snapshot(sports_data_id, market, pick)
    if snapshot:
        return snapshot, False
    snapshot = create_snapshot(sports_data_id, market, pick, requested_by)
    queue_all_providers(snapshot, requested_by)
    return snapshot, True


def latest_attempts(snapshot):
    attempts = {}
    for attempt in snapshot.attempts.order_by("provider", "-attempt_number"):
        attempts.setdefault(attempt.provider, attempt)
    return attempts


def create_attempt(snapshot, provider, requested_by=None):
    if provider not in PROVIDERS:
        raise ValueError("Unknown analysis provider.")
    with transaction.atomic():
        locked_snapshot = GameAnalysisSnapshot.objects.select_for_update().get(pk=snapshot.pk)
        active = (
            locked_snapshot.attempts.filter(provider=provider, status__in=ACTIVE_STATUSES)
            .order_by("-attempt_number")
            .first()
        )
        if active:
            return active, False
        latest = (
            locked_snapshot.attempts.filter(provider=provider)
            .order_by("-attempt_number")
            .first()
        )
        attempt = ModelAnalysisAttempt.objects.create(
            snapshot=locked_snapshot,
            provider=provider,
            attempt_number=(latest.attempt_number + 1) if latest else 1,
            requested_by=requested_by,
        )
    return attempt, True


def queue_all_providers(snapshot, requested_by=None):
    attempt_ids = []
    for provider in PROVIDER_ORDER:
        attempt, created = create_attempt(snapshot, provider, requested_by)
        if created:
            attempt_ids.append(attempt.pk)
    if attempt_ids:
        launch_attempts(attempt_ids)
    return attempt_ids


def queue_provider(snapshot, provider, requested_by=None):
    attempt, created = create_attempt(snapshot, provider, requested_by)
    if created:
        launch_attempts([attempt.pk])
    return attempt, created


def launch_attempts(attempt_ids):
    Thread(target=run_attempts, args=(tuple(attempt_ids),), daemon=True).start()


def score_from_text(content):
    match = re.search(r"(\d+(?:\.\d+)?)\s*/\s*10", content or "")
    if match:
        return float(match.group(1))
    if "MAD_GOOD_BET" in (content or ""):
        return 8.0
    if "VERY_BAD_BET" in (content or ""):
        return 2.0
    return 5.0 if content else None


def log_tail(log_file, limit=5000):
    log_file.seek(0)
    content = log_file.read()
    return content[-limit:].strip()


def run_attempts(attempt_ids):
    close_old_connections()
    try:
        for attempt_id in attempt_ids:
            run_attempt(attempt_id)
    finally:
        close_old_connections()


def run_attempt(attempt_id):
    attempt = ModelAnalysisAttempt.objects.select_related("snapshot").get(pk=attempt_id)
    provider = PROVIDERS[attempt.provider]
    now = timezone.now()
    ModelAnalysisAttempt.objects.filter(pk=attempt.pk).update(
        status=ModelAnalysisAttempt.STATUS_RUNNING,
        started_at=now,
        completed_at=None,
        error_message="",
    )

    context_name = f"analysis_snapshot_{attempt.snapshot_id}.md"
    context_path = REPO_DIR / "todays_splits" / context_name
    provider_dir = REPO_DIR / provider["directory"]
    approval_path = provider_dir / "approval.md"
    timeout = env_timeout(provider["timeout_env"], provider["default_timeout"])
    env = os.environ.copy()
    env["SKIP_SLACK"] = "1"
    env["PYTHON_BIN"] = sys.executable

    try:
        with analysis_execution_lock():
            context_path.parent.mkdir(parents=True, exist_ok=True)
            context_path.write_text(attempt.snapshot.context_markdown, encoding="utf-8")
            for output_path in (approval_path, REPO_DIR / "approval.md"):
                try:
                    output_path.unlink()
                except FileNotFoundError:
                    pass

            command = [
                "bash",
                provider["script"],
                attempt.snapshot.selection_text,
                str(attempt.pk),
                "",
                context_name,
            ]
            with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as log_file:
                try:
                    result = subprocess.run(
                        command,
                        cwd=provider_dir,
                        env=env,
                        stdout=log_file,
                        stderr=subprocess.STDOUT,
                        timeout=timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    ModelAnalysisAttempt.objects.filter(pk=attempt.pk).update(
                        status=ModelAnalysisAttempt.STATUS_TIMED_OUT,
                        error_message=f"{provider['label']} timed out after {timeout} seconds.",
                        completed_at=timezone.now(),
                    )
                    return
                output_tail = log_tail(log_file)

            content = ""
            if approval_path.is_file():
                content = approval_path.read_text(encoding="utf-8", errors="replace").strip()
            if result.returncode != 0 or not content:
                error = output_tail or f"{provider['label']} exited with code {result.returncode}."
                ModelAnalysisAttempt.objects.filter(pk=attempt.pk).update(
                    status=ModelAnalysisAttempt.STATUS_FAILED,
                    error_message=error,
                    completed_at=timezone.now(),
                )
                return

            ModelAnalysisAttempt.objects.filter(pk=attempt.pk).update(
                status=ModelAnalysisAttempt.STATUS_COMPLETE,
                score=score_from_text(content),
                analysis_text=content,
                error_message="",
                completed_at=timezone.now(),
            )
    except Exception as exc:
        ModelAnalysisAttempt.objects.filter(pk=attempt.pk).update(
            status=ModelAnalysisAttempt.STATUS_FAILED,
            error_message=f"{type(exc).__name__}: {exc}",
            completed_at=timezone.now(),
        )
    finally:
        try:
            context_path.unlink()
        except FileNotFoundError:
            pass


def recover_stale_attempts(snapshot):
    now = timezone.now()
    for attempt in snapshot.attempts.filter(status__in=ACTIVE_STATUSES):
        if attempt.status == ModelAnalysisAttempt.STATUS_RUNNING and attempt.started_at:
            timeout = env_timeout(
                PROVIDERS[attempt.provider]["timeout_env"],
                PROVIDERS[attempt.provider]["default_timeout"],
            )
            if attempt.started_at < now - timedelta(seconds=timeout + 180):
                attempt.status = ModelAnalysisAttempt.STATUS_TIMED_OUT
                attempt.error_message = "Worker stopped responding before recording completion."
                attempt.completed_at = now
                attempt.save(update_fields=["status", "error_message", "completed_at"])
        elif attempt.created_at < now - timedelta(hours=4):
            attempt.status = ModelAnalysisAttempt.STATUS_FAILED
            attempt.error_message = "Queued worker was interrupted before it started."
            attempt.completed_at = now
            attempt.save(update_fields=["status", "error_message", "completed_at"])


def attempt_payload(attempt):
    if not attempt:
        return {
            "status": "not_run",
            "status_label": "Not run",
            "score": None,
            "analysis_text": "",
            "error_message": "",
            "attempt_number": 0,
            "completed_at": None,
        }
    return {
        "id": attempt.pk,
        "status": attempt.status,
        "status_label": attempt.get_status_display(),
        "score": attempt.score,
        "analysis_text": attempt.analysis_text,
        "error_message": attempt.error_message,
        "attempt_number": attempt.attempt_number,
        "completed_at": attempt.completed_at.isoformat() if attempt.completed_at else None,
    }


def provider_payloads(snapshot):
    recover_stale_attempts(snapshot)
    attempts = latest_attempts(snapshot)
    return {
        provider: {
            "provider": provider,
            "label": config["label"],
            **attempt_payload(attempts.get(provider)),
        }
        for provider, config in PROVIDERS.items()
    }


def average_latest_score(snapshot):
    payloads = provider_payloads(snapshot).values()
    scores = [item["score"] for item in payloads if item["status"] == "complete" and item["score"] is not None]
    return round(sum(scores) / len(scores), 1) if scores else None


def latest_refresh(snapshot):
    return (
        GameDataRefresh.objects.filter(
            sports_data_id=snapshot.sports_data_id,
            market=snapshot.market,
            pick=snapshot.pick,
        )
        .order_by("-created_at")
        .first()
    )


def refresh_payload(refresh):
    if not refresh:
        return None
    return {
        "id": refresh.pk,
        "status": refresh.status,
        "status_label": refresh.get_status_display(),
        "error_message": refresh.error_message,
        "result_snapshot_id": str(refresh.result_snapshot_id) if refresh.result_snapshot_id else None,
        "completed_at": refresh.completed_at.isoformat() if refresh.completed_at else None,
    }


def queue_data_refresh(snapshot, requested_by=None):
    active = (
        GameDataRefresh.objects.filter(
            sports_data_id=snapshot.sports_data_id,
            market=snapshot.market,
            pick=snapshot.pick,
            status__in=(GameDataRefresh.STATUS_PENDING, GameDataRefresh.STATUS_RUNNING),
        )
        .order_by("-created_at")
        .first()
    )
    if active:
        return active, False
    refresh = GameDataRefresh.objects.create(
        sports_data_id=snapshot.sports_data_id,
        market=snapshot.market,
        pick=snapshot.pick,
        requested_by=requested_by,
    )
    Thread(target=run_data_refresh, args=(refresh.pk,), daemon=True).start()
    return refresh, True


def run_command(command, timeout, env):
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as log_file:
        try:
            result = subprocess.run(
                command,
                cwd=REPO_DIR,
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return 124, f"Timed out after {timeout} seconds: {' '.join(command)}"
        return result.returncode, log_tail(log_file)


def run_data_refresh(refresh_id):
    close_old_connections()
    refresh = GameDataRefresh.objects.get(pk=refresh_id)
    GameDataRefresh.objects.filter(pk=refresh.pk).update(
        status=GameDataRefresh.STATUS_RUNNING,
        started_at=timezone.now(),
        error_message="",
    )
    errors = []
    try:
        context = fetch_game_context(refresh.sports_data_id)
        if not context:
            raise ValueError("sports.data row no longer exists.")
        sport = (context.get("sport") or "")[:3].upper()
        env = os.environ.copy()
        env["PATH"] = f"{Path(sys.executable).parent}:{env.get('PATH', '')}"
        major_sports = {"MLB", "NBA", "NFL", "NHL", "CFB", "CBB", "WNB"}
        monitor_command = (
            ["bash", "run_all_monitors.sh"]
            if sport in major_sports
            else [sys.executable, "monitor_dk_other.py", "print"]
        )
        code, output = run_command(monitor_command, 1200, env)
        if code != 0:
            errors.append(output or f"Market monitor exited with code {code}.")

        if context.get("pk_id"):
            code, output = run_command(
                [
                    sys.executable,
                    "pikkit_refresh_event.py",
                    "--sports-data-id",
                    str(refresh.sports_data_id),
                ],
                120,
                env,
            )
            if code != 0:
                errors.append(output or f"Pikkit refresh exited with code {code}.")

        snapshot = create_snapshot(
            refresh.sports_data_id,
            refresh.market,
            refresh.pick,
            refresh.requested_by,
        )
        status = GameDataRefresh.STATUS_FAILED if errors else GameDataRefresh.STATUS_COMPLETE
        GameDataRefresh.objects.filter(pk=refresh.pk).update(
            status=status,
            error_message="\n\n".join(errors)[-8000:],
            result_snapshot_id=snapshot.pk,
            completed_at=timezone.now(),
        )
    except Exception as exc:
        GameDataRefresh.objects.filter(pk=refresh.pk).update(
            status=GameDataRefresh.STATUS_FAILED,
            error_message=f"{type(exc).__name__}: {exc}",
            completed_at=timezone.now(),
        )
    finally:
        close_old_connections()
