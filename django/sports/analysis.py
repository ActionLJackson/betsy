import hashlib
import math
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Lock, Thread

import fcntl
import logging

logger = logging.getLogger(__name__)

from django.db import close_old_connections, connection, transaction
from django.utils import timezone


REPO_DIR = Path(__file__).resolve().parents[2]
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from splits_helper import CONTEXT_COLUMNS, generate_markdown  # noqa: E402
from fundamental_knn_helper import (  # noqa: E402
    generate_fundamental_markdown_from_context,
    sanitize_context_text_for_v2,
)
from venv_python import ensure_venv_env, resolve_venv_python  # noqa: E402

from .board import MARKET_PICK_OPTIONS, normalize_board_row, impute_three_way_soccer_moneyline
from .models import GameAnalysisSnapshot, GameDataRefresh, ModelAnalysisAttempt


MAIN_PROVIDERS = ("openai", "gemini", "gpt_oss")
SECONDARY_PROVIDERS = ("claude", "grok")

PROVIDERS = {
    "openai": {
        "label": "OpenAI",
        "directory": "openai",
        "script": "openai-business-v2.sh",
        "timeout_env": "OPENAI_ANALYSIS_TIMEOUT",
        "default_timeout": 900,
    },
    "gemini": {
        "label": "Gemini",
        "directory": "gemini",
        "script": "gemini3-free-v2.sh",
        "timeout_env": "GEMINI_ANALYSIS_TIMEOUT",
        "default_timeout": 1800,
    },
    "gpt_oss": {
        "label": "GPT-OSS 120B",
        "directory": "gpt-oss",
        "script": "gpt-oss-120b-v2.sh",
        "timeout_env": "GPT_OSS_ANALYSIS_TIMEOUT",
        "default_timeout": 1800,
    },
    "claude": {
        "label": "Claude Opus 5.5",
        "directory": "claude",
        "script": "claude-agy-v2.sh",
        "timeout_env": "CLAUDE_ANALYSIS_TIMEOUT",
        "default_timeout": 1800,
    },
    "grok": {
        "label": "Grok 4.7",
        "directory": "grok",
        "script": "grok-4.5.sh",
        "timeout_env": "GROK_ANALYSIS_TIMEOUT",
        "default_timeout": 1800,
    },
}
PROVIDER_ORDER = tuple(PROVIDERS)
DEFAULT_ACTIVE_PROVIDERS = MAIN_PROVIDERS  # ("openai", "gemini", "gpt_oss") — Codex, agy Gemini, agy GPT-OSS 120B (splits-free v2)

# Mapping of model providers to their underlying CLI runners
PROVIDER_CLI_MAP = {
    "openai": "codex",
    "claude": "agy",
    "grok": "grok",
    "gemini": "agy",
    "gpt_oss": "agy",
}

# Cross-process and cross-thread lock for agy CLI queries. Ensures agy queries wait for
# completion of the query ahead of them, while different CLIs (codex, claude, grok) run concurrently in parallel.
AGY_THREAD_LOCK = Lock()
AGY_LOCK_PATH = REPO_DIR / ".agy_cli.lock"


@contextmanager
def agy_execution_lock():
    with AGY_THREAD_LOCK:
        AGY_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        with AGY_LOCK_PATH.open("a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass


def is_grok_disabled():
    if (REPO_DIR / ".grok_disabled").is_file():
        return True
    if os.environ.get("DISABLE_GROK", "").strip().lower() in ("1", "true", "yes"):
        return True
    # Paused by default; require explicit ENABLE_GROK=1 to re-enable.
    return os.environ.get("ENABLE_GROK", "").strip().lower() not in ("1", "true", "yes")


def active_game_providers():
    """
    Returns the active AI providers for full-game prompts (splits-free v2).
    Defaults strictly to MAIN_PROVIDERS: ('openai', 'gemini', 'gpt_oss')
    i.e. Codex, agy Gemini, and agy GPT-OSS 120B.
    Set ENABLE_SECONDARY_PROVIDERS=1 to opt back into secondary providers.
    """
    providers = list(DEFAULT_ACTIVE_PROVIDERS)
    if os.environ.get("ENABLE_SECONDARY_PROVIDERS", "").strip().lower() in ("1", "true", "yes"):
        for sec in SECONDARY_PROVIDERS:
            if sec == "grok" and is_grok_disabled():
                continue
            if sec not in providers:
                providers.append(sec)
    return tuple(providers)


def set_grok_disabled(reason="429 / resources exhausted"):
    marker = REPO_DIR / ".grok_disabled"
    try:
        marker.write_text(
            f"Grok disabled due to {reason} at {timezone.now().isoformat()}.\n"
            f"To re-enable Grok once credits are added, delete this file: rm .grok_disabled\n",
            encoding="utf-8",
        )
        print(f"[grok] Created .grok_disabled marker ({reason}).", file=sys.stderr)
    except Exception as exc:
        print(f"[grok] Warning: Failed writing .grok_disabled: {exc}", file=sys.stderr)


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
    extra_cols = ["pk_id", "modified_at", "home_reg_score", "away_reg_score", "close", "close_t", "close_ml", "total"]
    columns = list(CONTEXT_COLUMNS) + [c for c in extra_cols if c not in CONTEXT_COLUMNS]
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {', '.join(columns)} FROM sports.data WHERE id = %s",
            [sports_data_id],
        )
        row = cursor.fetchone()
    if not row:
        return None
    return dict(zip(columns, row))


def resolve_spread_line(game):
    if not game or not isinstance(game, dict):
        return None
    pk_sp = game.get("close_spread_pk")
    dk_sp = game.get("line_spread_dk")
    cl_sp = game.get("close")
    
    if pk_sp not in (None, ""):
        try:
            val_f = float(pk_sp)
            if dk_sp not in (None, "") and abs(val_f - float(dk_sp)) >= 6.0:
                return dk_sp
            if cl_sp not in (None, "") and abs(val_f - float(cl_sp)) >= 6.0:
                return cl_sp
            return pk_sp
        except (ValueError, TypeError):
            pass
    return dk_sp or cl_sp


def resolve_total_line(game):
    if not game or not isinstance(game, dict):
        return None
    pk_tot = game.get("close_total_pk")
    dk_tot = game.get("line_total_dk")
    cl_tot = game.get("close_t") or game.get("total")
    
    if pk_tot not in (None, ""):
        try:
            val_f = float(pk_tot)
            if dk_tot not in (None, "") and abs(val_f - float(dk_tot)) >= 8.0:
                return dk_tot
            if cl_tot not in (None, "") and abs(val_f - float(cl_tot)) >= 8.0:
                return cl_tot
            return pk_tot
        except (ValueError, TypeError):
            pass
    return dk_tot or cl_tot


def selection_text(game, market, pick):
    away = game.get("away_team") or "Away"
    home = game.get("home_team") or "Home"
    matchup = f"{away} @ {home}"
    if market == "total":
        total_line = resolve_total_line(game)
        line_str = ""
        if total_line not in (None, ""):
            try:
                line_str = f" {float(total_line):g}"
            except (ValueError, TypeError):
                line_str = f" {total_line}"
        selection = f"{pick.title()}{line_str}"
        return f"{matchup} - {selection} Total"
    elif market == "spread":
        raw_spread = resolve_spread_line(game)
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
                if pick == "home":
                    team_ml = fval
                else:
                    sport_upper = (game.get("sport") or game.get("sport_prefix") or "").upper().strip()
                    is_soccer = sport_upper in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport_upper.startswith("SOC")
                    if is_soccer:
                        team_ml = impute_three_way_soccer_moneyline(fval)
                    else:
                        # Away moneyline: add 10% vig
                        if fval < 0:
                            # Home is favorite (-X) -> Away is dog (+), payout reduced by 10% vig (e.g. -195 -> +175)
                            team_ml = abs(fval) * 0.90
                            if abs(fval * 0.90 - int(fval * 0.90)) == 0.5:
                                team_ml = int(abs(fval) * 0.90)
                        elif fval > 0:
                            # Home is dog (+X) -> Away is favorite (-), risk increased by 10% vig (e.g. +150 -> -165)
                            team_ml = - (fval * 1.10)
                        else:
                            team_ml = 0.0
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

        total_line = resolve_total_line(game)
        spread_line = resolve_spread_line(game)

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


