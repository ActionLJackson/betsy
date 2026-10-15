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


REPO_DIR = Path(__file__).resolve().parent
DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"
PROVIDERS = (
    ("openai", "openai-business.sh", "OPENAI_ANALYSIS_TIMEOUT", 900),
    ("gemini", "gemini3-free.sh", "GEMINI_ANALYSIS_TIMEOUT", 1800),
    ("claude", "claude-agy.sh", "CLAUDE_ANALYSIS_TIMEOUT", 1800),
    ("grok", "grok-4.5.sh", "GROK_ANALYSIS_TIMEOUT", 1800),
    ("kimi", "kimi-3.sh", "KIMI_ANALYSIS_TIMEOUT", 1800),
)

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
    # 1. Try AnythingLLM (allm/agy) local API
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
        return subprocess.run(command, cwd=REPO_DIR, timeout=timeout, check=False).returncode
    except subprocess.TimeoutExpired:
        print(f"Command timed out after {timeout}s: {' '.join(command)}")
        return 124


def refresh_betting_splits(sport, date_str):
    sport = sport.upper()[:3]
    if sport in {"MLB", "NBA", "NFL", "NHL", "CFB", "CBB"}:
        run_command([sys.executable, "monitor_dk_all.py", "print"], timeout=180)
    elif sport == "TEN":
        run_command([sys.executable, "monitor_dk_tennis.py", "print"], timeout=180)
    else:
        run_command([sys.executable, "monitor_dk_other.py", "print"], timeout=600)

    # pikkit_sport = get_pikkit_sport_code(sport)
    # run_command([
    #     sys.executable, "pikkit_get_league.py", "--sport", pikkit_sport, "--today", "--import_db"
    # ], timeout=600)

    if sport == "MLB":
        run_command([sys.executable, "monitor_sbd_all.py"], timeout=120)

    if sport in {"MLB", "NBA", "NFL", "NHL", "CFB", "CBB"}:
        run_command([sys.executable, "monitor_circa_all.py", "print"], timeout=180)

    print(f"Split refresh complete for {sport} on {date_str}.")


def score_from_file(path):
    if not path.is_file():
        return None, None
    content = path.read_text(encoding="utf-8", errors="replace").strip()
    score = None
    
    # 1. Match confidence_score / score / rating label explicitly
    m = re.search(r'(?:confidence_score|confidence|score|rating):\s*([0-9]+(?:\.[0-9]+)?)', content, re.IGNORECASE)
    if m:
        try:
            val = float(m.group(1))
            if 0 <= val <= 10:
                score = val
        except ValueError:
            pass

    # 2. Match X/10 ratio format bounded between 0 and 10
    if score is None:
        m2 = re.search(r'\b([0-9]+(?:\.[0-9]+)?)\s*/\s*10\b', content)
        if m2:
            try:
                val = float(m2.group(1))
                if 0 <= val <= 10:
                    score = val
            except ValueError:
                pass

    # 3. Keyword fallbacks
    if score is None:
        if "MAD_GOOD_BET" in content:
            score = 8.0
        elif "VERY_BAD_BET" in content:
            score = 2.0
        else:
            score = 5.0

    return score, content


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


