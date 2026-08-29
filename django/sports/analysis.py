import hashlib
import math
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
        "label": "Claude Opus 4.6",
        "directory": "claude",
        "script": "claude-agy.sh",
        "timeout_env": "CLAUDE_ANALYSIS_TIMEOUT",
        "default_timeout": 1800,
    },
    "grok": {
        "label": "Grok 4.6",
        "directory": "grok",
        "script": "grok-4.5.sh",
        "timeout_env": "GROK_ANALYSIS_TIMEOUT",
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
        total_line = game.get("close_total_pk") or game.get("line_total_dk") or game.get("close_t") or game.get("total")
        line_str = ""
        if total_line not in (None, ""):
            try:
                line_str = f" {float(total_line):g}"
            except (ValueError, TypeError):
                line_str = f" {total_line}"
        selection = f"{pick.title()}{line_str}"
        return f"{matchup} - {selection} Total"
    elif market == "spread":
        raw_spread = game.get("close_spread_pk") or game.get("line_spread_dk") or game.get("close")
        line_str = ""
        if raw_spread not in (None, ""):
            try:
                fval = float(raw_spread)
                team_sp = fval if pick == "home" else -fval
                line_str = f" ({team_sp:+g})" if team_sp != 0 else " (PK)"
            except (ValueError, TypeError):
                line_str = f" ({raw_spread})"
        team_name = home if pick == "home" else away
        return f"{matchup} - {team_name}{line_str} Spread"
    elif market == "moneyline":
        raw_ml = game.get("close_ml_pk") or game.get("line_moneyline_dk") or game.get("close_ml")
        line_str = ""
        if raw_ml not in (None, ""):
            try:
                fval = float(raw_ml)
                team_ml = fval if pick == "home" else -fval
                line_str = f" ({int(round(team_ml)):+d})"
            except (ValueError, TypeError):
                line_str = f" ({raw_ml})"
        team_name = home if pick == "home" else away
        return f"{matchup} - {team_name}{line_str} Moneyline"
    elif market in ("team_total", "tt"):
        pick_str = str(pick).lower()
        is_home = "home" in pick_str if ("home" in pick_str or "away" in pick_str) else (pick_str == "home")
        team_name = home if is_home else away
        direction = "Over" if "over" in pick_str else ("Under" if "under" in pick_str else pick.title())

        total_line = game.get("close_total_pk") or game.get("line_total_dk") or game.get("close_t") or game.get("total")
        spread_line = game.get("close_spread_pk") or game.get("line_spread_dk") or game.get("close")

        tot_num = None
        if total_line not in (None, ""):
            try:
                tot_num = float(total_line)
            except (ValueError, TypeError):
                pass
        spd_num = 0.0
        if spread_line not in (None, ""):
            try:
                spd_num = float(spread_line)
            except (ValueError, TypeError):
                pass

        line_str = ""
        if tot_num is not None and tot_num > 0:
            implied_home_tt = (tot_num - spd_num) / 2.0
            implied_away_tt = (tot_num + spd_num) / 2.0
            target_tt = implied_home_tt if is_home else implied_away_tt
            rounded_tt = math.floor(target_tt * 2.0 + 0.5) / 2.0
            if rounded_tt > 0:
                line_str = f" {rounded_tt:g}"

        return f"{matchup} - {team_name} {direction}{line_str} Team Total"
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


PROVIDER_LOCKS = {provider: Lock() for provider in PROVIDERS}
ACTIVE_PROCESSES = {}
ACTIVE_PROCESSES_LOCK = Lock()


def kill_process(proc):
    if not proc or proc.poll() is not None:
        return
    try:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except Exception:
            proc.kill()
            proc.wait(timeout=1)
    except Exception:
        pass


def launch_attempts(attempt_ids):
    for attempt_id in attempt_ids:
        Thread(target=run_single_attempt_thread, args=(attempt_id,), daemon=True).start()


def run_single_attempt_thread(attempt_id):
    close_old_connections()
    try:
        run_attempt(attempt_id)
    finally:
        close_old_connections()


def score_from_text(content):
    if not content:
        return None
    # 1. Match explicit "Confidence: X/10" or "X/10"
    match = re.search(r"(?:confidence|rating|score)?\s*:?\s*(\d+(?:\.\d+)?)\s*/\s*10", content, re.IGNORECASE)
    if match:
        try:
            val = float(match.group(1))
            if 0.0 <= val <= 10.0:
                return round(val, 1)
        except ValueError:
            pass

    # 2. Match "Prediction: stance"
    pred_match = re.search(r"Prediction:\s*(strong_agree|lean_agree|neutral|lean_disagree|strong_disagree)", content, re.IGNORECASE)
    if pred_match:
        p = pred_match.group(1).lower()
        mapping = {
            "strong_agree": 8.5,
            "lean_agree": 6.5,
            "neutral": 5.0,
            "lean_disagree": 3.5,
            "strong_disagree": 1.5,
        }
        if p in mapping:
            return mapping[p]

    # 3. Match keywords
    if "MAD_GOOD_BET" in content:
        return 8.0
    if "VERY_BAD_BET" in content:
        return 2.0

    return 5.0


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

    context_name = f"analysis_snapshot_{attempt.snapshot_id}_{attempt.pk}.md"
    context_path = REPO_DIR / "todays_splits" / context_name
    provider_dir = REPO_DIR / provider["directory"]
    approval_path = provider_dir / "approval.md"
    timeout = env_timeout(provider["timeout_env"], provider["default_timeout"])
    env = os.environ.copy()
    env["SKIP_SLACK"] = "1"
    env["PYTHON_BIN"] = sys.executable

    provider_lock = PROVIDER_LOCKS.get(attempt.provider, Lock())

    try:
        with provider_lock:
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
                    proc = subprocess.Popen(
                        command,
                        cwd=provider_dir,
                        env=env,
                        stdout=log_file,
                        stderr=subprocess.STDOUT,
                    )
                    with ACTIVE_PROCESSES_LOCK:
                        ACTIVE_PROCESSES[attempt.pk] = proc
                    try:
                        proc.communicate(timeout=timeout)
                    finally:
                        with ACTIVE_PROCESSES_LOCK:
                            ACTIVE_PROCESSES.pop(attempt.pk, None)
                except subprocess.TimeoutExpired:
                    with ACTIVE_PROCESSES_LOCK:
                        proc = ACTIVE_PROCESSES.pop(attempt.pk, None)
                    kill_process(proc)
                    ModelAnalysisAttempt.objects.filter(pk=attempt.pk).update(
                        status=ModelAnalysisAttempt.STATUS_TIMED_OUT,
                        error_message=f"{provider['label']} timed out after {timeout} seconds.",
                        completed_at=timezone.now(),
                    )
                    return
                output_tail = log_tail(log_file)

            # Check if attempt was canceled by user while running
            current_status = ModelAnalysisAttempt.objects.filter(pk=attempt.pk).values_list("status", flat=True).first()
            if current_status not in ACTIVE_STATUSES:
                return

            content = ""
            if approval_path.is_file():
                content = approval_path.read_text(encoding="utf-8", errors="replace").strip()
            if proc.returncode != 0 or not content:
                error = output_tail or f"{provider['label']} exited with code {proc.returncode}."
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
            
            # Check if all attempts for this snapshot are now finished
            active_left = ModelAnalysisAttempt.objects.filter(
                snapshot_id=attempt.snapshot_id,
                status__in=ACTIVE_STATUSES
            ).exists()
            if not active_left:
                try:
                    generate_and_save_ai_summary(attempt.snapshot)
                except Exception as sum_exc:
                    print(f"[analysis] Warning: Auto AI summary generation failed: {sum_exc}", file=sys.stderr)

    except Exception as exc:
        current_status = ModelAnalysisAttempt.objects.filter(pk=attempt.pk).values_list("status", flat=True).first()
        if current_status in ACTIVE_STATUSES:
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


def generate_and_save_ai_summary(snapshot):
    """
    Synthesizes completed model attempts for a GameAnalysisSnapshot using gemini_summary
    and saves the resulting bullet points to snapshot.ai_summary, temp.picks.ai_summary,
    and sports.predictions.ai_summary.
    """
    try:
        from gemini.gemini_summary import summarize_analyses
    except ImportError:
        sys.path.insert(0, str(REPO_DIR / "gemini"))
        from gemini_summary import summarize_analyses

    attempts = snapshot.attempts.filter(
        status=ModelAnalysisAttempt.STATUS_COMPLETE
    ).order_by("created_at")

    model_data_list = []
    for att in attempts:
        if att.analysis_text:
            model_data_list.append({
                "provider": PROVIDERS.get(att.provider, {}).get("label", att.provider),
                "score": att.score,
                "text": att.analysis_text,
            })

    if not model_data_list:
        return ""

    avg_score = average_latest_score(snapshot)
    summary = summarize_analyses(snapshot.selection_text, model_data_list, average_score=avg_score)
    if summary:
        GameAnalysisSnapshot.objects.filter(pk=snapshot.pk).update(ai_summary=summary)
        snapshot.ai_summary = summary

        try:
            with transaction.atomic():
                with connection.cursor() as cur:
                    cur.execute(
                        "UPDATE temp.picks SET ai_summary = %s WHERE sports_data_id = %s;",
                        (summary, snapshot.sports_data_id),
                    )
                    cur.execute(
                        "UPDATE sports.predictions SET ai_summary = %s WHERE game_id = %s;",
                        (summary, snapshot.sports_data_id),
                    )
        except Exception:
            pass

    return summary


def cancel_snapshot_analysis(snapshot):
    canceled_count = 0
    active_attempts = list(
        ModelAnalysisAttempt.objects.filter(
            snapshot=snapshot,
            status__in=ACTIVE_STATUSES,
        )
    )
    for attempt in active_attempts:
        with ACTIVE_PROCESSES_LOCK:
            proc = ACTIVE_PROCESSES.pop(attempt.pk, None)
        if proc:
            kill_process(proc)

        ModelAnalysisAttempt.objects.filter(pk=attempt.pk).update(
            status=ModelAnalysisAttempt.STATUS_FAILED,
            error_message="Canceled by user.",
            completed_at=timezone.now(),
        )
        canceled_count += 1

    active_refreshes = list(
        GameDataRefresh.objects.filter(
            sports_data_id=snapshot.sports_data_id,
            market=snapshot.market,
            pick=snapshot.pick,
            status__in=(GameDataRefresh.STATUS_PENDING, GameDataRefresh.STATUS_RUNNING),
        )
    )
    for refresh in active_refreshes:
        GameDataRefresh.objects.filter(pk=refresh.pk).update(
            status=GameDataRefresh.STATUS_FAILED,
            error_message="Canceled by user.",
            completed_at=timezone.now(),
        )

    return canceled_count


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


def build_analysis_queue_model_correlation():
    """
    Computes win correlation and record breakdown by AI model and score tier
    for all finalized GameAnalysisSnapshots.
    """
    import math
    from collections import defaultdict

    snap_qs = GameAnalysisSnapshot.objects.all().values('id', 'sports_data_id', 'market', 'pick')
    snap_map = {s['id']: s for s in snap_qs}
    game_ids = list({s['sports_data_id'] for s in snap_map.values()})

    if not game_ids:
        return {'model_rows': [], 'total_graded': 0}

    games = {}
    try:
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute('''
                    SELECT id, is_final, cover, cover_ml, cover_t, sport, away_team, home_team
                    FROM sports.data
                    WHERE id = ANY(%s) AND is_final = true;
                ''', [game_ids])
                games = {r[0]: {'is_final': r[1], 'cover': r[2], 'cover_ml': r[3], 'cover_t': r[4], 'sport': r[5], 'away': r[6], 'home': r[7]} for r in cur.fetchall()}
    except Exception:
        games = {}

    snapshot_results = {}
    for s_id, s in snap_map.items():
        g = games.get(s['sports_data_id'])
        if not g or not g['is_final']:
            continue
        mkey = (s['market'] or '').lower()
        pick = (s['pick'] or '').lower()

        outcome = None
        if mkey == 'spread':
            cov = g['cover']
            if cov == 1.0: outcome = 'win' if pick == 'home' else 'loss'
            elif cov == 0.0: outcome = 'win' if pick == 'away' else 'loss'
            elif cov == 0.5: outcome = 'push'
        elif mkey == 'moneyline':
            cov = g['cover_ml']
            if cov == 1.0: outcome = 'win' if pick == 'home' else 'loss'
            elif cov == 0.0: outcome = 'win' if pick == 'away' else 'loss'
            elif cov == 0.5: outcome = 'push'
        elif mkey == 'total':
            cov = g['cover_t']
            if cov == 1.0: outcome = 'win' if pick == 'over' else 'loss'
            elif cov == 0.0: outcome = 'win' if pick == 'under' else 'loss'
            elif cov == 0.5: outcome = 'push'

        if outcome and outcome != 'push':
            snapshot_results[s_id] = {
                'outcome': outcome,
                'is_win': 1 if outcome == 'win' else 0,
            }

    provider_labels = {
        'openai': 'OpenAI',
        'gemini': 'Gemini',
        'gpt_oss': 'GPT-OSS 120B',
        'claude': 'Claude Opus 4.6',
        'grok': 'Grok',
        'kimi': 'Kimi',
        'avg': 'Consensus (Avg)',
    }

    models_data = {}
    for prov in provider_labels:
        models_data[prov] = {
            'provider': prov,
            'label': provider_labels[prov],
            'scores': [],
            'wins': 0,
            'losses': 0,
            'tiers': {
                'high': {'label': '≥ 8.0', 'wins': 0, 'losses': 0, 'total': 0, 'pct': 0.0},
                'med_high': {'label': '7.0 - 7.9', 'wins': 0, 'losses': 0, 'total': 0, 'pct': 0.0},
                'med': {'label': '6.0 - 6.9', 'wins': 0, 'losses': 0, 'total': 0, 'pct': 0.0},
                'low': {'label': '< 6.0', 'wins': 0, 'losses': 0, 'total': 0, 'pct': 0.0},
            },
            'fade_le4': {'wins': 0, 'losses': 0, 'total': 0, 'pct': 0.0, 'record': '0W - 0L'},
            'fade_le5': {'wins': 0, 'losses': 0, 'total': 0, 'pct': 0.0, 'record': '0W - 0L'},
            'fade_le6': {'wins': 0, 'losses': 0, 'total': 0, 'pct': 0.0, 'record': '0W - 0L'},
        }

    attempts = (
        ModelAnalysisAttempt.objects.filter(snapshot_id__in=list(snapshot_results.keys()), status='complete', score__isnull=False)
        .values('snapshot_id', 'provider', 'score')
    )

    attempts_by_snapshot = defaultdict(list)
    for att in attempts:
        attempts_by_snapshot[att['snapshot_id']].append(att)

    for s_id, s_info in snapshot_results.items():
        att_list = attempts_by_snapshot.get(s_id, [])
        scores_list = []
        is_win = s_info['is_win']

        for att in att_list:
            sc = att['score']
            if sc is None:
                continue
            if sc > 10.0:
                sc = sc / 10.0 if sc <= 100.0 else 10.0
            prov = att['provider']
            if prov in models_data:
                models_data[prov]['scores'].append((sc, is_win))
                if is_win == 1:
                    models_data[prov]['wins'] += 1
                else:
                    models_data[prov]['losses'] += 1

                tier_k = 'high' if sc >= 8.0 else ('med_high' if sc >= 7.0 else ('med' if sc >= 6.0 else 'low'))
                t = models_data[prov]['tiers'][tier_k]
                t['total'] += 1
                if is_win == 1:
                    t['wins'] += 1
                else:
                    t['losses'] += 1

                # Fade score <= 4.0
                if sc <= 4.0:
                    models_data[prov]['fade_le4']['total'] += 1
                    if is_win == 0:
                        models_data[prov]['fade_le4']['wins'] += 1
                    else:
                        models_data[prov]['fade_le4']['losses'] += 1

                # Fade score <= 5.0
                if sc <= 5.0:
                    models_data[prov]['fade_le5']['total'] += 1
                    if is_win == 0:
                        models_data[prov]['fade_le5']['wins'] += 1
                    else:
                        models_data[prov]['fade_le5']['losses'] += 1

                # Fade score <= 6.0
                if sc <= 6.0:
                    models_data[prov]['fade_le6']['total'] += 1
                    if is_win == 0:
                        models_data[prov]['fade_le6']['wins'] += 1
                    else:
                        models_data[prov]['fade_le6']['losses'] += 1

            scores_list.append(sc)

        if scores_list:
            avg_sc = sum(scores_list) / len(scores_list)
            models_data['avg']['scores'].append((avg_sc, is_win))
            if is_win == 1:
                models_data['avg']['wins'] += 1
            else:
                models_data['avg']['losses'] += 1
            tier_k = 'high' if avg_sc >= 8.0 else ('med_high' if avg_sc >= 7.0 else ('med' if avg_sc >= 6.0 else 'low'))
            t = models_data['avg']['tiers'][tier_k]
            t['total'] += 1
            if is_win == 1:
                t['wins'] += 1
            else:
                t['losses'] += 1

            if avg_sc <= 4.0:
                models_data['avg']['fade_le4']['total'] += 1
                if is_win == 0:
                    models_data['avg']['fade_le4']['wins'] += 1
                else:
                    models_data['avg']['fade_le4']['losses'] += 1

            if avg_sc <= 5.0:
                models_data['avg']['fade_le5']['total'] += 1
                if is_win == 0:
                    models_data['avg']['fade_le5']['wins'] += 1
                else:
                    models_data['avg']['fade_le5']['losses'] += 1

            if avg_sc <= 6.0:
                models_data['avg']['fade_le6']['total'] += 1
                if is_win == 0:
                    models_data['avg']['fade_le6']['wins'] += 1
                else:
                    models_data['avg']['fade_le6']['losses'] += 1

    def calc_corr(pairs):
        if len(pairs) < 3:
            return None
        n = len(pairs)
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        mean_x = sum(xs) / n
        mean_y = sum(ys) / n
        var_x = sum((x - mean_x)**2 for x in xs)
        var_y = sum((y - mean_y)**2 for y in ys)
        if var_x == 0 or var_y == 0:
            return 0.0
        cov = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
        return cov / math.sqrt(var_x * var_y)

    model_rows = []
    for prov, d in models_data.items():
        tot = d['wins'] + d['losses']
        if tot == 0:
            continue
        pct = round(d['wins'] / tot * 100.0, 1)
        r = calc_corr(d['scores'])
        r_fmt = f'{r:+.3f}' if r is not None else '-'

        for tk, t in d['tiers'].items():
            t['pct'] = round(t['wins'] / t['total'] * 100.0, 1) if t['total'] > 0 else 0.0
            t['record'] = f"{t['wins']}W - {t['losses']}L"

        for fk in ('fade_le4', 'fade_le5', 'fade_le6'):
            f = d[fk]
            f['pct'] = round(f['wins'] / f['total'] * 100.0, 1) if f['total'] > 0 else 0.0
            f['record'] = f"{f['wins']}W - {f['losses']}L"

        model_rows.append({
            'provider': prov,
            'label': d['label'],
            'total': tot,
            'record': f"{d['wins']}W - {d['losses']}L",
            'win_pct': pct,
            'correlation': r,
            'correlation_str': r_fmt,
            'tiers': d['tiers'],
            'fade_le4': d['fade_le4'],
            'fade_le5': d['fade_le5'],
            'fade_le6': d['fade_le6'],
        })

    model_rows.sort(key=lambda x: (x['provider'] == 'avg', x['total']), reverse=True)
    return {
        'model_rows': model_rows,
        'total_graded': len(snapshot_results),
    }
