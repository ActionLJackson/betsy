#!/usr/bin/env python3
"""Run split refresh, compact context generation, and all model scorers for one pick."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

import psycopg2

from splits_helper import find_game_in_db, generate_game_splits_context
from fundamental_knn_helper import generate_game_fundamental_knn_context
from venv_python import ensure_venv_env, is_allm_paused, resolve_venv_python
from pikkit_props_store import (
    compute_50_50_prop_score,
    ensure_pikkit_prop_table,
    ensure_temp_picks_prop_columns,
    parse_pick_text_prop_details,
    refresh_pikkit_props_for_games,
    sync_pikkit_props_to_temp_picks,
)


REPO_DIR = Path(__file__).resolve().parent
DB_DSN = (
    os.environ.get("SPORTS_DB_DSN")
    or f"dbname='sports' user='postgres' host='{os.environ.get('PGHOST', 'localhost')}' port='{os.environ.get('PGPORT', '5432')}'"
)
PICK_AI_ADVISORY_CLASS_ID = 774100
PROVIDERS = (
    ("openai", "openai-business-v2.sh", "OPENAI_ANALYSIS_TIMEOUT", 900),
    ("gemini", "gemini3-free-v2.sh", "GEMINI_ANALYSIS_TIMEOUT", 1800),
    ("gpt_oss", "gpt-oss-120b-v2.sh", "GPT_OSS_ANALYSIS_TIMEOUT", 1800),
    ("claude", "claude-agy-v2.sh", "CLAUDE_ANALYSIS_TIMEOUT", 1800),
)
LEGACY_PROVIDERS = (
    ("openai", "openai-business.sh", "OPENAI_ANALYSIS_TIMEOUT", 900),
    ("gemini", "gemini3-free.sh", "GEMINI_ANALYSIS_TIMEOUT", 1800),
    ("gpt_oss", "gpt-oss-120b.sh", "GPT_OSS_ANALYSIS_TIMEOUT", 1800),
    ("claude", "claude-agy.sh", "CLAUDE_ANALYSIS_TIMEOUT", 1800),
)

PROVIDER_LABELS = {
    "openai": "OpenAI",
    "gemini": "Gemini",
    "gpt_oss": "GPT-OSS 120B",
    "claude": "Claude Opus 5.5",
    "grok": "Grok 4.7",
    "kimi": "Kimi",
}

AGY_LOCK_PATH = REPO_DIR / ".agy_cli.lock"
AGY_THREAD_LOCK = threading.Lock()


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


def env_timeout(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def get_pikkit_sport_code(sport):
    return {
        "MLB": "mlb",
        "NBA": "nba",
        "NFL": "nfl",
        "CFB": "ncaaf",
        "CBB": "ncaam",
        "NHL": "nhl",
        "TEN": "tennis",
        "UFC": "ufc",
        "SOC": "soccer",
        "CBA": "ncaabaseball",
    }.get(sport.upper()[:3], "mlb")


def heuristic_is_prop(pick_text):
    text = pick_text.lower()
    if "*bolt*" in text or "*jolt*" in text or "[dk " in text:
        return True
    parsed = parse_pick_text_prop_details(pick_text or "")
    if parsed.get("is_player_prop"):
        return True
    prop_markers = (
        "total bases", "hits", "h+r+rbi", "rebounds", "assists", "player points",
        "passing yards", "rushing yards", "receiving yards", "touchdowns", "strikeouts",
        "shots on goal", "to record", "first basket", "anytime scorer", "player prop",
    )
    game_markers = ("money line", "moneyline", "spread", "run line", "runline", "game total")
    if any(marker in text for marker in prop_markers):
        return True
    if any(marker in text for marker in game_markers):
        return False
    if re.search(r'\b(over|under)\s*\(\d+(?:\.\d+)?\)', text):
        return False
    return "[" in pick_text and "]" in pick_text and (" over " in f" {text} " or " under " in f" {text} ")


def classify_bet_type(pick_text):
    prompt = (
        "Classify this sports bet as either a player prop or a standard game side/total. "
        "Return only JSON in the form {\"type\": \"prop\"} or "
        "{\"type\": \"side_total\"}.\nPick: " + pick_text
    )
    # 1. Optional AnythingLLM (allm) local API — paused by default (security hold) unless ALLOW_ALLM=1
    if not is_allm_paused():
        try:
            from openai import OpenAI
            allm_host = os.environ.get("ALLM_HOST", "http://localhost:3001")
            allm_key = os.environ.get("ALLM_API_KEY", "ZH09DE4-V8CM8CX-MPXBFCY-HZQSJE1")
            client = OpenAI(base_url=f"{allm_host}/api/v1/openai", api_key=allm_key)
            resp = client.chat.completions.create(
                model="my-workspace",
                messages=[{"role": "user", "content": prompt}],
                timeout=5,
            )
            if resp.choices and resp.choices[0].message.content:
                txt = resp.choices[0].message.content.strip()
                txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt)
                return json.loads(txt).get("type") == "prop"
        except Exception:
            pass

    # 2. Vertex AI Gemini fallback
    try:
        import google.auth
        import vertexai
        from vertexai.generative_models import GenerativeModel
        credentials, adc_project = google.auth.default(
            scopes=["https://www.googleapis.com/auth/cloud-platform"]
        )
        project = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT") or adc_project
        location = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
        vertexai.init(project=project, location=location, credentials=credentials)
        response_text = GenerativeModel("gemini-2.5-flash").generate_content(prompt).text.strip()
        response_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", response_text)
        return json.loads(response_text).get("type") == "prop"
    except Exception as exc:
        print(f"LLM classification failed; using heuristic: {exc}")
        return heuristic_is_prop(pick_text)


def run_command(command, timeout=None):
    print("Running:", " ".join(command))
    try:
        return subprocess.run(command, cwd=REPO_DIR, env=ensure_venv_env(os.environ, repo_dir=REPO_DIR), timeout=timeout, check=False).returncode
    except subprocess.TimeoutExpired:
        print(f"Command timed out after {timeout}s: {' '.join(command)}")
        return 124


def refresh_betting_splits(sport, date_str):
    sport = sport.upper()[:3]
    py_bin = resolve_venv_python(REPO_DIR)
    if sport in {"MLB", "NBA", "NFL", "NHL", "CFB", "CBB"}:
        run_command([py_bin, "monitor_dk_all.py", "print"], timeout=180)
    elif sport == "TEN":
        run_command([py_bin, "monitor_dk_tennis.py", "print"], timeout=180)
    else:
        run_command([py_bin, "monitor_dk_other.py", "print"], timeout=600)

    # pikkit_sport = get_pikkit_sport_code(sport)
    # run_command([
    #     py_bin, "pikkit_get_league.py", "--sport", pikkit_sport, "--today", "--import_db"
    # ], timeout=600)

    # MLB season is over — only scrape active in-season sports in SBD
    if sport in {"NBA", "NFL", "NHL", "CFB", "CBB"}:
        run_command([py_bin, "monitor_sbd_all.py"], timeout=120)

    if sport in {"MLB", "NBA", "NFL", "NHL", "CFB", "CBB"}:
        run_command([py_bin, "monitor_circa_all.py", "print"], timeout=180)

    print(f"Split refresh complete for {sport} on {date_str}.")


def score_from_file(path):
    if not path.is_file():
        return None, None
    content = path.read_text(encoding="utf-8", errors="replace").strip()
    if not content:
        return None, None
    score = None

    # 1. Match structured prediction score / rating lines (taking the last match from the end)
    explicit_matches = list(
        re.finditer(
            r"(?:prediction\s*(?:score|value)|confidence\s*score|confidence|score|rating)\s*:\s*(\d+(?:\.\d+)?)\s*(?:/\s*10)?",
            content,
            re.IGNORECASE,
        )
    )
    if explicit_matches:
        for m in reversed(explicit_matches):
            try:
                val = float(m.group(1))
                if 0.0 <= val <= 10.0:
                    score = round(val, 1)
                    break
            except ValueError:
                continue

    # 2. General X/10 pattern (search backwards from end)
    if score is None:
        general_matches = list(re.finditer(r"\b(\d+(?:\.\d+)?)\s*/\s*10\b", content))
        if general_matches:
            for m in reversed(general_matches):
                try:
                    val = float(m.group(1))
                    if 0.0 <= val <= 10.0:
                        score = round(val, 1)
                        break
                except ValueError:
                    continue

    # 3. Match "Prediction: stance"
    if score is None:
        pred_matches = list(
            re.finditer(
                r"Prediction:\s*(strong_agree|lean_agree|neutral|lean_disagree|strong_disagree)",
                content,
                re.IGNORECASE,
            )
        )
        if pred_matches:
            p = pred_matches[-1].group(1).lower()
            mapping = {
                "strong_agree": 8.5,
                "lean_agree": 6.5,
                "neutral": 5.0,
                "lean_disagree": 3.5,
                "strong_disagree": 1.5,
            }
            score = mapping.get(p)

    # 4. Keyword fallbacks
    if score is None:
        if "MAD_GOOD_BET" in content:
            score = 8.0
        elif "VERY_BAD_BET" in content:
            score = 2.0
        else:
            score = 5.0

    return score, content


def compute_prop_model_average(scores_dict):
    """
    Player prop AI weighting: 0.50 * OpenAI + 0.50 * Claude (eliminating GPT-OSS
    and heavy Gemini weighting on props). Falls back cleanly if only one is available.
    """
    oai = None
    cld = None
    try:
        if scores_dict.get("openai") is not None and float(scores_dict["openai"]) >= 0.0:
            oai = float(scores_dict["openai"])
    except (ValueError, TypeError):
        oai = None
    try:
        if scores_dict.get("claude") is not None and float(scores_dict["claude"]) >= 0.0:
            cld = float(scores_dict["claude"])
    except (ValueError, TypeError):
        cld = None

    if oai is not None and cld is not None:
        return round(0.50 * oai + 0.50 * cld, 2)
    if oai is not None:
        return round(oai, 2)
    if cld is not None:
        return round(cld, 2)

    try:
        if scores_dict.get("gemini") is not None and float(scores_dict["gemini"]) >= 0.0:
            return round(float(scores_dict["gemini"]), 2)
    except (ValueError, TypeError):
        pass
    return None


def compute_three_model_average(scores_dict):
    """
    Averages OpenAI, Gemini, and GPT-OSS.
    - While GPT-OSS has a valid score, Grok is NEVER included in the average
      (if GPT-OSS returns 5.0, Claude is used as neutral fallback).
    - If GPT-OSS is missing/failed (EOL), Grok is used as GPT-OSS's replacement
      (falling back to Claude only if Grok is also unavailable).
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
        # GPT-OSS stopped working / returned no score: substitute Grok first, then Claude
        grok_sc = scores_dict.get("grok")
        grok_used = False
        if grok_sc is not None:
            try:
                f_grok = float(grok_sc)
                if f_grok >= 0.0:
                    valid_scores.append(f_grok)
                    grok_used = True
            except (ValueError, TypeError):
                pass
        if not grok_used and scores_dict.get("claude") is not None:
            try:
                f_claude = float(scores_dict["claude"])
                if f_claude >= 0.0:
                    valid_scores.append(f_claude)
            except (ValueError, TypeError):
                pass

    return valid_scores