def run_provider(provider, script, timeout_env, default_timeout, pick, mid, message_id, context_file):
    provider_dir = REPO_DIR / provider
    command = ["bash", script, pick, str(mid), message_id, context_file]
    try:
        result = subprocess.run(
            command,
            cwd=provider_dir,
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
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_openai real",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_gemini real",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS score_claude real",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS slack_message_id double precision",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_openai_text text",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_gemini_text text",
        "ALTER TABLE temp.picks ADD COLUMN IF NOT EXISTS prediction_claude_text text",
    ):
        cursor.execute(statement)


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
    parser.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    parser.add_argument("--sport")
    parser.add_argument("--force-refresh", action="store_true")
    parser.add_argument("--slack-message-id", default="")
    parser.add_argument("--max-age", type=int, default=3600, help="Max data age in seconds before refreshing splits (default: 3600 = 1h)")
    parser.add_argument("--skip-models", action="store_true", help="Skip running model analysis and only refresh splits/context")
    args = parser.parse_args()

    sport = infer_sport(args.game_id, args.pick, args.sport)
    mid = pick_mid(args.game_id, args.expert, args.pick)
    is_prop = classify_bet_type(args.pick)

    try:
        conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
    except Exception as exc:
        print(f"Database connection failed: {exc}", file=sys.stderr)
        return 1

    context_file = ""
    try:
        conn.autocommit = True
        cursor = conn.cursor()
        ensure_pick_columns(cursor)
        try:
            slack_message_id = float(args.slack_message_id) if args.slack_message_id else None
        except ValueError:
            print(f"Invalid --slack-message-id: {args.slack_message_id}", file=sys.stderr)
            return 2
        cursor.execute(
            """
            UPDATE temp.picks
            SET vsingameid=%s,
                expert_name=%s,
                pick_text=%s,
                prop=%s,
                slack_message_id=COALESCE(%s, slack_message_id)
            WHERE mid=%s
            """,
            (args.game_id, args.expert, args.pick, is_prop, slack_message_id, mid),
        )
        if cursor.rowcount == 0:
            cursor.execute(
                "INSERT INTO temp.picks (mid, vsingameid, expert_name, pick_text, prop, slack_message_id) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (mid, args.game_id, args.expert, args.pick, is_prop, slack_message_id),
            )

        game = find_game_in_db(cursor, args.game_id, args.date, sport, args.pick)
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

        if should_refresh:
            refresh_betting_splits(sport, args.date)

        context_file = generate_game_splits_context(
            cursor,
            args.game_id,
            args.date,
            sport,
            args.pick,
            context_id=mid,
            write_missing_context=True,
        ) or "NO_DB_CONTEXT.md"

        if args.skip_models:
            print("Skipping model analysis as requested (--skip-models).")
            return 0

        clear_provider_outputs()
        return_codes = {}
        disabled_grok = (
            (REPO_DIR / ".grok_disabled").is_file()
            or os.environ.get("ENABLE_GROK", "").strip().lower() not in ("1", "true", "yes")
        )
        
        active_providers = list(PROVIDERS)
        if disabled_grok:
            print("[run_pick_pipeline] Grok is disabled (.grok_disabled present). Substituting with GPT-OSS.")
            active_providers = [
                (p, s, t, d) if p != "grok" else ("gpt_oss", "gpt-oss-120b.sh", "GPT_OSS_ANALYSIS_TIMEOUT", 1800)
                for (p, s, t, d) in active_providers
            ]

        def run_single_pipeline_provider(provider, script, timeout_env, default_timeout):
            provider_dir_name = "gpt-oss" if provider == "gpt_oss" else provider
            is_agy = provider in ("gemini", "gpt_oss")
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
                )
                return_codes[provider] = code
                print(f"[run_pick_pipeline] {provider} analysis completed with exit code {code}.")

                # If grok failed due to 429/credits exhausted or code 42, trigger GPT-OSS fallback immediately
                if provider == "grok" and (code == 42 or (REPO_DIR / ".grok_disabled").is_file()):
                    print("[run_pick_pipeline] Grok 429 / disabled. Running GPT-OSS as replacement...")
                    with agy_execution_lock():
                        oss_code = run_provider(
                            "gpt-oss",
                            "gpt-oss-120b.sh",
                            "GPT_OSS_ANALYSIS_TIMEOUT",
                            1800,
                            args.pick,
                            mid,
                            args.slack_message_id,
                            context_file,
                        )
                        return_codes["gpt_oss"] = oss_code
                return provider, code

        # Run providers concurrently across different CLIs (codex, claude, grok, agy)
        with ThreadPoolExecutor(max_workers=len(active_providers)) as executor:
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
                gpt_oss_text=COALESCE(%s, gpt_oss_text)
            WHERE mid=%s
            """,
            (
                scores.get("openai", (None, None))[0], scores.get("openai", (None, None))[1],
                scores.get("gemini", (None, None))[0], scores.get("gemini", (None, None))[1],
                scores.get("claude", (None, None))[0], scores.get("claude", (None, None))[1],
                scores.get("grok", (None, None))[0], scores.get("grok", (None, None))[1],
                scores.get("gpt_oss", (None, None))[0], scores.get("gpt_oss", (None, None))[0],
                scores.get("gpt_oss", (None, None))[1], scores.get("gpt_oss", (None, None))[1],
                mid,
            ),
        )
        return 0 if any(code == 0 for code in return_codes.values()) else 1
    finally:
        conn.close()
        if context_file and context_file != "NO_DB_CONTEXT.md":
            try:
                (REPO_DIR / "todays_splits" / context_file).unlink()
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    sys.exit(main())