def is_game_in_progress(game):
    """
    Returns True if the given game dictionary/row is currently in-progress (live).
    Returns False for pre-game scheduled matchups or completed/final games.
    """
    if not game:
        return False

    if hasattr(game, "is_final"):
        is_final = getattr(game, "is_final", False)
        raw_status = str(getattr(game, "status", "") or "").strip().lower()
        away_score = getattr(game, "away_score", None)
        home_score = getattr(game, "home_score", None)
    elif isinstance(game, dict):
        is_final = game.get("is_final")
        raw_status = str(game.get("status") or "").strip().lower()
        away_score = game.get("away_score")
        home_score = game.get("home_score")
    else:
        return False

    # 1. Final or completed check
    if is_final is True or str(is_final).lower() in ("true", "1"):
        return False

    if raw_status in (
        "finished", "closed", "final", "completed", "ended",
        "status_final", "unscoreable", "postponed", "cancelled",
        "canceled", "suspended",
    ):
        return False

    # 2. Check if active scores exist (> 0) while game is not marked final
    try:
        a_sc = float(away_score) if away_score is not None else 0
        h_sc = float(home_score) if home_score is not None else 0
        if a_sc > 0 or h_sc > 0:
            return True
    except (ValueError, TypeError):
        pass

    if raw_status in ("notstarted", "not_started", "scheduled", "open", "status_scheduled") or not raw_status:
        return False

    # 3. Explicit in-progress statuses
    IN_PROGRESS_KEYWORDS = (
        "inprogress", "in_progress", "in progress", "live",
        "halftime", "half_time", "half time", "half", "interrupted",
    )
    if any(kw in raw_status for kw in IN_PROGRESS_KEYWORDS):
        return True

    # 4. Live periods / quarters / innings / sets
    live_period_terms = (
        "quarter", "qtr", "inning", "1st", "2nd", "3rd", "4th",
        "ot", "overtime", "top ", "bot ", "bottom ", "set ",
    )
    if any(term in raw_status for term in live_period_terms):
        return True

    # 5. Live scores present while not marked pregame/notstarted
    if away_score is not None and home_score is not None:
        return True

    return False


def is_live_snapshot(snapshot) -> bool:
    """
    Returns True if the snapshot was generated during a live in-progress game,
    or contains live in-play analyses / second half deep think.
    """
    if not snapshot:
        return False
    if getattr(snapshot, "second_half_deep_think_status", None):
        return True
    raw = getattr(snapshot, "raw_data", None) or {}
    if raw.get("is_live") or (raw.get("game") or {}).get("is_live"):
        return True
    status = (raw.get("game") or {}).get("status") or raw.get("status")
    if str(status).lower() in ("inprogress", "in_progress", "halftime", "live"):
        return True
    try:
        from sports.models import LiveInPlayAnalysis
        if LiveInPlayAnalysis.objects.filter(snapshot_id=snapshot.pk).exists():
            return True
    except Exception:
        pass
    return False


def check_halftime_deep_think_in_progress(sports_data_id, game=None, snapshot=None):
    """
    Checks if Gemini Deep Think is currently in progress for the game, specifically:
    1. If second_half_deep_think_status == 'running' on any GameAnalysisSnapshot for this game.
    2. If any LiveInPlayAnalysis for this game has provider='deep_think' and status in ('running', 'pending').
    """
    from datetime import timedelta
    from django.utils import timezone

    if snapshot and getattr(snapshot, "second_half_deep_think_status", None) == "running":
        return True

    # 1. Check if second_half_deep_think is currently running on any snapshot for this game
    if sports_data_id:
        try:
            from sports.models import GameAnalysisSnapshot
            now = timezone.now()
            stale_cutoff = now - timedelta(minutes=60)
            if GameAnalysisSnapshot.objects.filter(
                sports_data_id=sports_data_id,
                second_half_deep_think_status=GameAnalysisSnapshot.SECOND_HALF_STATUS_RUNNING,
                second_half_deep_think_started_at__gt=stale_cutoff,
            ).exists():
                return True
        except Exception:
            pass

    # 2. Check if LiveInPlayAnalysis has deep_think running or pending
    if sports_data_id:
        try:
            from sports.models import LiveInPlayAnalysis
            if LiveInPlayAnalysis.objects.filter(
                sports_data_id=sports_data_id,
                provider=LiveInPlayAnalysis.PROVIDER_DEEP_THINK,
                status__in=[LiveInPlayAnalysis.STATUS_RUNNING, LiveInPlayAnalysis.STATUS_PENDING],
            ).exists():
                return True
        except Exception:
            pass

    return False


def create_snapshot(sports_data_id, market, pick, requested_by=None, force_live=False):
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


def upgrade_snapshot_to_live(snapshot):
    """
    Refreshes an existing GameAnalysisSnapshot with current live game context and scores.
    """
    if not snapshot:
        return snapshot
    context = fetch_game_context(snapshot.sports_data_id)
    if not context:
        return snapshot
    markdown = generate_markdown(context)
    normalized = normalize_board_row(context)
    pick_text = selection_text(context, snapshot.market, snapshot.pick)
    digest = hashlib.sha256(
        (markdown + "\n" + snapshot.market + "\n" + snapshot.pick).encode("utf-8")
    ).hexdigest()
    GameAnalysisSnapshot.objects.filter(pk=snapshot.pk).update(
        selection_text=pick_text,
        context_hash=digest,
        context_markdown=markdown,
        raw_data={"database": json_safe(context), "game": json_safe(normalized)},
    )
    snapshot.refresh_from_db()
    return snapshot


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


def get_or_create_shared_snapshot(sports_data_id, market, pick, requested_by=None, **kwargs):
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
    providers_to_queue = list(active_game_providers())
    if is_grok_disabled():
        # Fall back from grok to gpt_oss when grok is disabled/exhausted
        providers_to_queue = [p if p != "grok" else "gpt_oss" for p in providers_to_queue]
        # Deduplicate
        seen = set()
        providers_to_queue = [p for p in providers_to_queue if not (p in seen or seen.add(p))]

    for provider in providers_to_queue:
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

    # 1. Match structured prediction score / rating lines (taking the last match from the end)
    # Handles: Prediction Score: 6.5/10, Prediction Value: 6.5/10, Confidence Score: 6.5/10, Confidence: 6.5/10, Score: 6.5/10
    explicit_matches = list(re.finditer(
        r"(?:prediction\s*(?:score|value)|confidence\s*score|confidence|score|rating)\s*:\s*(\d+(?:\.\d+)?)\s*(?:/\s*10)?",
        content,
        re.IGNORECASE
    ))
    if explicit_matches:
        for m in reversed(explicit_matches):
            try:
                val = float(m.group(1))
                if 0.0 <= val <= 10.0:
                    return round(val, 1)
            except ValueError:
                continue

    # 2. General X/10 pattern (search backwards from end to avoid picking up in-text player/game stats)
    general_matches = list(re.finditer(r"(\d+(?:\.\d+)?)\s*/\s*10", content))
    if general_matches:
        for m in reversed(general_matches):
            try:
                val = float(m.group(1))
                if 0.0 <= val <= 10.0:
                    return round(val, 1)
            except ValueError:
                continue

    # 3. Match "Prediction: stance"
    pred_matches = list(re.finditer(r"Prediction:\s*(strong_agree|lean_agree|neutral|lean_disagree|strong_disagree)", content, re.IGNORECASE))
    if pred_matches:
        p = pred_matches[-1].group(1).lower()
        mapping = {
            "strong_agree": 8.5,
            "lean_agree": 6.5,
            "neutral": 5.0,
            "lean_disagree": 3.5,
            "strong_disagree": 1.5,
        }
        if p in mapping:
            return mapping[p]

    # 4. Match keywords
    if "MAD_GOOD_BET" in content:
        return 8.0
    if "VERY_BAD_BET" in content:
        return 2.0

    return 5.0


