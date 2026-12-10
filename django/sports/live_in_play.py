#!/usr/bin/env python3
"""
Live In-Play Analysis Orchestration module for Betsy.
Handles refreshing live scores via Pikkit/stats APIs, compiling pregame
splits + AI summaries + pregame health grades into customized in-play prompts,
and executing the chosen AI model (Deep Think, Gemini 3.8, GPT Sol 5.6, Claude Fable, Grok 4.6, GPT-OSS).
"""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys

from django.conf import settings
from django.utils import timezone as dj_timezone
import psycopg2

logger = logging.getLogger(__name__)

REPO_DIR = Path(settings.BASE_DIR).resolve().parent

MODEL_PROVIDERS = {
    "claude_fable": {
        "label": "Claude Fable 5.1",
        "directory": "claude",
        "script": "claude-fable.sh",
        "timeout": 1200,
    },
    "gemini_38": {
        "label": "Gemini 3.8",
        "directory": "gemini",
        "script": "gemini3-free.sh",
        "timeout": 900,
    },
    "gemini_4": {
        "label": "Gemini 4 (AGY)",
        "directory": "gemini",
        "script": "gemini4-free.sh",
        "timeout": 900,
    },
    "gpt_sol_56": {
        "label": "GPT Sol 5.6",
        "directory": "openai",
        "script": "openai-business.sh",
        "timeout": 900,
    },
    "grok_46": {
        "label": "Grok 4.7",
        "directory": "grok",
        "script": "grok-4.5.sh",
        "timeout": 1200,
    },
    "gpt_oss_120b": {
        "label": "GPT-OSS 120B",
        "directory": "gpt-oss",
        "script": "gpt-oss-120b.sh",
        "timeout": 900,
    },
    "deep_think": {
        "label": "Gemini Deep Think",
        "directory": "gemini",
        "script": "gemini3-free.sh",
        "timeout": 900,
    },
}


