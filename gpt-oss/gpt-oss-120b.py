#!/usr/bin/env python3
import json
import os
import re
import sys
import shutil
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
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
            "description": "Concise handicap analysis with the strongest reasons for and against the bet.",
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
            "description": "Win probability rating from 0.0 to 10.0: >=8.0 for win probability >=60%, 5.0 for 50% neutral/coin-flip, <=2.0 for win probability <=40%.",
        },
        "supporting_factors": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Short evidence bullets from files, market context, or analysis.",
        },
        "keyword": {
            "type": "string",
            "enum": ["MAD_GOOD_BET", "VERY_BAD_BET", ""],
            "description": "Only emit a keyword for strong agreement or strong disagreement.",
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

    content = path.read_text(encoding="utf-8", errors="replace").strip()
    if not content:
        return None

    print(f"[gpt-oss-120b] Attached local file: {path.name}", file=sys.stderr)
    return f"\n\n--- Attached file: {path.name} ---\n{content}"

def extract_prediction_json(text, model=DEFAULT_MODEL):
    if not text:
        return None

    # 1. Match codeblock ```json { ... } ```
    cb_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if cb_match:
        try:
            val = json.loads(cb_match.group(1).strip())
            if isinstance(val, dict) and ("analysis" in val or "confidence_score" in val):
                return val
        except Exception:
            pass

    # 2. Try parsing entire text as JSON
    cleaned = re.sub(r"^```(?:json)?\s*", "", text.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict) and ("analysis" in data or "confidence_score" in data):
            return data
    except Exception:
        pass

    # 3. Match outermost JSON object { ... } containing "analysis" or "confidence_score"
    obj_match = re.search(r"(\{.*\})", text, re.DOTALL)
    if obj_match:
        try:
            p = json.loads(obj_match.group(1))
            if isinstance(p, dict) and ("analysis" in p or "confidence_score" in p):
                return p
        except Exception:
            pass

    # 4. Fallback: regex search for inner json object with "analysis"
    matches = re.findall(r'\{[^{}]*"analysis"[^{}]*\}', text, re.DOTALL)
    for m in reversed(matches):
        try:
            p = json.loads(m)
            if "analysis" in p:
                return p
        except Exception:
            pass

    # 5. Guaranteed fallback: return text as analysis
    return {
        "analysis": text.strip(),
        "prediction": "neutral",
        "confidence_score": 5.0,
        "supporting_factors": [f"Handicapping analysis completed by {model}"],
        "keyword": ""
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
    # agy requires --effort (e.g. high/low) for models like gemini-4-argon / gemini-3.8-flash unless a suffix like -high is present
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
    agy_bin = shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")
    if not os.path.exists(agy_bin):
        print(f"[gpt-oss-120b] ERROR: agy executable not found at {agy_bin}", file=sys.stderr)
        return None, False, "agy executable not found"

    include_effort = True
    cmd = build_agy_cmd(agy_bin, input_text, model, include_effort=include_effort)
    last_err = ""

    for attempt in range(1, max_retries + 1):
        sleep_sec = 5 * (2 ** (attempt - 1))
        try:
            print(f"[gpt-oss-120b] Executing agy CLI runner with model '{model}' (attempt {attempt}/{max_retries})...", file=sys.stderr)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            err_text = proc.stderr or ""
            out_text = proc.stdout or ""

            # Check if agy complained about --effort not supported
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
                        print(f"[gpt-oss-120b] agy returned error status: {err_msg}", file=sys.stderr)
                        if is_model_unavailable_error(err_msg, err_text, out_text):
                            return None, False, err_msg
                        if is_fallback_error(err_msg, err_text, out_text):
                            return None, True, err_msg
                        if attempt < max_retries:
                            print(f"[gpt-oss-120b] Backing off for {sleep_sec}s before retry...", file=sys.stderr)
                            time.sleep(sleep_sec)
                            continue
                        else:
                            return None, is_fallback_error(last_err, err_text, out_text), last_err

                    resp_text = data.get("response") or data.get("text") or out_text
                    pred = extract_prediction_json(resp_text, model=model)
                    if pred:
                        return pred, False, ""
                except Exception as exc:
                    print(f"[gpt-oss-120b] agy JSON parse error: {exc}", file=sys.stderr)
                    last_err = str(exc)

            if is_model_unavailable_error(last_err, err_text, out_text):
                return None, False, last_err or err_text

            if is_fallback_error(last_err, err_text, out_text):
                return None, True, last_err or err_text

            if attempt < max_retries:
                print(f"[gpt-oss-120b] Backing off for {sleep_sec}s before retry...", file=sys.stderr)
                time.sleep(sleep_sec)
        except Exception as e:
            print(f"[gpt-oss-120b] agy CLI exception: {e}", file=sys.stderr)
            last_err = str(e)
            if is_fallback_error(last_err):
                return None, True, last_err
            if attempt < max_retries:
                print(f"[gpt-oss-120b] Backing off for {sleep_sec}s before retry...", file=sys.stderr)
                time.sleep(sleep_sec)

    return None, is_fallback_error(last_err), last_err

def run_gpt_oss_agy(input_text, model=DEFAULT_MODEL, backup_model=BACKUP_MODEL, second_backup_model=SECOND_BACKUP_MODEL):
    model = normalize_agy_model(model)
    backup_model = normalize_agy_model(backup_model)
    second_backup_model = normalize_agy_model(second_backup_model)

    pred, should_fallback, err_msg = run_single_model_agy(input_text, model=model, max_retries=3)
    if pred:
        return pred, model

    if is_model_unavailable_error(err_msg):
        print(
            f"[gpt-oss-120b] ⚠️ Primary model '{model}' is unavailable/EOL ({err_msg[:180]}). "
            f"Exiting cleanly so Grok can substitute in averages.",
            file=sys.stderr,
        )
        return None, model

    backups = []
    for candidate in (backup_model, second_backup_model):
        if candidate and candidate != model and candidate not in backups:
            backups.append(candidate)

    for candidate in backups:
        if is_quota_error(err_msg):
            reason_msg = f"quota reached: {err_msg}"
        elif is_503_error(err_msg):
            reason_msg = f"503 / capacity: {err_msg}"
        else:
            reason_msg = f"{err_msg}"
        print(
            f"[gpt-oss-120b] ⚠️ Model '{model}' error ({reason_msg}). "
            f"Switching to backup model '{candidate}'...",
            file=sys.stderr,
        )
        backup_pred, _, backup_err = run_single_model_agy(input_text, model=candidate, max_retries=3)
        if backup_pred:
            print(f"[gpt-oss-120b] Successfully received analysis from backup model '{candidate}'!", file=sys.stderr)
            return backup_pred, candidate
        print(f"[gpt-oss-120b] ERROR: Backup model '{candidate}' failed: {backup_err}", file=sys.stderr)
        err_msg = backup_err

    return None, model

def build_input_text(prompt, context_blocks):
    instructions = (
        "CRITICAL HANDICAPPING DIRECTIVE:\n"
        "1. You MUST base your spread, moneyline, total, and split analysis ON THE ATTACHED GAME CONTEXT BELOW.\n"
        "2. Do NOT hallucinate or substitute generic consensus lines when exact database lines (DraftKings, Circa, Pikkit, SBD) are provided in the attached context.\n"
        "3. Use your web search tool for supplementary news, injuries, starting lineups, and weather.\n\n"
        "QUANTITATIVE FACTOR WEIGHTING DIRECTIVE (EMPIRICAL BACKTEST CALIBRATION):\n"
        "Self-analysis of historical predictions shows specific factors drive real cover margin while others are negative-EV traps. You MUST calibrate your analysis, supporting_factors, and confidence_score accordingly:\n"
        "- UPREGULATE (High-Alpha Positive Drivers — Boost Confidence When Aligned with the Pick, Penalize When Opposed):\n"
        "  1. Calibrated Line Movement & Multi-Book Gap Alignment: Weight moderate line movement (+0.5% to +4.5%) when backed by multi-book handle gap (Avg Gap/Source >= 20). WARNING: Do NOT chase overextended late steam (>= +5.0% line move without Avg Gap/Src >= 20, or >= +2.0% steam in Soccer) where closing line value is already gone. Conversely, Reverse Line Movement (oriented line move < 0% against the pick) in CFB, NFL, or NBA is a sharp warning sign — cap confidence <= 6.8 when betting against the line move.\n"
        "  2. Run Defense Mismatch / Ground Dominance (55.0% Win, +2.88 pts cover margin, +5.61% norm margin): Strongly weight physical rushing attacks exploiting weak run defenses.\n"
        "  3. Secondary / CB Injury Mismatch (56.7% Win, +2.23 pts cover margin, +4.97% norm margin): Strongly weight cluster injuries in the defensive backfield / cornerbacks facing capable passing attacks.\n"
        "  4. Whale / Big Money Handle (56.4% Win, +1.12 pts cover margin, +3.34% norm margin): Up-weight confirmed large-money handle divergence and whale flips across 2+ books.\n"
        "  5. Contrarian / Public Dog / Lopsided Fade in CFB (59.6% Win, +1.03 pts cover margin): Specifically in College Football (CFB), up-weight contrarian underdogs fading lopsided public ticket counts when line movement is flat or favorable (>= 0%).\n"
        "- NEUTRAL BASELINE (Secondary Confirmation Only — Do Not Overweight Alone):\n"
        "  * Circa Sharp Money Flow / Handle Gap, Revenge Game / Former Team, Pace / Tempo Mismatch, DraftKings Cash > Ticket Gap, and Trench Edge / O-Line vs. D-Line perform near baseline. Use only as supporting context alongside an upregulated primary driver.\n"
        "- DOWNREGULATE (Proven Negative-EV Traps — Discount or Penalize Picks Relying on These):\n"
        "  1. Lookahead / Letdown / Sandwich Spot (36.0% Win, -3.94 pts margin, p=0.026**): Severe negative-EV trap. Never boost a pick for a sandwich/lookahead/letdown narrative; penalize picks built on this angle.\n"
        "  2. Backup QB / Goalie Edge / Bullpen (46.2% Win, -2.44 pts margin): Oddsmakers and public bettors systematically over-adjust for backup QBs, goalie edges, and bullpen narratives. Discount heavily.\n"
        "  3. Red Zone Efficiency / Goal Line Metrics (46.8% Win, -1.49 pts margin, p=0.0056***): Statistically significant negative-EV trap due to high variance and mean reversion. Do not use red-zone efficiency to justify a play.\n"
        "  4. Former Coach / Scheme Familiarity (44.4% Win, -1.67 pts margin): Discount coordinator/coach familiarity narratives.\n"
        "  5. Weather Impact — Wind, Rain, Cold (47.8% Win, -0.83 pts margin, p=0.091*): Market overreacts to standard weather narratives; down-weight unless extreme and unpriced.\n"
        "  6. Rest Advantage / Bye Week (42.0% Win, -0.58 pts margin): Already priced into the opening number; do not treat rest/bye weeks as a positive edge.\n"
        "  7. Birthday / Personal Milestone (53.6% Win, -0.16% vs baseline): Ignore personal milestone narratives as noise.\n"
        "  8. Synthetic Team Totals (non-NFL), NHL Pucklines (±1.5), and NFL/CFB Moneylines: Historically negative-EV traps compared to NFL/CFB spreads and NHL moneylines/totals. Grade conservatively.\n"
        "- FADE SYSTEM CALIBRATION (VERY_BAD_BET):\n"
        "  * Historical picks tagged VERY_BAD_BET win only 38.9% (-2.11 pts margin, p=0.0013***), making VERY_BAD_BET a premier 61.1% Fade System.\n"
        "  * When a target pick relies primarily on downregulated trap factors (e.g., red-zone efficiency, lookahead/sandwich spot, rest/bye week, weather, or backup QB overreaction) OR directly opposes upregulated drivers (fighting Reverse Line Movement < 0%, CB/secondary injury mismatch, run defense dominance, whale handle), aggressively grade confidence_score <= 2.5 (strong_disagree) and emit keyword \"VERY_BAD_BET\".\n"
        "- SFT CALIBRATION EXEMPLARS (Target Reasoning & Granular Scoring Behavior):\n"
        "  * Exemplar A (Multi-Factor Confirmed Edge -> 7.6 to 8.2): Pick is backed by +2.5% favorable line movement, multi-book whale handle divergence (Avg Gap/Src >= 22 across DK/Circa/Pikkit), and an opponent missing two starting cornerbacks. Ignore opponent bye-week narrative and grade prediction=\"strong_agree\", confidence_score=7.8, keyword=\"MAD_GOOD_BET\".\n"
        "  * Exemplar B (Modest Lean or Overextended Steam -> 6.2 to 6.9): Pick has a single-book split edge or small gap (Avg Gap/Src < 18), OR is chasing late steam (+6.5% line move) after the best number has already moved, OR faces mild Reverse Line Movement (-1.5%). Grade prediction=\"agree\", confidence_score=6.6, keyword=\"\".\n"
        "  * Exemplar C (Downregulated Trap / RLM Conflict -> Fade Signal): Pick is justified by superior Red Zone TD%, a 'sandwich/lookahead spot', and windy weather, while line movement (-4.2% RLM against the pick) and run-defense matchup favor the other side. Penalize the trap narratives and grade prediction=\"strong_disagree\", confidence_score=1.8, keyword=\"VERY_BAD_BET\".\n\n"
        "WIN PROBABILITY & SCORING DIRECTIVE (GRANULAR CONTINUOUS SCALE):\n"
        "You must assign confidence_score using the full continuous scale based on estimated win probability and edge quality (do NOT mechanically anchor on 8.5):\n"
        "- Elite Multi-Factor Convergence (win prob >= 60%, Avg Gap/Src >= 20, favorable LM, strong matchup edge): score 7.8 - 8.8/10.\n"
        "- Solid Playable Edge (win prob 56% - 59%, confirmed multi-book splits + sound matchup): score 7.1 - 7.7/10.\n"
        "- Modest Lean / Mixed Signals (win prob 53% - 55%, low gap < 20/src, or chasing late steam): score 6.0 - 6.9/10.\n"
        "- Coin Flip / No Clear Edge (win prob ~50%): score 5.0/10.\n"
        "- Slight Disadvantage / Fighting RLM (win prob 43% - 48%): score 3.0 - 4.5/10.\n"
        "- Strong Fade / Negative EV Trap (win prob <= 40%): score 0.0 - 2.5/10.\n"
        "Only choose MAD_GOOD_BET when confidence_score >= 7.5, and only choose VERY_BAD_BET when confidence_score <= 2.5.\n"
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
        print("Usage: python3 gpt-oss-120b.py <prompt> [context-file ...]", file=sys.stderr)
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
        print(f"[gpt-oss-120b] ERROR: Handicapping analysis failed (primary: {model}, backup: {backup_model}).", file=sys.stderr)
        return 1

    full_response = build_response_text(prediction)
    print(full_response, end="", flush=True)

    out_path = BASE_DIR / "answer_approval.html"
    try:
        out_path.write_text(full_response, encoding="utf-8")
        print(f"[gpt-oss-120b] Written to {out_path}", file=sys.stdout)
    except Exception as exc:
        print(f"[gpt-oss-120b] WARNING: Failed to write output file: {exc}", file=sys.stderr)

    last_model_path = BASE_DIR / "last_model_used.txt"
    try:
        last_model_path.write_text(f"{used_model}\n", encoding="utf-8")
    except Exception as exc:
        pass

    return 0

if __name__ == "__main__":
    sys.exit(generate())