def compute_three_model_average(scores_dict):
    """
    Computes qualifying scores for the 3-model average across the primary models
    (OpenAI, Gemini, and GPT-OSS).

    Grok policy (GPT-OSS EOL readiness):
      - While GPT-OSS has a valid score, Grok is NEVER included in the average.
      - If GPT-OSS returns a 5/10 score (neutral/unopinionated), it is excluded from
        the average and Claude (Opus 5.5) is used as a fallback if available.
      - ONLY when GPT-OSS has no score (failed / EOL / unavailable), Grok is used
        as GPT-OSS's replacement slot in the 3-model average.

    Returns a list of float scores.
    """
    valid_scores = []
    for p in ("openai", "gemini"):
        sc = scores_dict.get(p)
        if sc is not None:
            try:
                f_sc = float(sc)
                if f_sc >= 0.0:
                    valid_scores.append(f_sc)
            except (ValueError, TypeError):
                pass

    oss_sc = scores_dict.get("gpt_oss")
    if oss_sc is None:
        oss_sc = scores_dict.get("oss")

    oss_valid = False
    if oss_sc is not None:
        try:
            f_oss = float(oss_sc)
            if f_oss >= 0.0:
                oss_valid = True
                if abs(f_oss - 5.0) < 1e-4:
                    # GPT-OSS returned 5/10: don't use it, try Claude instead (never Grok while OSS works)
                    claude_sc = scores_dict.get("claude")
                    if claude_sc is not None:
                        try:
                            f_claude = float(claude_sc)
                            if f_claude >= 0.0:
                                valid_scores.append(f_claude)
                        except (ValueError, TypeError):
                            pass
                else:
                    valid_scores.append(f_oss)
        except (ValueError, TypeError):
            pass

    if not oss_valid:
        # GPT-OSS stopped working / returned no score: substitute Grok as its replacement
        grok_sc = scores_dict.get("grok")
        if grok_sc is not None:
            try:
                f_grok = float(grok_sc)
                if f_grok >= 0.0:
                    valid_scores.append(f_grok)
            except (ValueError, TypeError):
                pass

    return valid_scores


def log_tail(log_file, limit=5000):
    log_file.seek(0)
    content = log_file.read()
    return content[-limit:].strip()


def run_attempts(attempt_ids):
    """
    Executes multiple model analysis attempts concurrently in parallel threads,
    with agy CLI queries automatically serialized via agy_execution_lock.
    Blocks until all attempts have completed.
    """
    close_old_connections()
    threads = []
    try:
        for attempt_id in attempt_ids:
            t = Thread(target=run_single_attempt_thread, args=(attempt_id,))
            threads.append(t)
            t.start()
        for t in threads:
            t.join()
    finally:
        close_old_connections()


def run_attempt(attempt_id):
    attempt = ModelAnalysisAttempt.objects.select_related("snapshot").get(pk=attempt_id)
    provider = PROVIDERS[attempt.provider]

    # If Grok is requested but disabled via marker file, skip and launch GPT-OSS fallback
    if attempt.provider == "grok" and is_grok_disabled():
        now = timezone.now()
        updated = ModelAnalysisAttempt.objects.filter(
            pk=attempt.pk,
            status=ModelAnalysisAttempt.STATUS_PENDING,
        ).update(
            status=ModelAnalysisAttempt.STATUS_FAILED,
            started_at=now,
            completed_at=now,
            error_message="Grok skipped (.grok_disabled marker active - credits exhausted). Falling back to GPT-OSS.",
        )
        if not updated:
            return
        # Ensure GPT-OSS is triggered as fallback under its own provider (clean DB isolation)
        has_oss = ModelAnalysisAttempt.objects.filter(
            snapshot_id=attempt.snapshot_id,
            provider="gpt_oss"
        ).exists()
        if not has_oss:
            queue_provider(attempt.snapshot, "gpt_oss", requested_by=attempt.requested_by)
        return

    if attempt.status != ModelAnalysisAttempt.STATUS_PENDING:
        return

    context_name = f"analysis_snapshot_{attempt.snapshot_id}_{attempt.pk}.md"
    context_path = REPO_DIR / "todays_splits" / context_name
    provider_dir = REPO_DIR / provider["directory"]
    approval_path = provider_dir / "approval.md"
    timeout = env_timeout(provider["timeout_env"], provider["default_timeout"])
    env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
    env["SKIP_SLACK"] = "1"

    is_agy_provider = PROVIDER_CLI_MAP.get(attempt.provider) == "agy"
    provider_lock = PROVIDER_LOCKS.get(attempt.provider, Lock())
    claimed_by_us = False

    try:
        with provider_lock:
            # If this provider uses agy CLI, wait for any active agy query ahead of it.
            # Other CLIs (codex, claude, grok) run concurrently in parallel.
            cli_lock = agy_execution_lock() if is_agy_provider else nullcontext()
            with cli_lock:
                # Atomically claim only after acquiring execution slot so queued rows stay STATUS_PENDING
                # in PostgreSQL and peer workers (e.g. Neo) can pick them up immediately.
                claimed = ModelAnalysisAttempt.objects.filter(
                    pk=attempt_id,
                    status=ModelAnalysisAttempt.STATUS_PENDING,
                ).update(
                    status=ModelAnalysisAttempt.STATUS_RUNNING,
                    started_at=timezone.now(),
                    completed_at=None,
                    error_message="",
                )
                if not claimed:
                    return
                claimed_by_us = True
                attempt = ModelAnalysisAttempt.objects.select_related("snapshot").get(pk=attempt_id)

                context_path.parent.mkdir(parents=True, exist_ok=True)
                raw_db = (attempt.snapshot.raw_data or {}).get("database") or {}
                if not raw_db and attempt.snapshot.sports_data_id:
                    raw_db = fetch_game_context(attempt.snapshot.sports_data_id) or {}
                splits_free_md = generate_fundamental_markdown_from_context(
                    raw_db,
                    pick_text=attempt.snapshot.selection_text,
                )
                context_path.write_text(splits_free_md, encoding="utf-8")
                # Clean up only this provider's local approval & conversation ID files (prevent clobbering concurrent models)
                conv_id_path = provider_dir / "last_conversation_id.txt"
                for cleanup_path in (approval_path, conv_id_path):
                    try:
                        cleanup_path.unlink()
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

                content = ""
                if approval_path.is_file():
                    content = approval_path.read_text(encoding="utf-8", errors="replace").strip()
                captured_conv_id = ""
                if conv_id_path.is_file():
                    try:
                        captured_conv_id = conv_id_path.read_text(encoding="utf-8", errors="replace").strip()
                    except Exception:
                        captured_conv_id = ""

        # Check if attempt was canceled by user while running
        current_status = ModelAnalysisAttempt.objects.filter(pk=attempt.pk).values_list("status", flat=True).first()
        if current_status not in ACTIVE_STATUSES:
            return

        if proc.returncode != 0 or not content:
            error = output_tail or f"{provider['label']} exited with code {proc.returncode}."

            # Check for Grok 429 / exhaustion in output
            if attempt.provider == "grok":
                err_lower = (output_tail or "").lower()
                if any(m in err_lower for m in ("429", "resource_exhausted", "resourceexhausted", "credits", "quota", "balance", "too many requests")):
                    set_grok_disabled("429 / resources exhausted")
                    has_oss = ModelAnalysisAttempt.objects.filter(
                        snapshot_id=attempt.snapshot_id,
                        provider="gpt_oss"
                    ).exists()
                    if not has_oss:
                        queue_provider(attempt.snapshot, "gpt_oss", requested_by=attempt.requested_by)

            ModelAnalysisAttempt.objects.filter(pk=attempt.pk).update(
                status=ModelAnalysisAttempt.STATUS_FAILED,
                error_message=error,
                completed_at=timezone.now(),
            )
        else:
            update_kwargs = {
                "status": ModelAnalysisAttempt.STATUS_COMPLETE,
                "score": score_from_text(content),
                "analysis_text": content,
                "error_message": "",
                "completed_at": timezone.now(),
            }
            if captured_conv_id:
                update_kwargs["conversation_id"] = captured_conv_id[:128]
            ModelAnalysisAttempt.objects.filter(pk=attempt.pk).update(**update_kwargs)
            if captured_conv_id and os.environ.get("WEB_SEARCH_SNAPSHOTS_PAUSED", "1").strip().lower() in ("0", "false", "no", "off"):
                try:
                    from web_search_lake import ingest_single_conversation
                    ingest_single_conversation(
                        conversation_id=captured_conv_id,
                        attempt_id=attempt.pk,
                        snapshot_id=str(attempt.snapshot_id),
                        sports_data_id=attempt.snapshot.sports_data_id,
                        provider=attempt.provider,
                    )
                except Exception as ws_exc:
                    print(f"[analysis] Warning: web_search_lake capture failed: {ws_exc}", file=sys.stderr)
            try:
                sync_snapshot_to_temp_picks(attempt.snapshot)
            except Exception as sync_exc:
                print(f"[analysis] Warning: sync_snapshot_to_temp_picks failed: {sync_exc}", file=sys.stderr)

        # 1. Main 3 models completion trigger -> generate AI summary immediately (do not wait for Grok or Fable)
        main_active_left = ModelAnalysisAttempt.objects.filter(
            snapshot_id=attempt.snapshot_id,
            provider__in=MAIN_PROVIDERS,
            status__in=ACTIVE_STATUSES
        ).exists()
        if not main_active_left and attempt.provider in MAIN_PROVIDERS:
            try:
                generate_and_save_ai_summary(attempt.snapshot)
            except Exception as sum_exc:
                print(f"[analysis] Warning: Auto AI summary generation failed: {sum_exc}", file=sys.stderr)

        # 2. Secondary models completion trigger (Grok & Claude Fable) -> generate super_grok_fable_summary
        sec_active_left = ModelAnalysisAttempt.objects.filter(
            snapshot_id=attempt.snapshot_id,
            provider__in=SECONDARY_PROVIDERS,
            status__in=ACTIVE_STATUSES
        ).exists()
        if not sec_active_left and attempt.provider in SECONDARY_PROVIDERS:
            try:
                generate_and_save_super_grok_fable_summary(attempt.snapshot)
            except Exception as sec_exc:
                print(f"[analysis] Warning: Auto super grok/fable summary failed: {sec_exc}", file=sys.stderr)

        # 3. All 5 models completion trigger -> generate all summaries if no active models remain
        all_active_left = ModelAnalysisAttempt.objects.filter(
            snapshot_id=attempt.snapshot_id,
            status__in=ACTIVE_STATUSES
        ).exists()
        if not all_active_left:
            try:
                generate_and_save_ai_summary(attempt.snapshot)
            except Exception as sum_exc:
                print(f"[analysis] Warning: Final AI summary generation failed: {sum_exc}", file=sys.stderr)
            try:
                generate_and_save_super_grok_fable_summary(attempt.snapshot)
            except Exception as sec_exc:
                print(f"[analysis] Warning: Final super grok/fable summary failed: {sec_exc}", file=sys.stderr)
            try:
                generate_and_save_full_summary(attempt.snapshot)
            except Exception as full_exc:
                print(f"[analysis] Warning: Final full 5-model summary failed: {full_exc}", file=sys.stderr)

    except Exception as exc:
        if claimed_by_us:
            current_status = ModelAnalysisAttempt.objects.filter(pk=attempt.pk).values_list("status", flat=True).first()
            if current_status in ACTIVE_STATUSES:
                ModelAnalysisAttempt.objects.filter(pk=attempt.pk).update(
                    status=ModelAnalysisAttempt.STATUS_FAILED,
                    error_message=f"{type(exc).__name__}: {exc}",
                    completed_at=timezone.now(),
                )
                main_active_left = ModelAnalysisAttempt.objects.filter(
                    snapshot_id=attempt.snapshot_id,
                    provider__in=MAIN_PROVIDERS,
                    status__in=ACTIVE_STATUSES
                ).exists()
                if not main_active_left and attempt.provider in MAIN_PROVIDERS:
                    try:
                        generate_and_save_ai_summary(attempt.snapshot)
                    except Exception as sum_exc:
                        print(f"[analysis] Warning: Auto AI summary generation failed: {sum_exc}", file=sys.stderr)

                sec_active_left = ModelAnalysisAttempt.objects.filter(
                    snapshot_id=attempt.snapshot_id,
                    provider__in=SECONDARY_PROVIDERS,
                    status__in=ACTIVE_STATUSES
                ).exists()
                if not sec_active_left and attempt.provider in SECONDARY_PROVIDERS:
                    try:
                        generate_and_save_super_grok_fable_summary(attempt.snapshot)
                    except Exception as sec_exc:
                        print(f"[analysis] Warning: Auto super grok/fable summary failed: {sec_exc}", file=sys.stderr)
    finally:
        if claimed_by_us:
            try:
                context_path.unlink()
            except FileNotFoundError:
                pass