def refresh_live_game_score(sports_data_id):
    """
    Refreshes the live score for a given sports_data_id by executing
    pikkit_refresh_event.py and querying sports.data for current status,
    scores, and health grades.
    """
    try:
        if str(REPO_DIR) not in sys.path:
            sys.path.insert(0, str(REPO_DIR))
        from pikkit_lock import is_pikkit_busy
        busy, meta = is_pikkit_busy()
    except Exception:
        busy, meta = False, {}

    refresh_script = REPO_DIR / "pikkit_refresh_event.py"
    if refresh_script.exists():
        if busy:
            logger.info(
                f"[live_in_play] Pikkit is currently locked by PID {meta.get('pid', 'unknown')} "
                f"({meta.get('caller', 'unknown')}). Skipping live subprocess refresh and using DB state."
            )
        else:
            try:
                subprocess.run(
                    [sys.executable, str(refresh_script), "--sports_data_id", str(sports_data_id), "--timeout", "6", "--delay", "10"],
                    cwd=REPO_DIR,
                    timeout=20,
                    capture_output=True,
                    check=False,
                )
            except Exception as exc:
                logger.warning(f"[live_in_play] pikkit_refresh_event warning for {sports_data_id}: {exc}")

    # Query current state from database using Django connection
    from django.db import connection
    from sports.board import attach_health_grades
    row_data = {}
    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT id, sport, away_team, home_team, date, is_final, is_overtime,
                       away_score, home_score, status, away_reg_score, home_reg_score
                FROM sports.data
                WHERE id = %s
                """,
                (sports_data_id,),
            )
            res = cur.fetchone()
            if res:
                cols = [
                    "id", "sport", "away_team", "home_team", "date", "is_final", "is_overtime",
                    "away_score", "home_score", "status", "away_reg_score", "home_reg_score"
                ]
                row_data = dict(zip(cols, res))
                attach_health_grades([row_data])
    except Exception as exc:
        logger.error(f"[live_in_play] Error reading sports.data for {sports_data_id}: {exc}")

    away_team = row_data.get("away_team") or "Away"
    home_team = row_data.get("home_team") or "Home"
    away_score = row_data.get("away_score")
    home_score = row_data.get("home_score")
    status = row_data.get("status") or ""
    sport = (row_data.get("sport") or "").upper()

    score_display = ""
    if away_score is not None and home_score is not None:
        if "TEN" in sport and row_data.get("away_reg_score") is not None and row_data.get("home_reg_score") is not None:
            score_display = f"{away_team} {away_score}g ({row_data['away_reg_score']}s) - {home_team} {home_score}g ({row_data['home_reg_score']}s)"
        else:
            score_display = f"{away_team} {away_score} - {home_team} {home_score}"
        if status:
            score_display += f" ({status})"
    elif status:
        score_display = f"{away_team} vs {home_team} ({status})"
    else:
        score_display = f"{away_team} vs {home_team} (Pre-game / Live)"

    # Format pregame health grades
    health_text = ""
    away_health = row_data.get("away_health_score")
    home_health = row_data.get("home_health_score")
    gap_delta = row_data.get("health_gap_delta")
    gap_label = row_data.get("health_gap_label")

    if away_health or home_health:
        health_parts = []
        if away_health:
            health_parts.append(f"{away_team} Health: {away_health}")
        if home_health:
            health_parts.append(f"{home_team} Health: {home_health}")
        if gap_delta or gap_label:
            gap_str = f"Gap: {gap_delta or ''} ({gap_label or ''})".strip()
            health_parts.append(gap_str)
        health_text = ", ".join(health_parts)

    return {
        "sports_data_id": sports_data_id,
        "away_team": away_team,
        "home_team": home_team,
        "sport": sport,
        "away_score": away_score,
        "home_score": home_score,
        "status": status,
        "live_score_str": score_display,
        "health_grades_text": health_text,
        "raw_row": row_data,
    }


def build_in_play_prompt(game_data, snapshot=None):
    """
    Builds the comprehensive live in-play handicapping prompt incorporating:
    - Live score and game status
    - Pregame health grades (if available)
    - User's specific in-play valuation guidelines (momentum, deficits, bullpen/pitch counts, value/ROI)
    - Pregame AI handicap summaries (5-model synthesis, super grok/fable, core 3)
    - Pregame betting splits & sharp consensus gaps
    """
    away_team = game_data.get("away_team", "Away")
    home_team = game_data.get("home_team", "Home")
    live_score_str = game_data.get("live_score_str", "")
    health_grades_text = game_data.get("health_grades_text", "")

    # Live score sentence
    score_line = f"This game is currently {live_score_str}."

    # Pregame Health Grades sentence
    health_context = ""
    if health_grades_text:
        health_context = f"\n\n[PREGAME INJURY / HEALTH CONTEXT]:\n{health_grades_text}"

    # Pregame AI summaries context
    ai_summaries_section = ""
    splits_section = ""
    if snapshot:
        summaries = []
        if getattr(snapshot, "full_summary_text", None):
            summaries.append(f"### Full 5-Model Synthesis:\n{snapshot.full_summary_text.strip()}")
        if getattr(snapshot, "super_grok_fable_summary_text", None):
            summaries.append(f"### Super Grok / Fable Summary:\n{snapshot.super_grok_fable_summary_text.strip()}")
        if getattr(snapshot, "ai_summary", None):
            summaries.append(f"### Core AI Consensus Summary:\n{snapshot.ai_summary.strip()}")
        elif getattr(snapshot, "prediction_summary_text", None):
            summaries.append(f"### Core AI Consensus Summary:\n{snapshot.prediction_summary_text.strip()}")

        # Individual model predictions if available
        attempts = []
        try:
            for att in snapshot.attempts.filter(status="complete"):
                if att.prediction_text:
                    attempts.append(f"- **{att.get_provider_display()}** (Score: {att.confidence_score or 'N/A'}): {att.prediction_text[:300]}...")
        except Exception:
            pass
        if attempts:
            summaries.append("### Individual Model Handicaps:\n" + "\n".join(attempts))

        if summaries:
            ai_summaries_section = "\n\n[PREGAME AI HANDICAPS & SUMMARIES CONTEXT]:\n" + "\n\n".join(summaries)

        splits = getattr(snapshot, "context_markdown", None) or getattr(snapshot, "splits_markdown", None)
        if splits and splits.strip():
            splits_section = f"\n\n[PREGAME BETTING SPLITS & CONSENSUS GAPS]:\n{splits.strip()}"

    # User's core in-play handicapping instructions verbatim
    instructions = (
        f"{score_line}{health_context}\n\n"
        "Analyze the current game flow and most up to date information about weather, injuries, sentiment pre-game to handicap the rest of the game and evaluate if there are any LIVE bets that could have high expected VALUE/ROI based on the odds pregame and the current situation in the game and potential past history of said player or team of coming back from deficits in the past or vice versa ability to avoid letting the other side get back into the game with a lead or have a high propensity to play more conservatively and possibly conserve energy when they have a lead.\n\n"
        "Evaluate any pre-game handicap that is playing out. For example, a starting pitcher playing well but has 80 pitches so may be pulled soon and bullpen is taxed so the opposite side could be a good value or the OVER. The opposite could be also true if bullpen is better than the starter so UNDER or under TT of the opponent is a good value bet.\n\n"
        "Weigh heavily getting a good value line for a game that it already was strongly leaning toward pre-game based on the AI score/handicap text and the consensus sharp gaps provided below."
        f"{ai_summaries_section}"
        f"{splits_section}\n\n"
        "Provide a clear, actionable in-play recommendation with:\n"
        "1. Current Game Dynamic & Rest-of-Game Projection\n"
        "2. Best In-Play Value/ROI Bets (Live Spread, Live Total, Live Moneyline, or In-Play Props)\n"
        "3. Expected Value Justification (how pregame leans align with the live game situation)\n"
        "4. Key Risks & In-Play Momentum Flags"
    )

    return instructions.strip()


def run_live_in_play_analysis(live_analysis_id):
    """
    Background worker that runs live in-play analysis for a given LiveInPlayAnalysis record ID.
    Updates status through running -> complete or failed.
    """
    from sports.models import LiveInPlayAnalysis

    try:
        live_obj = LiveInPlayAnalysis.objects.get(id=live_analysis_id)
    except LiveInPlayAnalysis.DoesNotExist:
        logger.error(f"[live_in_play] LiveInPlayAnalysis {live_analysis_id} not found.")
        return

    try:
        live_obj.status = LiveInPlayAnalysis.STATUS_RUNNING
        live_obj.save(update_fields=["status", "updated_at"])

        # 1. Refresh live score
        game_data = refresh_live_game_score(live_obj.sports_data_id)
        live_obj.live_score = game_data.get("live_score_str", "")
        live_obj.away_score = game_data.get("away_score")
        live_obj.home_score = game_data.get("home_score")
        live_obj.save(update_fields=["live_score", "away_score", "home_score", "updated_at"])

        # 2. Build in-play prompt
        snapshot = live_obj.snapshot
        prompt = build_in_play_prompt(game_data, snapshot)

        # 3. Execute chosen model
        provider = live_obj.provider
        analysis_text = ""
        chat_url = ""

        if provider == LiveInPlayAnalysis.PROVIDER_DEEP_THINK:
            analysis_text, chat_url = _execute_deep_think(live_obj, prompt, game_data=game_data)
        else:
            analysis_text = _execute_cli_model(provider, prompt, game_data=game_data)

        if not analysis_text:
            raise ValueError(f"No analysis text returned from {provider}.")

        if not LiveInPlayAnalysis.objects.filter(id=live_analysis_id).exists():
            logger.info(f"[live_in_play] Analysis {live_analysis_id} was removed; skipping save.")
            return

        live_obj.analysis_text = analysis_text
        live_obj.chat_url = chat_url
        live_obj.status = LiveInPlayAnalysis.STATUS_COMPLETE
        live_obj.completed_at = dj_timezone.now()
        live_obj.save(update_fields=["analysis_text", "chat_url", "status", "completed_at", "updated_at"])
        logger.info(f"[live_in_play] Completed {provider} analysis for ID {live_analysis_id}")

    except Exception as exc:
        logger.exception(f"[live_in_play] Error running analysis {live_analysis_id}: {exc}")
        if LiveInPlayAnalysis.objects.filter(id=live_analysis_id).exists():
            live_obj.status = LiveInPlayAnalysis.STATUS_FAILED
            live_obj.error_message = str(exc)
            try:
                live_obj.save(update_fields=["status", "error_message", "updated_at"])
            except Exception:
                pass


def extract_clean_response(text, prompt=None):
    """
    Extracts purely the AI analysis response, stripping any:
    - Prepended banner headers: *== <Model>: ... ===*
    - Echoed prompt content at the start of the output
    """
    if not text:
        return ""
    cleaned = str(text).strip()

    # 1. Strip leading *== ... ===* banner if present (can be single or multi-line)
    m = re.match(r"^\*==[\s\S]*?===\*\s*", cleaned)
    if m:
        cleaned = cleaned[m.end():].strip()

    # 2. If prompt was echoed at the beginning of the text, strip it
    if prompt:
        p_clean = str(prompt).strip()
        if cleaned.startswith(p_clean):
            cleaned = cleaned[len(p_clean):].strip()

        # Check if prompt instruction markers appear at the beginning and strip up to that point
        markers = [
            "4. Key Risks & In-Play Momentum Flags",
            "Key Risks & In-Play Momentum Flags",
            "4. Key Risks",
        ]
        for marker in markers:
            if marker in cleaned:
                idx = cleaned.find(marker)
                tail = cleaned[idx + len(marker):].strip()
                tail = re.sub(r"^[=:\*\s]+", "", tail).strip()
                if len(tail) > 40:
                    cleaned = tail
                    break

    # 3. Clean up any remaining leading banner artifacts like "*== " or trailing "===*"
    cleaned = re.sub(r"^\*==[^\n]*\n+", "", cleaned).strip()

    return cleaned


def _execute_cli_model(provider, prompt, game_data=None):
    """
    Executes one of the standard CLI/script AI providers (Gemini 3.7, GPT Sol 5.6, Claude Fable, Grok 4.6, GPT-OSS).
    Ensures:
    - SKIP_SLACK=1 is set so output is never automatically posted to Slack.
    - CUSTOM_PROMPT=prompt is passed in the environment.
    - $1 is passed as a short descriptive game label (not the multi-thousand char prompt).
    - answer_approval.html is preferred over approval.md to avoid banner header pollution.
    - extract_clean_response() isolates purely the model's generated handicap.
    """
    provider_info = MODEL_PROVIDERS.get(provider)
    if not provider_info:
        raise ValueError(f"Unknown provider: {provider}")

    provider_dir = REPO_DIR / provider_info["directory"]
    script_path = provider_dir / provider_info["script"]

    # Short label for $1 so script banner does not paste the full prompt
    away = (game_data or {}).get("away_team", "Away")
    home = (game_data or {}).get("home_team", "Home")
    sports_data_id = str((game_data or {}).get("sports_data_id", ""))
    game_label = f"{away} @ {home} (Live In-Play)"

    # Clean up any leftover outputs from prior runs
    approval_file = provider_dir / "approval.md"
    answer_file = provider_dir / "answer_approval.html"
    for f in (approval_file, answer_file):
        try:
            if f.exists():
                f.unlink()
        except Exception:
            pass

    # Write prompt to a temporary file in provider dir as well
    prompt_file = provider_dir / f"live_prompt_{os.getpid()}.md"
    try:
        prompt_file.write_text(prompt, encoding="utf-8")
        timeout = provider_info.get("timeout", 900)

        from venv_python import ensure_venv_env
        from .analysis import is_grok_disabled
        if provider == "grok_46" and is_grok_disabled():
            return {
                "ok": False,
                "status": "failed",
                "error": "Grok is paused (set ENABLE_GROK=1 to re-enable).",
            }

        cmd = [str(script_path), game_label, sports_data_id, ""]
        env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
        # CRITICAL: Do not post automatically to Slack on live in-play background runs
        env["SKIP_SLACK"] = "1"
        env["CUSTOM_PROMPT"] = prompt

        # Provider specific flags / model overrides
        if provider == "gemini_38":
            env["AGY_MODEL"] = "gemini-3.8-flash"
            env["AGY_EFFORT"] = "high"
        elif provider == "gpt_sol_56":
            env["OPENAI_MODEL"] = "gpt-5.6-sol"
        elif provider == "claude_fable":
            env["CLAUDE_MODEL"] = "claude-fable-5"
        elif provider == "grok_46":
            env["GROK_MODEL"] = "grok-4.7"

        proc = subprocess.run(
            cmd,
            cwd=provider_dir,
            env=env,
            timeout=timeout,
            capture_output=True,
            text=True,
            check=False,
        )

        output = proc.stdout or proc.stderr or ""

        # Prefer answer_approval.html (pure model output without perl-prepended header)
        raw_text = ""
        if answer_file.exists() and answer_file.stat().st_size > 50:
            try:
                candidate = answer_file.read_text(encoding="utf-8", errors="replace").strip()
                if candidate:
                    raw_text = candidate
            except Exception:
                pass

        if not raw_text and approval_file.exists() and approval_file.stat().st_size > 50:
            try:
                candidate = approval_file.read_text(encoding="utf-8", errors="replace").strip()
                if candidate:
                    raw_text = candidate
            except Exception:
                pass

        if not raw_text:
            if proc.returncode != 0 and not output.strip():
                raise RuntimeError(f"Process {script_path} failed with return code {proc.returncode}")
            raw_text = output.strip()

        clean_text = extract_clean_response(raw_text, prompt=prompt)
        return clean_text or "Analysis complete."

    finally:
        if prompt_file.exists():
            try:
                prompt_file.unlink()
            except Exception:
                pass


def _execute_deep_think(live_obj, prompt, game_data=None):
    """
    Executes Gemini Deep Think workflow via ProfileWorker if available,
    falling back to gemini3-free.sh with deep think prompt.
    """
    try:
        from sports.second_half_deep_think import connect_profiles
        profiles = connect_profiles()
        available_worker = None
        for p in profiles:
            if p.available:
                available_worker = p
                break

        if available_worker:
            handle, baseline, chat_url = available_worker.submit(prompt)
            # Poll for completion up to 300 seconds in background
            import time
            t0 = time.time()
            text = None
            try:
                while time.time() - t0 < 300:
                    time.sleep(10)
                    text, poll_url = available_worker.poll(handle, baseline)
                    if poll_url:
                        chat_url = poll_url
                    if text:
                        clean_text = extract_clean_response(text, prompt=prompt)
                        return clean_text, chat_url
                if not text:
                    return "Deep Think analysis initiated in browser profile. Generating response...", chat_url
            finally:
                if text:
                    available_worker.release(handle)
    except Exception as dt_exc:
        logger.warning(f"[live_in_play] ProfileWorker Deep Think fallback due to: {dt_exc}")

    # Fallback to gemini3-free.sh
    output = _execute_cli_model("gemini_38", f"[GEMINI DEEP THINK IN-PLAY ANALYSIS]\n\n{prompt}", game_data=game_data)
    clean_text = extract_clean_response(output, prompt=prompt)
    return clean_text, ""
