#!/usr/bin/env python3
"""
gpt-oss-120b-v2.py
==================
Splits-free, Fundamental + Positive-R Cover-Margin + Blinded Historical KNN
version of `gpt-oss-120b.py`.
Leaves `gpt-oss-120b.py` untouched while removing all market-split / ticket /
cash / handle / RLM references from the prompt and attached context to prevent
double-counting with Betsy's decision trees and Foundation ROI Model.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from fundamental_knn_helper import sanitize_context_text_for_v2  # noqa: E402

_AGY_MODEL_ALIASES = {
    "gpt-oss 120b (medium)": "gpt-oss-120b-medium",
    "gpt-oss-120b": "gpt-oss-120b-medium",
    "gpt-oss": "gpt-oss-120b-medium",
    "gemini-argon-4-high": "gemini-4-carbon-high",
    "gemini-argon-4-medium": "gemini-4-carbon-high",
    "gemini-argon-4-low": "gemini-4-carbon-high",
    "gemini-argon-4": "gemini-4-carbon-high",
    "gemini-4-argon-high": "gemini-4-carbon-high",
    "gemini-4-argon-medium": "gemini-4-carbon-high",
    "gemini-4-argon-low": "gemini-4-carbon-high",
    "gemini-4-argon": "gemini-4-carbon-high",
    "gemini-carbon-4-high": "gemini-4-carbon-high",
    "gemini-carbon-4-medium": "gemini-4-carbon-medium",
    "gemini-carbon-4-low": "gemini-4-carbon-low",
    "gemini-carbon-4": "gemini-4-carbon-high",
}


def normalize_agy_model(model_name):
    raw = (model_name or "").strip()
    return _AGY_MODEL_ALIASES.get(raw.lower(), raw)


DEFAULT_MODEL = normalize_agy_model(os.environ.get("GPT_OSS_MODEL", "gpt-oss-120b-medium"))
BACKUP_MODEL = normalize_agy_model(os.environ.get("GPT_OSS_BACKUP_MODEL", ""))
SECOND_BACKUP_MODEL = normalize_agy_model(os.environ.get("GPT_OSS_SECOND_BACKUP_MODEL", ""))

PREDICTION_SCHEMA = {
    "type": "object",
    "properties": {
        "analysis": {
            "type": "string",
            "description": "Concise splits-free fundamental and blinded-KNN handicap analysis with the strongest on-field reasons for and against the bet.",
        },
        "prediction": {
            "type": "string",
            "enum": [
                "strong_agree",
                "lean_agree",
                "neutral",
                "lean_disagree",
                "strong_disagree",
            ],
            "description": "Overall stance on the bet.",
        },
        "confidence_score": {
            "type": "number",
            "description": "Fundamental win probability & EV rating from 0.0 to 10.0: >=7.5 for strong positive-r fundamental edge, 5.0 for neutral coin-flip, <=2.5 for negative-EV trap / fade.",
        },
        "supporting_factors": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Short evidence bullets from on-field fundamentals, injury clusters, or blinded historical KNN analogs (NO betting splits).",
        },
        "keyword": {
            "type": "string",
            "enum": ["MAD_GOOD_BET", "VERY_BAD_BET", ""],
            "description": "Only emit MAD_GOOD_BET for confidence_score >= 7.5 or VERY_BAD_BET for confidence_score <= 2.5.",
        },
    },
    "required": [
        "analysis",
        "prediction",
        "confidence_score",
        "supporting_factors",
        "keyword",
    ],
    "additionalProperties": False,
}


def load_dotenv(path):
    if not path.is_file():
        return
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


def read_context_file(arg):
    if arg.startswith("gs://"):
        return None

    path = Path(arg)
    if not path.is_file():
        path = REPO_DIR / "todays_splits" / path.name
        if not path.is_file():
            return None

    raw_content = path.read_text(encoding="utf-8", errors="replace").strip()
    content = sanitize_context_text_for_v2(raw_content)
    if not content:
        return None

    print(f"[gpt-oss-120b-v2] Attached splits-free file: {path.name}", file=sys.stderr)
    return f"\n\n--- Attached file: {path.name} ---\n{content}"


def extract_prediction_json(text, model=DEFAULT_MODEL):
    if not text:
        return None

    cb_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if cb_match:
        try:
            val = json.loads(cb_match.group(1).strip())
            if isinstance(val, dict) and ("analysis" in val or "confidence_score" in val):
                return val
        except Exception:
            pass

    cleaned = re.sub(r"^```(?:json)?\s*", "", text.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict) and ("analysis" in data or "confidence_score" in data):
            return data
    except Exception:
        pass

    obj_match = re.search(r"(\{.*\})", text, re.DOTALL)
    if obj_match:
        try:
            p = json.loads(obj_match.group(1))
            if isinstance(p, dict) and ("analysis" in p or "confidence_score" in p):
                return p
        except Exception:
            pass

    matches = re.findall(r'\{[^{}]*"analysis"[^{}]*\}', text, re.DOTALL)
    for m in reversed(matches):
        try:
            p = json.loads(m)
            if "analysis" in p:
                return p
        except Exception:
            pass

    return {
        "analysis": text.strip(),
        "prediction": "neutral",
        "confidence_score": 5.0,
        "supporting_factors": [f"Fundamental + Blinded-KNN analysis completed by {model}"],
        "keyword": "",
    }


def is_503_error(err_msg="", stderr="", stdout=""):
    combined = f"{err_msg}\n{stderr}\n{stdout}".lower()
    return (
        "503" in combined
        or "service unavailable" in combined
        or "no capacity available" in combined
        or "capacity available for model" in combined
    )


def is_quota_error(err_msg="", stderr="", stdout=""):
    combined = f"{err_msg}\n{stderr}\n{stdout}".lower()
    return (
        "quota reached" in combined
        or "rate limit" in combined
        or "too many requests" in combined
        or "resource has been exhausted" in combined
        or "resourceexhausted" in combined
        or "exceeded your current quota" in combined
        or "upgrade your subscription" in combined
        or "429" in combined
    )


def is_model_unavailable_error(err_msg="", stderr="", stdout=""):
    combined = f"{err_msg}\n{stderr}\n{stdout}".lower()
    return any(
        tok in combined
        for tok in (
            "invalid model selection",
            "not recognized as a known model",
            "model not found",
            "unknown model",
            "unsupported model",
            "deprecated",
            "end of life",
            "eol",
            "retired",
        )
    )


def is_fallback_error(err_msg="", stderr="", stdout=""):
    return is_503_error(err_msg, stderr, stdout) or is_quota_error(err_msg, stderr, stdout)


def build_agy_cmd(agy_bin, input_text, model, include_effort=True):
    cmd = [
        agy_bin,
        "--print", input_text,
        "--output-format", "json",
        "--dangerously-skip-permissions",
    ]
    m_lower = model.lower()
    # gpt-oss-120b-medium does NOT accept an --effort parameter; pass --model only.
    if "gpt-oss" in m_lower:
        cmd.extend(["--model", model])
        return cmd
    if include_effort and any(base in m_lower for base in ("gemini-3.8", "gemini-4")):
        if not any(suffix in m_lower for suffix in ("-high", "-medium", "-low")):
            effort = os.environ.get("GEMINI_EFFORT", "high")
            cmd.extend(["--model", model, "--effort", effort])
        else:
            cmd.extend(["--model", model])
    else:
        cmd.extend(["--model", model])
    return cmd


def run_single_model_agy(input_text, model, max_retries=3):
    import time
    agy_bin = os.environ.get("AGY_BIN") or shutil.which("agy")
    if not agy_bin or not os.path.exists(agy_bin):
        for cand in (
            "/usr/local/bin/agy",
            os.path.expanduser("~/.local/bin/agy"),
            os.path.expanduser("~/.gemini/bin/agy"),
            os.path.expanduser("~/.antigravity/bin/agy"),
        ):
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                agy_bin = cand
                break
    if not agy_bin or not os.path.exists(agy_bin):
        print(f"[gpt-oss-120b-v2] ERROR: agy executable not found (checked PATH, /usr/local/bin/agy, ~/.local/bin/agy, ~/.gemini/bin/agy)", file=sys.stderr)
        return None, False, "agy executable not found"

    include_effort = True
    cmd = build_agy_cmd(agy_bin, input_text, model, include_effort=include_effort)
    last_err = ""

    for attempt in range(1, max_retries + 1):
        sleep_sec = 5 * (2 ** (attempt - 1))
        try:
            print(f"[gpt-oss-120b-v2] Executing agy CLI runner with model '{model}' (attempt {attempt}/{max_retries})...", file=sys.stderr)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            err_text = proc.stderr or ""
            out_text = proc.stdout or ""

            combined_raw = f"{err_text}\n{out_text}"
            if "--effort is not supported" in combined_raw and include_effort:
                include_effort = False
                cmd = build_agy_cmd(agy_bin, input_text, model, include_effort=False)
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
                err_text = proc.stderr or ""
                out_text = proc.stdout or ""

            if out_text:
                try:
                    data = json.loads(out_text)
                    if data.get("status") == "ERROR":
                        err_msg = data.get("error", "")
                        last_err = err_msg
                        print(f"[gpt-oss-120b-v2] agy returned error status: {err_msg}", file=sys.stderr)
                        if is_model_unavailable_error(err_msg, err_text, out_text):
                            # Model EOL / removed: fail fast so Grok can substitute cleanly without faking GPT-OSS
                            return None, False, err_msg
                        if is_fallback_error(err_msg, err_text, out_text):
                            return None, True, err_msg
                        if attempt < max_retries:
                            time.sleep(sleep_sec)
                            continue
                        return None, is_fallback_error(last_err, err_text, out_text), last_err

                    resp_text = data.get("response") or data.get("text") or out_text
                    conv_id = str(data.get("conversation_id") or "").strip()
                    if conv_id:
                        try:
                            (BASE_DIR / "last_conversation_id.txt").write_text(f"{conv_id}\n", encoding="utf-8")
                        except Exception:
                            pass
                        if os.environ.get("WEB_SEARCH_SNAPSHOTS_PAUSED", "1").strip().lower() in ("0", "false", "no", "off"):
                            try:
                                from web_search_lake import ingest_single_conversation
                                ingest_single_conversation(conv_id, provider="gpt_oss")
                            except Exception as ws_exc:
                                print(f"[gpt-oss-120b-v2] Warning archiving web search for cid={conv_id}: {ws_exc}", file=sys.stderr)
                    pred = extract_prediction_json(resp_text, model=model)
                    if pred:
                        return pred, False, ""
                except Exception as exc:
                    print(f"[gpt-oss-120b-v2] agy JSON parse error: {exc}", file=sys.stderr)
                    last_err = str(exc)

            if is_model_unavailable_error(last_err, err_text, out_text):
                return None, False, last_err or err_text

            if is_fallback_error(last_err, err_text, out_text):
                return None, True, last_err or err_text

            if attempt < max_retries:
                time.sleep(sleep_sec)
        except Exception as e:
            print(f"[gpt-oss-120b-v2] agy CLI exception: {e}", file=sys.stderr)
            last_err = str(e)
            if is_fallback_error(last_err):
                return None, True, last_err
            if attempt < max_retries:
                time.sleep(sleep_sec)

    return None, is_fallback_error(last_err), last_err


def run_gpt_oss_agy(input_text, model=DEFAULT_MODEL, backup_model=BACKUP_MODEL, second_backup_model=SECOND_BACKUP_MODEL):
    model = normalize_agy_model(model)
    backup_model = normalize_agy_model(backup_model)
    second_backup_model = normalize_agy_model(second_backup_model)

    pred, should_fallback, err_msg = run_single_model_agy(input_text, model=model, max_retries=3)
    if pred:
        return pred, model

    # If GPT-OSS is unavailable/EOL (or no explicit backup configured), do NOT silently substitute
    # Gemini under the gpt_oss column — fail cleanly so Grok replaces GPT-OSS in score averaging.
    if is_model_unavailable_error(err_msg):
        print(
            f"[gpt-oss-120b-v2] ⚠️ Primary model '{model}' is unavailable/EOL ({err_msg[:180]}). "
            f"Exiting cleanly so Grok can substitute in averages.",
            file=sys.stderr,
        )
        return None, model

    backups = []
    for candidate in (backup_model, second_backup_model):
        if candidate and candidate != model and candidate not in backups:
            backups.append(candidate)

    for candidate in backups:
        print(
            f"[gpt-oss-120b-v2] ⚠️ Model '{model}' error ({err_msg}). Switching to backup model '{candidate}'...",
            file=sys.stderr,
        )
        backup_pred, _, backup_err = run_single_model_agy(input_text, model=candidate, max_retries=3)
        if backup_pred:
            return backup_pred, candidate
        print(f"[gpt-oss-120b-v2] ERROR: Backup model '{candidate}' failed: {backup_err}", file=sys.stderr)
        err_msg = backup_err

    return None, model


def build_input_text(prompt, context_blocks):
    instructions = (
        "CRITICAL SPLITS-FREE HANDICAPPING DIRECTIVE (ANTI-BIAS & NO DOUBLE-COUNTING):\n"
        "1. Do NOT use, mention, or rely on public betting splits, ticket %, cash %, handle gaps, or Reverse Line Movement (RLM). Betsy's decision trees and Foundation ROI Model evaluate market splits separately.\n"
        "2. Base your spread, moneyline, total, and derivative analysis strictly ON THE ATTACHED SPLITS-FREE FUNDAMENTAL & BLINDED-KNN CONTEXT BELOW plus supplementary web research on injuries, matchups, and starting lineups.\n\n"
        "EMPIRICAL COVER-MARGIN FACTOR WEIGHTING DIRECTIVE (POSITIVE-R DRIVERS vs. NEGATIVE-EV TRAPS):\n"
        "Historical cover-margin correlation analysis proves specific on-field factors drive real cover margin while common narrative tropes lose money:\n"
        "- UPREGULATE (Proven Positive Cover-Margin Drivers, r > 0 — Boost Confidence When Aligned with Pick, Penalize When Opposed):\n"
        "  1. Run Defense Mismatch / Ground Dominance (55.0% Win, +2.88 pts cover margin overall; +8.40 pts in CFB): Strongly weight physical rushing attacks exploiting weak run defenses.\n"
        "  2. Secondary / CB Cluster Injury Mismatch (56.7% Win, +2.23 pts cover margin overall; +3.56 pts in CFB): Strongly weight cluster injuries in the defensive backfield / cornerbacks facing capable passing attacks.\n"
        "  3. Pace / Tempo Mismatch (+1.32 pts cover margin) & Revenge / Ex-Player / Former Teammate Inside Info (+1.15 pts cover margin): Validated positive secondary catalysts when paired with trench or coverage advantages.\n"
        "  4. Spreads vs. Totals Calibration: Historical spreads average +1.84 pts cover margin (53.2% win) vs. -0.05 pts on totals; require a higher fundamental threshold for full-game totals.\n"
        "- DOWNREGULATE / FADE (Proven Negative-EV Traps, r < 0 — Discount or Fade with VERY_BAD_BET <= 2.5):\n"
        "  1. Lookahead / Letdown / Sandwich Spot (36.0% Win, -3.94 pts margin, p=0.026**): Severe negative-EV trap. Never boost a pick for a sandwich/lookahead/letdown narrative; penalize picks built on this angle.\n"
        "  2. Backup QB / Goalie Edge / Bullpen Over-Adjustment (46.2% Win, -2.44 pts margin): Oddsmakers systematically over-adjust lines for backup QBs, goalie edges, and bullpen narratives. Discount heavily.\n"
        "  3. Red Zone Efficiency / Goal-Line TD% Regression (46.8% Win, -1.49 pts margin, p=0.0056***): Statistically significant negative-EV trap due to high variance and mean reversion.\n"
        "  4. Former Coach / Scheme Familiarity (44.4% Win, -1.67 pts margin): Discount coordinator/coach familiarity narratives.\n"
        "  5. Routine Weather Impact (-0.83 pts margin overall; -3.81 pts in NFL) & Rest Advantage / Bye Week (42.0% Win, -0.58 pts margin) & Player Birthdays: Already priced into the opening number.\n"
        "- BLINDED HISTORICAL KNN ANALOG CALIBRATION:\n"
        "  * Compare the target game's situational profile and line structure against the team-blinded historical analogs (`[HOME_TEAM]` vs `[AWAY_TEAM]`, doubled search radius via Home<->Road and -Spread flipping) in the attached context.\n"
        "- FADE SYSTEM CALIBRATION (VERY_BAD_BET):\n"
        "  * Historical picks tagged VERY_BAD_BET win only 38.9% (-2.11 pts margin, p=0.0013***), making VERY_BAD_BET a premier 61.1% Fade System.\n"
        "  * When a target pick relies primarily on downregulated trap factors (lookahead/sandwich spot, red-zone TD%, backup QB overreaction, rest/bye week, weather) OR directly opposes a major run-defense or CB-injury mismatch, grade confidence_score <= 2.5 (strong_disagree) and emit keyword \"VERY_BAD_BET\".\n\n"
        "WIN PROBABILITY & SCORING DIRECTIVE (GRANULAR CONTINUOUS SCALE):\n"
        "- Elite Fundamental & KNN Convergence (win prob >= 58%, verified trench/CB mismatch + supportive blinded KNN analogs): score 7.6 - 8.8/10 (MAD_GOOD_BET).\n"
        "- Solid Playable Fundamental Edge (win prob 55% - 57%): score 6.8 - 7.4/10.\n"
        "- Modest Lean / Mixed Signals (win prob 52% - 54%): score 5.8 - 6.7/10.\n"
        "- Coin Flip / Fairly Priced (win prob ~50%): score 5.0/10.\n"
        "- Slight Fundamental Disadvantage (win prob 44% - 48%): score 3.0 - 4.5/10.\n"
        "- Strong Fade / Negative-EV Narrative Trap (win prob <= 42%): score 0.0 - 2.5/10 (VERY_BAD_BET).\n"
        f"\nRespond ONLY with a valid JSON object matching schema: {json.dumps(PREDICTION_SCHEMA)}\n"
    )
    context_text = "".join(context_blocks)
    return instructions + "\n\nTarget Selection: " + prompt + "\n\n" + context_text


def build_response_text(prediction):
    score = prediction.get("confidence_score", 0)
    keyword = prediction.get("keyword", "")
    factors = prediction.get("supporting_factors") or []

    lines = [
        prediction.get("analysis", "").strip(),
        "",
        f"Prediction: {prediction.get('prediction', 'neutral')}",
        f"Confidence: {score}/10",
    ]
    if factors:
        lines.extend(["", "Supporting factors:"])
        lines.extend(f"- {factor}" for factor in factors)
    if keyword:
        lines.extend(["", keyword])
    return "\n".join(line for line in lines if line is not None).strip() + "\n"


def generate():
    if len(sys.argv) < 2:
        print("Usage: python3 gpt-oss-120b-v2.py <prompt> [context-file ...]", file=sys.stderr)
        return 2

    load_dotenv(REPO_DIR / ".env.local")
    load_dotenv(REPO_DIR / ".env")
    load_dotenv(REPO_DIR / "env.txt")

    prompt = sys.argv[1]
    context_blocks = []
    for arg in sys.argv[2:]:
        block = read_context_file(arg)
        if block:
            context_blocks.append(block)

    input_text = build_input_text(prompt, context_blocks)
    model = normalize_agy_model(os.environ.get("GPT_OSS_MODEL", DEFAULT_MODEL))
    backup_model = normalize_agy_model(os.environ.get("GPT_OSS_BACKUP_MODEL", BACKUP_MODEL))
    second_backup_model = normalize_agy_model(os.environ.get("GPT_OSS_SECOND_BACKUP_MODEL", SECOND_BACKUP_MODEL))
    prediction, used_model = run_gpt_oss_agy(
        input_text,
        model=model,
        backup_model=backup_model,
        second_backup_model=second_backup_model,
    )

    if not prediction:
        print(f"[gpt-oss-120b-v2] ERROR: Handicapping analysis failed (primary: {model}, backup: {backup_model}).", file=sys.stderr)
        return 1

    full_response = build_response_text(prediction)
    print(full_response, end="", flush=True)

    out_path = BASE_DIR / "answer_approval.html"
    try:
        out_path.write_text(full_response, encoding="utf-8")
        print(f"[gpt-oss-120b-v2] Written to {out_path}", file=sys.stdout)
    except Exception as exc:
        print(f"[gpt-oss-120b-v2] WARNING: Failed to write output file: {exc}", file=sys.stderr)

    last_model_path = BASE_DIR / "last_model_used.txt"
    try:
        last_model_path.write_text(f"{used_model}\n", encoding="utf-8")
    except Exception:
        pass

    return 0


if __name__ == "__main__":
    sys.exit(generate())