def generate_and_save_ai_summary(snapshot):
    """
    Synthesizes completed model attempts for a GameAnalysisSnapshot using gemini_summary
    and saves the resulting bullet points to snapshot.ai_summary, temp.picks.ai_summary,
    and sports.predictions.ai_summary.
    Uses ONLY the 3 main models (OpenAI, Gemini, GPT-OSS).
    """
    try:
        from gemini.gemini_summary import summarize_analyses
    except ImportError:
        sys.path.insert(0, str(REPO_DIR / "gemini"))
        from gemini_summary import summarize_analyses

    # Only include latest completed attempt for each of the 3 main models
    attempts_map = {}
    for att in snapshot.attempts.filter(
        provider__in=MAIN_PROVIDERS,
        status=ModelAnalysisAttempt.STATUS_COMPLETE
    ).order_by("created_at"):
        attempts_map[att.provider] = att

    model_data_list = []
    for att in attempts_map.values():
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
                        "UPDATE sports.predictions SET ai_summary = %s WHERE game_id = %s;",
                        (summary, snapshot.sports_data_id),
                    )
        except Exception as exc:
            print(f"[analysis] Warning: failed updating ai_summary: {exc}", file=sys.stderr)

        try:
            sync_snapshot_to_temp_picks(snapshot)
        except Exception:
            pass

    return summary


def sync_snapshot_to_temp_picks(snapshot):
    """
    Syncs completed model attempts and average score from GameAnalysisSnapshot
    into temp.picks for rows matching sports_data_id.
    """
    if not snapshot or not getattr(snapshot, "sports_data_id", None):
        return

    from django.db import connection, transaction
    from .models import ModelAnalysisAttempt

    # Gather attempts
    attempts = {
        att.provider: att
        for att in ModelAnalysisAttempt.objects.filter(
            snapshot_id=snapshot.pk,
            status=ModelAnalysisAttempt.STATUS_COMPLETE
        )
    }
    if not attempts:
        return

    active_keys = ("openai", "gemini", "gpt_oss", "claude", "grok")
    scores = {}
    texts = {}
    for key in active_keys:
        att = attempts.get(key)
        if att:
            scores[key] = att.score
            texts[key] = att.analysis_text or ""
        else:
            scores[key] = None
            texts[key] = ""

    valid_scores = compute_three_model_average(scores)
    avg_score = round(sum(valid_scores) / len(valid_scores), 2) if valid_scores else None

    # Find matching non-prop picks in temp.picks
    with transaction.atomic():
        with connection.cursor() as cur:
            cur.execute(
                "SELECT mid, pick_text, prop FROM temp.picks WHERE sports_data_id = %s AND COALESCE(prop, false) = false;",
                (snapshot.sports_data_id,),
            )
            pick_rows = cur.fetchall()
            if not pick_rows:
                return

            target_mids = []
            snap_mkt = (snapshot.market or "").lower()
            snap_pick = (snapshot.pick or "").lower()
            game_ctx = fetch_game_context(snapshot.sports_data_id)
            try:
                from .vsin import resolve_pick_analysis_target
            except Exception:
                resolve_pick_analysis_target = None

            for p_mid, p_text, is_prop in pick_rows:
                if is_prop:
                    continue
                if resolve_pick_analysis_target and game_ctx:
                    p_mkt, p_dir, p_is_prop = resolve_pick_analysis_target(p_text, bool(is_prop), game_ctx)
                    if p_is_prop:
                        continue
                    if p_mkt and p_dir:
                        if snap_mkt in ("spread", "moneyline") and p_mkt in ("spread", "moneyline"):
                            if p_dir.lower() == snap_pick:
                                target_mids.append(p_mid)
                        elif p_mkt.lower() == snap_mkt and p_dir.lower() == snap_pick:
                            target_mids.append(p_mid)
                        continue
                pt_lower = (p_text or "").lower()
                if snap_mkt == "total":
                    if snap_pick == "over" and "over" in pt_lower:
                        target_mids.append(p_mid)
                    elif snap_pick == "under" and "under" in pt_lower:
                        target_mids.append(p_mid)
                elif len(pick_rows) == 1:
                    target_mids.append(p_mid)

            summary = getattr(snapshot, "ai_summary", None) or ""

            for t_mid in target_mids:
                cur.execute("""
                    UPDATE temp.picks SET
                        score_openai = COALESCE(%s, score_openai),
                        prediction_openai_text = COALESCE(NULLIF(%s, ''), prediction_openai_text),
                        score_gemini = COALESCE(%s, score_gemini),
                        prediction_gemini_text = COALESCE(NULLIF(%s, ''), prediction_gemini_text),
                        score_gpt_oss = COALESCE(%s, score_gpt_oss),
                        gpt_oss_score = COALESCE(%s, gpt_oss_score),
                        prediction_gpt_oss_text = COALESCE(NULLIF(%s, ''), prediction_gpt_oss_text),
                        gpt_oss_text = COALESCE(NULLIF(%s, ''), gpt_oss_text),
                        score_claude = COALESCE(%s, score_claude),
                        prediction_claude_text = COALESCE(NULLIF(%s, ''), prediction_claude_text),
                        score_grok = COALESCE(%s, score_grok),
                        prediction_grok_text = COALESCE(NULLIF(%s, ''), prediction_grok_text),
                        average_score = COALESCE(%s, average_score),
                        ai_summary = COALESCE(NULLIF(%s, ''), ai_summary),
                        modified_at = NOW()
                    WHERE mid = %s;
                """, (
                    scores.get("openai"), texts.get("openai"),
                    scores.get("gemini"), texts.get("gemini"),
                    scores.get("gpt_oss"), scores.get("gpt_oss"), texts.get("gpt_oss"), texts.get("gpt_oss"),
                    scores.get("claude"), texts.get("claude"),
                    scores.get("grok"), texts.get("grok"),
                    avg_score,
                    summary,
                    t_mid
                ))