def clear_provider_outputs():
    for path in (
        REPO_DIR / "openai" / "approval.md",
        REPO_DIR / "gemini" / "approval.md",
        REPO_DIR / "claude" / "approval.md",
        REPO_DIR / "grok" / "approval.md",
        REPO_DIR / "gpt-oss" / "approval.md",
        REPO_DIR / "kimi" / "approval.md",
    ):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def run_provider(provider, script, timeout_env, default_timeout, pick, mid, message_id, context_file, skip_slack=False):
    provider_dir = REPO_DIR / provider
    command = ["bash", script, pick, str(mid), message_id, context_file]
    env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
    if skip_slack:
        env["SKIP_SLACK"] = "1"
    try:
        result = subprocess.run(
            command,
            cwd=provider_dir,
            env=env,
            timeout=env_timeout(timeout_env, default_timeout),
            check=False,
        )
        return result.returncode
    except subprocess.TimeoutExpired:
        print(f"{provider} analysis timed out.")
        return 124


def ensure_pick_columns(cursor):
    for statement in (
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS expert_name text",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS pick_text text",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prop boolean",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS sports_data_id integer",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_openai real",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_gemini real",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_claude real",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_gpt_oss real",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS gpt_oss_score real",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS average_score real",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS ai_summary text",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS slack_message_id double precision",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_openai_text text",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_gemini_text text",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_claude_text text",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_gpt_oss_text text",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS gpt_oss_text text",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS modified_at timestamptz DEFAULT CURRENT_TIMESTAMP",
    ):
        cursor.execute(statement)
    ensure_temp_picks_prop_columns(cursor)
    ensure_pikkit_prop_table(cursor)