def super_grok_fable_average_score(snapshot):
    """
    Computes average score for Grok 4.6 and Claude Fable.
    Returns float or None if neither model has completed with a score.
    """
    payloads = provider_payloads(snapshot)
    scores = [
        payloads[p]["score"]
        for p in SECONDARY_PROVIDERS
        if p in payloads and payloads[p]["status"] == "complete" and payloads[p]["score"] is not None
    ]
    return round(sum(scores) / len(scores), 1) if scores else None


def generate_and_save_super_grok_fable_summary(snapshot):
    """
    Synthesizes Grok 4.6 and Claude Fable 5.1 analyses using Claude Fable (medium effort)
    and saves to snapshot.super_grok_fable_summary_text and snapshot.super_grok_fable_avg_score.
    """
    try:
        from gemini.gemini_summary import summarize_super_grok_fable
    except ImportError:
        sys.path.insert(0, str(REPO_DIR / "gemini"))
        from gemini_summary import summarize_super_grok_fable

    # Only include latest completed attempt for each secondary model
    attempts_map = {}
    for att in snapshot.attempts.filter(
        provider__in=SECONDARY_PROVIDERS,
        status=ModelAnalysisAttempt.STATUS_COMPLETE
    ).order_by("created_at"):
        attempts_map[att.provider] = att

    model_data_list = []
    for att in attempts_map.values():
        if att.analysis_text:
            model_data_list.append({
                "provider": PROVIDERS.get(att.provider, {}).get("label", att.provider),
                "score": att.score,
                "text": att.analysis_text,
            })

    avg_score = super_grok_fable_average_score(snapshot)
    if avg_score is not None:
        GameAnalysisSnapshot.objects.filter(pk=snapshot.pk).update(super_grok_fable_avg_score=avg_score)
        snapshot.super_grok_fable_avg_score = avg_score

    if not model_data_list:
        return ""

    summary = summarize_super_grok_fable(snapshot.selection_text, model_data_list, average_score=avg_score)
    if summary:
        GameAnalysisSnapshot.objects.filter(pk=snapshot.pk).update(
            super_grok_fable_summary_text=summary,
            super_grok_fable_avg_score=avg_score,
        )
        snapshot.super_grok_fable_summary_text = summary
        try:
            sync_snapshot_to_temp_picks(snapshot)
        except Exception:
            pass

    return summary


def generate_and_save_full_summary(snapshot):
    """
    Synthesizes all 5 model analyses (OpenAI, Gemini, GPT-OSS, Claude Fable, Grok)
    using Gemini 3.8 with high effort and no web search,
    and saves to snapshot.full_summary_text.
    """
    try:
        from gemini.gemini_summary import summarize_full_5_models
    except ImportError:
        sys.path.insert(0, str(REPO_DIR / "gemini"))
        from gemini_summary import summarize_full_5_models

    # Only include latest completed attempt for each model
    attempts_map = {}
    for att in snapshot.attempts.filter(
        status=ModelAnalysisAttempt.STATUS_COMPLETE
    ).order_by("created_at"):
        attempts_map[att.provider] = att

    model_data_list = []
    for att in attempts_map.values():
        if att.analysis_text:
            model_data_list.append({
                "provider": PROVIDERS.get(att.provider, {}).get("label", att.provider),
                "score": att.score,
                "text": att.analysis_text,
            })

    if not model_data_list:
        return ""

    avg_score = average_latest_score(snapshot)
    summary = summarize_full_5_models(snapshot.selection_text, model_data_list, average_score=avg_score)
    if summary:
        GameAnalysisSnapshot.objects.filter(pk=snapshot.pk).update(full_summary_text=summary)
        snapshot.full_summary_text = summary
        try:
            sync_snapshot_to_temp_picks(snapshot)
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
    payloads = provider_payloads(snapshot)
    scores_dict = {
        p: payloads[p]["score"]
        for p in ("openai", "gemini", "gpt_oss", "claude", "grok")
        if p in payloads and payloads[p]["status"] == "complete" and payloads[p]["score"] is not None
    }
    scores = compute_three_model_average(scores_dict)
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
        py_bin = resolve_venv_python(REPO_DIR)
        env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
        major_sports = {"MLB", "NBA", "NFL", "NHL", "CFB", "CBB", "WNB"}
        monitor_command = (
            ["bash", "run_all_monitors.sh"]
            if sport in major_sports
            else [py_bin, "monitor_dk_other.py", "print"]
        )
        code, output = run_command(monitor_command, 1200, env)
        if code != 0:
            errors.append(output or f"Market monitor exited with code {code}.")

        if context.get("pk_id"):
            code, output = run_command(
                [
                    py_bin,
                    "pikkit_refresh_event.py",
                    "--sports-data-id",
                    str(refresh.sports_data_id),
                ],
                120,
                env,
            )
            if code != 0:
                if "Timed out waiting for Pikkit lock" in (output or "") or "Pikkit job is currently running" in (output or ""):
                    logger.info(f"Pikkit refresh for {refresh.sports_data_id} busy in background; proceeding with snapshot.")
                else:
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


def build_analysis_queue_model_correlation(days=30):
    """
    Computes win correlation and record breakdown by AI model and score tier
    for finalized GameAnalysisSnapshots in the last 30 days (or specified days).
    """
    import math
    from collections import defaultdict
    from datetime import timedelta

    SCORE_TIER_SPECS = [
        ('ge_78', '≥ 7.8', lambda s: s >= 7.8, 'rgba(34, 197, 94, 0.16)', '#4ade80'),
        ('ge_90', '≥ 9.0', lambda s: s >= 9.0, 'rgba(16, 185, 129, 0.22)', '#34d399'),
        ('85_90', '8.5 – 8.9', lambda s: 8.5 <= s < 9.0, 'rgba(34, 197, 94, 0.14)', '#4ade80'),
        ('80_85', '8.0 – 8.4', lambda s: 8.0 <= s < 8.5, 'rgba(34, 197, 94, 0.10)', '#6ee7b7'),
        ('75_80', '7.5 – 7.9', lambda s: 7.5 <= s < 8.0, 'rgba(34, 197, 94, 0.06)', '#86efac'),
        ('70_75', '7.0 – 7.4', lambda s: 7.0 <= s < 7.5, 'rgba(59, 130, 246, 0.08)', '#93c5fd'),
        ('65_70', '6.5 – 6.9', lambda s: 6.5 <= s < 7.0, 'rgba(59, 130, 246, 0.04)', '#bfdbfe'),
        ('60_65', '6.0 – 6.4', lambda s: 6.0 <= s < 6.5, 'rgba(255, 255, 255, 0.03)', '#cbd5e1'),
        ('55_60', '5.5 – 5.9', lambda s: 5.5 <= s < 6.0, 'rgba(234, 179, 8, 0.06)', '#fde047'),
        ('50_55', '5.0 – 5.4', lambda s: 5.0 <= s < 5.5, 'rgba(249, 115, 22, 0.08)', '#fb923c'),
        ('45_50', '4.5 – 4.9', lambda s: 4.5 <= s < 5.0, 'rgba(244, 63, 94, 0.06)', '#f87171'),
        ('40_45', '4.0 – 4.4', lambda s: 4.0 <= s < 4.5, 'rgba(244, 63, 94, 0.09)', '#ef4444'),
        ('35_40', '3.5 – 3.9', lambda s: 3.5 <= s < 4.0, 'rgba(220, 38, 38, 0.14)', '#dc2626'),
        ('30_35', '3.0 – 3.4', lambda s: 3.0 <= s < 3.5, 'rgba(185, 28, 28, 0.18)', '#ef4444'),
        ('le_30', '< 3.0', lambda s: s < 3.0, 'rgba(153, 27, 27, 0.22)', '#fca5a5'),
    ]

    tier_headers = [
        {'key': spec[0], 'label': spec[1], 'bg': spec[3], 'color': spec[4]}
        for spec in SCORE_TIER_SPECS
    ]
    days_lbl = 'Last 14 Days' if days == 14 else ('Last 30 Days' if days == 30 else (f'Last {days} Days' if days else 'All Time'))

    cutoff = timezone.now() - timedelta(days=days) if days else None
    if cutoff:
        snap_qs = GameAnalysisSnapshot.objects.filter(created_at__gte=cutoff).values('id', 'sports_data_id', 'market', 'pick', 'created_at')
    else:
        snap_qs = GameAnalysisSnapshot.objects.all().values('id', 'sports_data_id', 'market', 'pick', 'created_at')

    snap_map = {s['id']: s for s in snap_qs}
    game_ids = list({s['sports_data_id'] for s in snap_map.values()})

    if not game_ids:
        return {
            'model_rows': [],
            'tier_headers': tier_headers,
            'total_graded': 0,
            'days': days,
            'days_label': days_lbl,
        }

    games = {}
    try:
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute('''
                    SELECT id, is_final, cover, cover_ml, cover_t, sport, away_team, home_team,
                           home_score, away_score, close, close_spread_pk, close_t, close_total_pk,
                           home_reg_score, away_reg_score
                    FROM sports.data
                    WHERE id = ANY(%s) AND is_final = true;
                ''', [game_ids])
                games = {
                    r[0]: {
                        'is_final': r[1],
                        'cover': r[2],
                        'cover_ml': r[3],
                        'cover_t': r[4],
                        'sport': r[5],
                        'away': r[6],
                        'home': r[7],
                        'home_score': r[8],
                        'away_score': r[9],
                        'close': r[10],
                        'close_spread_pk': r[11],
                        'close_t': r[12],
                        'close_total_pk': r[13],
                        'home_reg_score': r[14],
                        'away_reg_score': r[15],
                    }
                    for r in cur.fetchall()
                }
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
            cov = g.get('cover')
            if cov is not None:
                if cov > 0:
                    outcome = 'win' if pick == 'home' else 'loss'
                elif cov < 0:
                    outcome = 'win' if pick == 'away' else 'loss'
                else:
                    outcome = 'push'
            else:
                h = g.get('home_score')
                a = g.get('away_score')
                if h is not None and a is not None:
                    sp_str = (g.get('sport') or '').upper()
                    if sp_str in ('UFC', 'MMA'):
                        if float(h) > float(a):
                            outcome = 'win' if pick == 'home' else 'loss'
                        elif float(a) > float(h):
                            outcome = 'win' if pick == 'away' else 'loss'
                        else:
                            outcome = 'push'
                    else:
                        sp = float(g.get('close_spread_pk') or g.get('close') or 0.0)
                        if (float(h) + sp) > float(a):
                            outcome = 'win' if pick == 'home' else 'loss'
                        elif (float(h) + sp) < float(a):
                            outcome = 'win' if pick == 'away' else 'loss'
                        else:
                            outcome = 'push'
        elif mkey == 'moneyline':
            cov = g.get('cover_ml')
            if cov is not None:
                if cov > 0:
                    outcome = 'win' if pick == 'home' else 'loss'
                elif cov < 0:
                    outcome = 'win' if pick == 'away' else 'loss'
                else:
                    outcome = 'push'
            else:
                h = g.get('home_score')
                a = g.get('away_score')
                if h is not None and a is not None:
                    sp_str = (g.get('sport') or '').upper()
                    if sp_str in ('TEN', 'TENNIS'):
                        hr = g.get('home_reg_score')
                        ar = g.get('away_reg_score')
                        if hr is not None and ar is not None and (hr > 0 or ar > 0):
                            if hr > ar:
                                outcome = 'win' if pick == 'home' else 'loss'
                            elif ar > hr:
                                outcome = 'win' if pick == 'away' else 'loss'
                            else:
                                outcome = 'push'
                    if outcome is None:
                        if float(h) > float(a):
                            outcome = 'win' if pick == 'home' else 'loss'
                        elif float(a) > float(h):
                            outcome = 'win' if pick == 'away' else 'loss'
                        else:
                            outcome = 'push'
        elif mkey == 'total':
            cov = g.get('cover_t')
            if cov is not None:
                if cov > 0:
                    outcome = 'win' if pick == 'over' else 'loss'
                elif cov < 0:
                    outcome = 'win' if pick == 'under' else 'loss'
                else:
                    outcome = 'push'
            else:
                h = g.get('home_score')
                a = g.get('away_score')
                if h is not None and a is not None:
                    tot = float(g.get('close_total_pk') or g.get('close_t') or 0.0)
                    if (float(h) + float(a)) > tot:
                        outcome = 'win' if pick == 'over' else 'loss'
                    elif (float(h) + float(a)) < tot:
                        outcome = 'win' if pick == 'under' else 'loss'
                    else:
                        outcome = 'push'

        if outcome and outcome != 'push':
            snapshot_results[s_id] = {
                'outcome': outcome,
                'is_win': 1 if outcome == 'win' else 0,
            }

    provider_labels = {
        'avg': 'All-Model Consensus (Historical Avg)',
        'curr_4_avg': 'Current 4 Models Consensus (Gemini, Claude, GPT-OSS, OpenAI)',
        'curr_4_all': 'Current 4 Models in Use (Gemini, Claude, GPT-OSS, OpenAI)',
        'openai': 'OpenAI',
        'gemini': 'Gemini',
        'claude': 'Claude Opus 5.5',
        'gpt_oss': 'GPT-OSS 120B',
        'grok': 'Grok 4.7',
        'kimi': 'Kimi',
    }

    CURRENT_4_MODELS = {'openai', 'gemini', 'claude', 'gpt_oss'}

    models_data = {}
    for prov in provider_labels:
        models_data[prov] = {
            'provider': prov,
            'label': provider_labels[prov],
            'scores': [],
            'wins': 0,
            'losses': 0,
            'tiers': {
                spec[0]: {
                    'key': spec[0],
                    'label': spec[1],
                    'wins': 0,
                    'losses': 0,
                    'total': 0,
                    'pct': 0.0,
                    'bg': spec[3],
                    'color': spec[4],
                }
                for spec in SCORE_TIER_SPECS
            },
            'fade_le3': {'wins': 0, 'losses': 0, 'total': 0, 'pct': 0.0, 'record': '0W - 0L'},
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

    def record_score(prov_key, sc, is_win):
        d = models_data[prov_key]
        d['scores'].append((sc, is_win))
        if is_win == 1:
            d['wins'] += 1
        else:
            d['losses'] += 1

        for spec in SCORE_TIER_SPECS:
            tier_k, _, tier_fn, _, _ = spec
            if tier_fn(sc):
                t = d['tiers'][tier_k]
                t['total'] += 1
                if is_win == 1:
                    t['wins'] += 1
                else:
                    t['losses'] += 1

        # Fade score <= 3.0
        if sc <= 3.0:
            d['fade_le3']['total'] += 1
            if is_win == 0:
                d['fade_le3']['wins'] += 1
            else:
                d['fade_le3']['losses'] += 1

        # Fade score <= 4.0
        if sc <= 4.0:
            d['fade_le4']['total'] += 1
            if is_win == 0:
                d['fade_le4']['wins'] += 1
            else:
                d['fade_le4']['losses'] += 1

        # Fade score <= 5.0
        if sc <= 5.0:
            d['fade_le5']['total'] += 1
            if is_win == 0:
                d['fade_le5']['wins'] += 1
            else:
                d['fade_le5']['losses'] += 1

        # Fade score <= 6.0
        if sc <= 6.0:
            d['fade_le6']['total'] += 1
            if is_win == 0:
                d['fade_le6']['wins'] += 1
            else:
                d['fade_le6']['losses'] += 1

    for s_id, s_info in snapshot_results.items():
        att_list = attempts_by_snapshot.get(s_id, [])
        scores_list = []
        c4_scores_list = []
        c4_provs_present = set()
        is_win = s_info['is_win']

        for att in att_list:
            sc = att['score']
            if sc is None:
                continue
            if sc > 10.0:
                sc = sc / 10.0 if sc <= 100.0 else 10.0
            prov = att['provider']
            if prov in models_data:
                record_score(prov, sc, is_win)

            scores_list.append(sc)
            if prov in CURRENT_4_MODELS:
                c4_scores_list.append(sc)
                c4_provs_present.add(prov)

        # 1. Consensus Average across all completed models
        if scores_list:
            avg_sc = sum(scores_list) / len(scores_list)
            record_score('avg', avg_sc, is_win)

        # 2. Average of current 4 models
        if c4_scores_list:
            avg_c4 = sum(c4_scores_list) / len(c4_scores_list)
            record_score('curr_4_avg', avg_c4, is_win)

        # 3. All 4 current models present (gemini, claude, grok, openai)
        if CURRENT_4_MODELS.issubset(c4_provs_present) and len(c4_scores_list) >= 4:
            avg_c4_all = sum(c4_scores_list) / len(c4_scores_list)
            record_score('curr_4_all', avg_c4_all, is_win)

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

        tier_list = []
        for spec in SCORE_TIER_SPECS:
            tk = spec[0]
            t = d['tiers'][tk]
            t['pct'] = round(t['wins'] / t['total'] * 100.0, 1) if t['total'] > 0 else 0.0
            t['record'] = f"{t['wins']}W - {t['losses']}L"
            tier_list.append(t)

        for fk in ('fade_le3', 'fade_le4', 'fade_le5', 'fade_le6'):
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
            'tier_list': tier_list,
            'tiers': d['tiers'],
            'fade_le3': d['fade_le3'],
            'fade_le4': d['fade_le4'],
            'fade_le5': d['fade_le5'],
            'fade_le6': d['fade_le6'],
        })

    def sort_order(x):
        if x['provider'] == 'avg': return (0, -x['total'])
        if x['provider'] == 'curr_4_avg': return (1, -x['total'])
        if x['provider'] == 'curr_4_all': return (2, -x['total'])
        return (3, -x['total'])

    model_rows.sort(key=sort_order)
    tier_headers = [
        {'key': spec[0], 'label': spec[1], 'bg': spec[3], 'color': spec[4]}
        for spec in SCORE_TIER_SPECS
    ]
    days_lbl = 'Last 14 Days' if days == 14 else ('Last 30 Days' if days == 30 else (f'Last {days} Days' if days else 'All Time'))
    return {
        'model_rows': model_rows,
        'tier_headers': tier_headers,
        'total_graded': len(snapshot_results),
        'days': days,
        'days_label': days_lbl,
    }