def pick_mid(game_id, expert, pick):
    digest = hashlib.md5(f"{game_id}{expert}{pick}".encode("utf-8")).hexdigest()
    digits = "".join(character for character in digest if character.isdigit())[:7]
    return int(digits or str(int(digest[:7], 16))[:7])


def infer_sport(game_id, pick, explicit_sport):
    if explicit_sport:
        return explicit_sport.upper()[:3]
    searchable = f"{game_id} {pick}".upper()
    for code in ("CFB", "SOC", "TEN", "UFC", "NBA", "CBB", "NFL", "MLB", "NHL", "CBASE"):
        if code in searchable:
            return code[:3]
    return "MAJ"


def main():
    parser = argparse.ArgumentParser(description="Refresh and score one sports pick")
    parser.add_argument("--pick", required=True)
    parser.add_argument("--expert", default="Unknown Expert")
    parser.add_argument("--game-id", required=True)
    parser.add_argument("--mid", type=int, default=None, help="Explicit temp.picks mid if already known")
    parser.add_argument("--sports-data-id", type=int, default=None, help="Explicit sports.data id if already linked")
    parser.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    parser.add_argument("--sport")
    parser.add_argument("--force-refresh", action="store_true")
    parser.add_argument("--slack-message-id", default="")
    parser.add_argument("--skip-slack", action="store_true", help="Set SKIP_SLACK=1 on provider scripts")
    parser.add_argument("--overwrite-scores", action="store_true", help="Overwrite existing scores/summaries on mid")
    parser.add_argument("--providers", default="openai,gemini,gpt_oss", help="Comma-separated providers to run")
    parser.add_argument("--max-age", type=int, default=3600, help="Max data age in seconds before refreshing splits (default: 3600 = 1h)")
    parser.add_argument("--skip-models", action="store_true", help="Skip running model analysis and only refresh splits/context")
    parser.add_argument("--legacy-splits", action="store_true", help="Use legacy v1 market-splits prompt/context instead of v2 Fundamental+Blinded-KNN")
    args = parser.parse_args()

    sport = infer_sport(args.game_id, args.pick, args.sport)
    mid = args.mid if args.mid is not None else pick_mid(args.game_id, args.expert, args.pick)
    is_prop = classify_bet_type(args.pick)
    skip_slack = args.skip_slack or os.environ.get("SKIP_SLACK") in ("1", "true", "yes")

    try:
        conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
    except Exception as exc:
        print(f"Database connection failed: {exc}", file=sys.stderr)
        return 1

    context_file = ""
    advisory_locked_mid = None
    try:
        conn.autocommit = True
        cursor = conn.cursor()
        if not args.skip_models and not args.overwrite_scores:
            lock_mid = int(mid) & 0x7FFFFFFF
            cursor.execute(
                "SELECT pg_try_advisory_lock(%s::int, %s::int)",
                (PICK_AI_ADVISORY_CLASS_ID, lock_mid),
            )
            locked_row = cursor.fetchone()
            if not (locked_row and locked_row[0]):
                print(f"[run_pick_pipeline] mid={mid} is already locked by another AI worker; skipping duplicate run.")
                return 0
            advisory_locked_mid = lock_mid
        ensure_pick_columns(cursor)
        try:
            slack_message_id = float(args.slack_message_id) if args.slack_message_id else None
        except ValueError:
            print(f"Invalid --slack-message-id: {args.slack_message_id}", file=sys.stderr)
            return 2

        cursor.execute("SELECT pick_text, prop, sports_data_id FROM temp.picks WHERE mid = %s", (mid,))
        existing_pick = cursor.fetchone()
        if existing_pick and existing_pick[1] is True:
            is_prop = True
        if not existing_pick:
            cursor.execute(
                "INSERT INTO temp.picks (mid, vsingameid, expert_name, pick_text, prop, sports_data_id, slack_message_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (mid, args.game_id, args.expert, args.pick, is_prop, args.sports_data_id, slack_message_id),
            )
            linked_sd_id = args.sports_data_id
        else:
            linked_sd_id = args.sports_data_id or existing_pick[2]
            cursor.execute(
                """
                UPDATE temp.picks
                SET vsingameid=COALESCE(NULLIF(vsingameid, ''), %s),
                    expert_name=COALESCE(NULLIF(expert_name, ''), %s),
                    prop=COALESCE(%s, prop),
                    sports_data_id=COALESCE(%s, sports_data_id),
                    slack_message_id=COALESCE(%s, slack_message_id)
                WHERE mid=%s
                """,
                (args.game_id, args.expert, True if is_prop else None, linked_sd_id, slack_message_id, mid),
            )

        game = find_game_in_db(cursor, args.game_id, args.date, sport, args.pick, sports_data_id=linked_sd_id)
        if game and game.get("id") and not linked_sd_id:
            linked_sd_id = game["id"]
            cursor.execute("UPDATE temp.picks SET sports_data_id = %s WHERE mid = %s", (linked_sd_id, mid))

        should_refresh = args.force_refresh or not game
        if game and not args.force_refresh:
            cursor.execute("SELECT modified_at FROM sports.data WHERE id = %s", (game["id"],))
            row = cursor.fetchone()
            modified_at = row[0] if row else None
            if modified_at:
                now = datetime.now(modified_at.tzinfo)
                age_seconds = (now - modified_at).total_seconds()
                should_refresh = age_seconds >= args.max_age
                print(f"Matched sports.data row {game['id']}; age {age_seconds / 60:.1f} minutes.")

        if should_refresh and args.max_age < 864000:
            refresh_betting_splits(sport, args.date)

        if is_prop:
            try:
                if linked_sd_id:
                    refresh_pikkit_props_for_games(conn, [int(linked_sd_id)], sync_days=7)
                else:
                    sync_pikkit_props_to_temp_picks(conn, days=7)
            except Exception as prop_sync_exc:
                print(f"[run_pick_pipeline] Warning: sync_pikkit_props_to_temp_picks failed: {prop_sync_exc}")

        ctx_generator = generate_game_splits_context if args.legacy_splits else generate_game_fundamental_knn_context
        context_file = ctx_generator(
            cursor,
            args.game_id,
            args.date,
            sport,
            args.pick,
            context_id=mid,
            write_missing_context=True,
            sports_data_id=linked_sd_id,
        ) or "NO_DB_CONTEXT.md"

        if args.skip_models:
            print("Skipping model analysis as requested (--skip-models).")
            return 0

        clear_provider_outputs()
        return_codes = {}
        requested_provs = {p.strip().lower() for p in (args.providers or "").split(",") if p.strip()}
        if is_prop:
            # Eliminate GPT-OSS on player props and ensure OpenAI + Claude run for 0.50/0.50 prop composite
            requested_provs.discard("gpt_oss")
            if requested_provs:
                requested_provs.update({"openai", "claude"})
        provider_table = LEGACY_PROVIDERS if args.legacy_splits else PROVIDERS
        active_providers = [
            (p, s, t, d) for (p, s, t, d) in provider_table
            if (not requested_provs or p in requested_provs) and not (is_prop and p == "gpt_oss")
        ]

        def run_single_pipeline_provider(provider, script, timeout_env, default_timeout):
            provider_dir_name = "gpt-oss" if provider == "gpt_oss" else provider
            is_agy = provider in ("gemini", "gpt_oss", "claude")
            cli_lock = agy_execution_lock() if is_agy else nullcontext()
            with cli_lock:
                print(f"[run_pick_pipeline] Starting {provider} analysis ({script})...")
                code = run_provider(
                    provider_dir_name,
                    script,
                    timeout_env,
                    default_timeout,
                    args.pick,
                    mid,
                    args.slack_message_id,
                    context_file,
                    skip_slack=skip_slack,
                )
                return_codes[provider] = code
                print(f"[run_pick_pipeline] {provider} analysis completed with exit code {code}.")
                return provider, code

        # Run providers concurrently across different CLIs (codex in parallel with agy serialized)
        with ThreadPoolExecutor(max_workers=max(1, len(active_providers))) as executor:
            futures = [
                executor.submit(run_single_pipeline_provider, p, s, t, d)
                for (p, s, t, d) in active_providers
            ]
            for f in futures:
                f.result()

        scores = {}
        for p in ("openai", "gemini", "claude", "grok", "gpt_oss", "kimi"):
            p_dir = "gpt-oss" if p == "gpt_oss" else p
            scores[p] = score_from_file(REPO_DIR / p_dir / "approval.md")
            if scores[p][0] is not None:
                print(f"{p} score: {scores[p][0]}")

        # If GPT-OSS failed/EOL on a non-prop pick and Grok hasn't run yet, invoke Grok 4.7 ONLY when explicitly enabled
        oss_attempted = any(p == "gpt_oss" for (p, _, _, _) in active_providers)
        grok_disabled_flag = (
            (REPO_DIR / ".grok_disabled").is_file()
            or os.environ.get("DISABLE_GROK", "").strip().lower() in ("1", "true", "yes")
            or os.environ.get("ENABLE_GROK", "").strip().lower() not in ("1", "true", "yes")
        )
        if (
            not is_prop
            and oss_attempted
            and scores.get("gpt_oss", (None, None))[0] is None
            and scores.get("grok", (None, None))[0] is None
            and not grok_disabled_flag
        ):
            print("[run_pick_pipeline] GPT-OSS returned no score (unavailable/EOL); running Grok 4.7 as replacement...")
            run_single_pipeline_provider("grok", "grok-4.5.sh", "GROK_ANALYSIS_TIMEOUT", 1800)
            scores["grok"] = score_from_file(REPO_DIR / "grok" / "approval.md")
            if scores["grok"][0] is not None:
                print(f"grok (replacement) score: {scores['grok'][0]}")

        scores_dict = {p: scores[p][0] for p in scores if scores[p][0] is not None}
        cursor.execute("SELECT score_openai, score_claude, pk_prop_market_id FROM temp.picks WHERE mid = %s", (mid,))
        prev_sc_row = cursor.fetchone() or (None, None, None)
        merged_oai = scores_dict.get("openai") if scores_dict.get("openai") is not None else (None if args.overwrite_scores else prev_sc_row[0])
        merged_cld = scores_dict.get("claude") if scores_dict.get("claude") is not None else (None if args.overwrite_scores else prev_sc_row[1])
        score_50_50 = compute_50_50_prop_score(merged_oai, merged_cld)
        if is_prop:
            avg_score = score_50_50 if score_50_50 is not None else compute_prop_model_average(scores_dict)
            print(f"[run_pick_pipeline] Prop AI composite (0.50*OpenAI + 0.50*Claude): {avg_score}")
        else:
            valid_avg_scores = compute_three_model_average(scores_dict)
            avg_score = round(sum(valid_avg_scores) / len(valid_avg_scores), 2) if valid_avg_scores else None

        # Generate AI summary nuggets using gemini_summary.summarize_analyses
        ai_summary = None
        model_data_list = []
        summary_providers = ("openai", "gemini", "gpt_oss", "claude") if scores.get("gpt_oss", (None, None))[0] is not None else ("openai", "gemini", "grok", "claude")
        for p in summary_providers:
            sc, txt = scores.get(p, (None, None))
            if txt:
                model_data_list.append({
                    "provider": PROVIDER_LABELS.get(p, p),
                    "score": sc,
                    "text": txt,
                })
        if model_data_list:
            try:
                try:
                    from gemini.gemini_summary import summarize_analyses
                except ImportError:
                    sys.path.insert(0, str(REPO_DIR / "gemini"))
                    from gemini_summary import summarize_analyses
                ai_summary = summarize_analyses(args.pick, model_data_list, average_score=avg_score)
                if ai_summary:
                    print(f"[run_pick_pipeline] Generated AI summary nuggets ({len(ai_summary)} chars).")
            except Exception as sum_exc:
                print(f"[run_pick_pipeline] Warning: summarize_analyses failed: {sum_exc}")

        if args.overwrite_scores:
            cursor.execute(
                """
                UPDATE temp.picks
                SET score_openai=%s,
                    prediction_openai_text=%s,
                    score_gemini=%s,
                    prediction_gemini_text=%s,
                    score_claude=%s,
                    prediction_claude_text=%s,
                    score_grok=%s,
                    prediction_grok_text=%s,
                    score_gpt_oss=%s,
                    gpt_oss_score=%s,
                    prediction_gpt_oss_text=%s,
                    gpt_oss_text=%s,
                    average_score=%s,
                    score_50_50=%s,
                    ai_summary=COALESCE(%s, ai_summary),
                    modified_at=NOW()
                WHERE mid=%s
                """,
                (
                    scores.get("openai", (None, None))[0], scores.get("openai", (None, None))[1],
                    scores.get("gemini", (None, None))[0], scores.get("gemini", (None, None))[1],
                    scores.get("claude", (None, None))[0], scores.get("claude", (None, None))[1],
                    scores.get("grok", (None, None))[0], scores.get("grok", (None, None))[1],
                    scores.get("gpt_oss", (None, None))[0], scores.get("gpt_oss", (None, None))[0],
                    scores.get("gpt_oss", (None, None))[1], scores.get("gpt_oss", (None, None))[1],
                    avg_score,
                    score_50_50,
                    ai_summary,
                    mid,
                ),
            )
        else:
            cursor.execute(
                """
                UPDATE temp.picks
                SET score_openai=COALESCE(%s, score_openai),
                    prediction_openai_text=COALESCE(%s, prediction_openai_text),
                    score_gemini=COALESCE(%s, score_gemini),
                    prediction_gemini_text=COALESCE(%s, prediction_gemini_text),
                    score_claude=COALESCE(%s, score_claude),
                    prediction_claude_text=COALESCE(%s, prediction_claude_text),
                    score_grok=COALESCE(%s, score_grok),
                    prediction_grok_text=COALESCE(%s, prediction_grok_text),
                    score_gpt_oss=COALESCE(%s, score_gpt_oss),
                    gpt_oss_score=COALESCE(%s, gpt_oss_score),
                    prediction_gpt_oss_text=COALESCE(%s, prediction_gpt_oss_text),
                    gpt_oss_text=COALESCE(%s, gpt_oss_text),
                    average_score=COALESCE(%s, average_score),
                    score_50_50=COALESCE(%s, score_50_50),
                    ai_summary=COALESCE(%s, ai_summary),
                    modified_at=NOW()
                WHERE mid=%s
                """,
                (
                    scores.get("openai", (None, None))[0], scores.get("openai", (None, None))[1],
                    scores.get("gemini", (None, None))[0], scores.get("gemini", (None, None))[1],
                    scores.get("claude", (None, None))[0], scores.get("claude", (None, None))[1],
                    scores.get("grok", (None, None))[0], scores.get("grok", (None, None))[1],
                    scores.get("gpt_oss", (None, None))[0], scores.get("gpt_oss", (None, None))[0],
                    scores.get("gpt_oss", (None, None))[1], scores.get("gpt_oss", (None, None))[1],
                    avg_score,
                    score_50_50,
                    ai_summary,
                    mid,
                ),
            )
        if is_prop and prev_sc_row[2]:
            cursor.execute(
                """
                UPDATE sports.pikkit_prop_markets
                SET linked_mid = COALESCE(linked_mid, %s),
                    score_openai = COALESCE(%s, score_openai),
                    score_claude = COALESCE(%s, score_claude),
                    score_50_50 = COALESCE(%s, score_50_50)
                WHERE id = %s
                """,
                (mid, merged_oai, merged_cld, score_50_50, prev_sc_row[2]),
            )
        return 0 if any(code == 0 for code in return_codes.values()) else 1
    finally:
        if advisory_locked_mid is not None:
            try:
                with conn.cursor() as unlock_cur:
                    unlock_cur.execute(
                        "SELECT pg_advisory_unlock(%s::int, %s::int)",
                        (PICK_AI_ADVISORY_CLASS_ID, advisory_locked_mid),
                    )
            except Exception:
                pass
        conn.close()
        if context_file and context_file != "NO_DB_CONTEXT.md":
            try:
                (REPO_DIR / "todays_splits" / context_file).unlink()
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    sys.exit(main())