def build_manual_analysis_alert_message(snapshot, username="user", comments=None, base_url="https://betsy.gpt-bet.com"):
    """
    Builds the formatted Slack alert text string for a Manual Analysis snapshot alert.
    """
    from .board import normalize_board_row, attach_vsin_picks

    raw_game = None
    with connection.cursor() as cur:
        cur.execute("SELECT * FROM sports.data WHERE id = %s", [snapshot.sports_data_id])
        desc = cur.description
        if desc:
            cols = [c[0] for c in desc]
            row = cur.fetchone()
            if row:
                raw_game = dict(zip(cols, row))

    board_row = normalize_board_row(raw_game) if raw_game else {}
    if board_row:
        attach_vsin_picks([board_row])

    markets_by_key = {m["key"]: m for m in board_row.get("markets", [])}
    sport_prefix = (board_row.get("sport_prefix") or (snapshot.raw_data or {}).get("game", {}).get("sport_prefix") or "SPORTS").upper()
    away = board_row.get("away_team") or (snapshot.raw_data or {}).get("game", {}).get("away_team", "Away")
    home = board_row.get("home_team") or (snapshot.raw_data or {}).get("game", {}).get("home_team", "Home")
    rot = board_row.get("rot") or ""
    time_lbl = board_row.get("time_label") or ""
    if not time_lbl or time_lbl == "-":
        time_lbl = board_row.get("date_label") or ""

    instruction = ""
    try:
        from check_starting_soon_alerts import format_alert_pick_instruction
        instruction = format_alert_pick_instruction(
            snapshot.market,
            snapshot.pick,
            home,
            away,
            markets=markets_by_key,
            raw_game=raw_game,
            sport_prefix=sport_prefix,
        )
    except Exception:
        pass

    if not instruction:
        instruction = (snapshot.selection_text or "").strip()
        if " - " in instruction:
            instruction = instruction.split(" - ", 1)[1].strip()
        if not instruction.lower().startswith("take "):
            instruction = f"Take {instruction}"
        if not (instruction.endswith(" against") or instruction.endswith(" in")):
            instruction = f"{instruction} against"

    rot_str = f"rotation number: {rot}" if rot else ""
    raw_vol = float(raw_game.get("wager_sum") or 0.0) if raw_game else 0.0
    pk_vol = float(raw_game.get("total_wagered_pk") or 0.0) if raw_game else 0.0
    wager_volume = max(raw_vol, pk_vol)
    vol_str = f"volume: ${wager_volume:,.0f}" if wager_volume > 0 else ""
    pk_move_val = str(raw_game.get("line_movement_pk") or raw_game.get("pk_move") or "").strip() if raw_game else ""

    m_key = snapshot.market
    m_obj = markets_by_key.get(m_key) or {}
    cashes = []
    tickets = []
    for s in m_obj.get("sources", []):
        if s.get("cash") is not None:
            try:
                cashes.append(float(s["cash"]))
            except (ValueError, TypeError):
                pass
        if s.get("tickets") is not None:
            try:
                tickets.append(float(s["tickets"]))
            except (ValueError, TypeError):
                pass
    avg_cash = f"{sum(cashes)/len(cashes):.0f}%" if cashes else ""
    avg_tix = f"{sum(tickets)/len(tickets):.0f}%" if tickets else ""

    avg_score = average_latest_score(snapshot)
    avg_score_str = f"{avg_score:.1f}/10" if avg_score is not None else ""
    ai_summary = (snapshot.ai_summary or "").strip()

    vsin_picks = board_row.get("vsin_picks") or []
    vsin_str = ""
    if vsin_picks:
        items = []
        for p in vsin_picks:
            if not p.get("text"):
                continue
            prop_tag = " [Prop]" if p.get("is_prop") else ""
            items.append(f"{p['expert']}: {p['text']}{prop_tag}")
        if items:
            vsin_str = "vsin: " + " | ".join(items)

    analysis_url = f"{base_url}/betsy/analysis/{snapshot.pk}"

    head_parts = ["📢 MANUAL ANALYSIS:"]
    if time_lbl:
        head_parts.append(time_lbl)
    if sport_prefix:
        head_parts.append(sport_prefix)
    head_parts.append(instruction)
    if rot_str:
        head_parts.append(rot_str)

    msg_parts = [
        " ".join(head_parts).strip(),
        f"threshold: Triggered by {username}",
    ]
    if comments and str(comments).strip():
        msg_parts.append(f"comments: {str(comments).strip()}")
    msg_parts.append(f"matchup: {away} @ {home}")
    if vol_str:
        msg_parts.append(vol_str)
    if pk_move_val:
        msg_parts.append(f"pk_move: {pk_move_val}")
    if avg_cash and avg_tix:
        if m_key in ("total", "team_total"):
            msg_parts.append(f"avg_cash_total: {avg_cash} | avg_tickets_total: {avg_tix}")
        else:
            msg_parts.append(f"avg_cash_side: {avg_cash} | avg_tickets_side: {avg_tix}")
    elif avg_cash:
        msg_parts.append(f"avg_cash: {avg_cash}")
    elif avg_tix:
        msg_parts.append(f"avg_tickets: {avg_tix}")
    if avg_score_str:
        msg_parts.append(f"ai_score: {avg_score_str}")
    if ai_summary:
        msg_parts.append(f"ai_summary: {ai_summary}")
    if analysis_url:
        msg_parts.append(f"url: {analysis_url}")
    try:
        from update_live_scores import resolve_bovada_matchup
        bov_info = resolve_bovada_matchup(sport_prefix, home, away)
        bov_url = (bov_info or {}).get("bovada_url") or ""
        if bov_url:
            msg_parts.append(f"bovada_url: {bov_url}")
    except Exception:
        pass
    if vsin_str:
        msg_parts.append(vsin_str)

    return "\n".join(msg_parts)


def post_manual_analysis_to_slack(snapshot, username="user", comments=None, channel="betsy", base_url="https://betsy.gpt-bet.com"):
    message = build_manual_analysis_alert_message(
        snapshot, username=username, comments=comments, base_url=base_url
    )
    script_path = REPO_DIR / "post_slack.py"
    cmd = [sys.executable, str(script_path), message, channel, "--alert"]
    res = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO_DIR)
    if res.returncode != 0:
        raise RuntimeError(f"post_slack failed (code {res.returncode}): {res.stderr or res.stdout}")
    return {"ok": True, "channel": channel, "output": res.stdout}


def build_live_in_play_alert_message(live_obj, username="user", comments=None, base_url="https://betsy.gpt-bet.com"):
    """
    Builds the Slack alert message payload for live in-play analysis runs.
    Formatted to be parsed by post_slack.py with --alert (Block Kit).
    """
    from sports.live_in_play import extract_clean_response

    snapshot = live_obj.snapshot
    sport_prefix = ""
    away = ""
    home = ""
    analysis_url = ""
    sports_data_id = live_obj.sports_data_id or (snapshot.sports_data_id if snapshot else None)

    if sports_data_id:
        from django.db import connection
        try:
            with connection.cursor() as cur:
                cur.execute("SELECT sport, away_team, home_team FROM sports.data WHERE id = %s", [sports_data_id])
                row = cur.fetchone()
                if row:
                    sport_prefix = (row[0] or "").upper()
                    away = row[1] or ""
                    home = row[2] or ""
        except Exception:
            pass

    if not away and snapshot and hasattr(snapshot, "raw_data") and isinstance(snapshot.raw_data, dict):
        game_raw = snapshot.raw_data.get("game") or snapshot.raw_data
        if isinstance(game_raw, dict):
            sport_prefix = sport_prefix or (game_raw.get("sport_prefix") or game_raw.get("sport") or "").upper()
            away = away or game_raw.get("away_team", "")
            home = home or game_raw.get("home_team", "")

    if snapshot:
        instruction = f"Live In-Play: {snapshot.selection_text}" if getattr(snapshot, "selection_text", None) else (
            f"Live In-Play: {away} @ {home}" if away and home else f"Live In-Play: Game #{sports_data_id}"
        )
        analysis_url = f"{base_url}/betsy/analysis/{snapshot.pk}/"
    else:
        instruction = f"Live In-Play: {away} @ {home}" if away and home else f"Live In-Play: Game #{sports_data_id}"
        analysis_url = f"{base_url}/betsy/games/{sports_data_id}/" if sports_data_id else base_url

    provider_name = live_obj.provider_label or live_obj.get_provider_display() or live_obj.provider
    clean_text = extract_clean_response(live_obj.analysis_text or "")
    score = score_from_text(clean_text)
    score_str = f"{score:.1f}/10" if score is not None else ""

    head_parts = ["⚡ LIVE IN-PLAY ANALYSIS:"]
    if sport_prefix:
        head_parts.append(sport_prefix)
    head_parts.append(instruction)

    msg_parts = [
        " ".join(head_parts).strip(),
        f"threshold: Triggered by {username} ({provider_name})",
    ]
    if live_obj.live_score:
        msg_parts.append(f"live_score: {live_obj.live_score}")
    if comments and str(comments).strip():
        msg_parts.append(f"comments: {str(comments).strip()}")
    if away and home:
        msg_parts.append(f"matchup: {away} @ {home}")
    if score_str:
        msg_parts.append(f"ai_score: {score_str}")
    if clean_text:
        msg_parts.append(f"ai_summary: {clean_text}")
    if analysis_url:
        msg_parts.append(f"url: {analysis_url}")
    if away and home:
        try:
            from update_live_scores import resolve_bovada_matchup
            bov_info = resolve_bovada_matchup(sport_prefix, home, away)
            bov_url = (bov_info or {}).get("bovada_url") or ""
            if bov_url:
                msg_parts.append(f"bovada_url: {bov_url}")
        except Exception:
            pass

    return "\n".join(msg_parts)


def post_live_analysis_to_slack(live_obj, username="user", comments=None, channel="betsy-live", base_url="https://betsy.gpt-bet.com"):
    """
    Posts a live in-play analysis card to Slack (defaulting to #betsy-live)
    using post_slack.py with Slack Block Kit formatting.
    """
    message = build_live_in_play_alert_message(
        live_obj, username=username, comments=comments, base_url=base_url
    )
    script_path = REPO_DIR / "post_slack.py"
    cmd = [sys.executable, str(script_path), message, channel, "--alert"]
    res = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO_DIR)
    if res.returncode != 0:
        raise RuntimeError(f"post_slack failed (code {res.returncode}): {res.stderr or res.stdout}")
    return {"ok": True, "channel": channel, "output": res.stdout}


def continue_handicap_conversation(
    snapshot,
    user_message: str,
    providers=None,
    live_analysis_id=None,
) -> dict:
    """
    Continues a conversation on a GameAnalysisSnapshot with any selected model
    (`gemini`, `openai`, `claude`, `gpt_oss`) or all models at once (`all`),
    using splits-free fundamental/situational context.
    """
    from datetime import datetime
    from .views import _run_followup_model_reply

    if isinstance(providers, str):
        p_norm = providers.strip().lower()
        selected_providers = ["gemini", "openai", "claude", "gpt_oss"] if p_norm in ("all", "") else [p_norm]
    elif isinstance(providers, (list, tuple)):
        if any(str(x).strip().lower() == "all" for x in providers):
            selected_providers = ["gemini", "openai", "claude", "gpt_oss"]
        else:
            selected_providers = [str(x).strip().lower() for x in providers if str(x).strip()]
    else:
        selected_providers = ["gemini", "openai", "claude", "gpt_oss"]

    payloads = provider_payloads(snapshot)
    game_raw = (snapshot.raw_data or {}).get("database") or fetch_game_context(snapshot.sports_data_id) or {}
    away = game_raw.get("away_team") or "Away"
    home = game_raw.get("home_team") or "Home"
    sport = game_raw.get("sport") or ""
    game_info = (
        f"Matchup: {away} @ {home} (Date: {game_raw.get('date')}, Status: {game_raw.get('status')}, "
        f"Score: {game_raw.get('away_score')}-{game_raw.get('home_score')}). "
        f"Spread: {game_raw.get('line_spread_dk')}, Total: {game_raw.get('line_total_dk')}, ML: {game_raw.get('line_moneyline_dk')}."
    )

    model_labels = {
        "gemini": "Gemini 4 Neon",
        "openai": "OpenAI GPT-5.4",
        "claude": "Claude Opus",
        "gpt_oss": "GPT-OSS 120B",
    }

    if len(selected_providers) > 1:
        active = [
            k for k in selected_providers
            if k in model_labels and (
                (payloads.get(k) or {}).get("score") is not None
                or bool((payloads.get(k) or {}).get("analysis_text"))
            )
        ]
        target_keys = active if active else ["gemini", "openai"]
    else:
        target_keys = [k for k in selected_providers if k in model_labels] or ["gemini"]

    history = list(getattr(snapshot, "discussion_history", None) or [])
    prior_turns_text = "\n".join(
        f"{turn.get('author', turn.get('role', 'user')).upper()}: {turn.get('text', '')}"
        for turn in history[-8:]
    )
    now_label = datetime.now().strftime("%b %d, %I:%M %p")
    history.append({
        "role": "user",
        "author": "You",
        "text": user_message,
        "created_at": now_label,
    })

    replies = []
    for m_key in target_keys:
        p_card = payloads.get(m_key) or {}
        m_label = model_labels[m_key]
        m_score = p_card.get("score")
        m_text = p_card.get("analysis_text") or snapshot.ai_summary or ""
        reply_text = _run_followup_model_reply(
            provider_key=m_key,
            model_label=m_label,
            model_score=m_score,
            model_initial_text=m_text,
            pick_text=snapshot.selection_text or f"{away} @ {home} ({snapshot.market} {snapshot.pick})",
            expert_name="Board Selection",
            sport=sport,
            game_info=game_info,
            prior_turns_text=prior_turns_text,
            user_msg=user_message,
        )
        replies.append(reply_text)
        history.append({
            "role": m_key,
            "author": m_label,
            "text": reply_text,
            "created_at": now_label,
        })

    snapshot.discussion_history = history[-40:]
    try:
        snapshot.save(update_fields=["discussion_history"])
    except Exception:
        pass

    return {
        "reply": "\n\n".join(replies),
        "history": snapshot.discussion_history,
        "discussion_history": snapshot.discussion_history,
    }



