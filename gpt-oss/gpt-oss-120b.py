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
DEFAULT_MODEL = os.environ.get("GPT_OSS_MODEL", "GPT-OSS 120B (Medium)")
BACKUP_MODEL = os.environ.get("GPT_OSS_BACKUP_MODEL", "gemini-3.8-flash-medium")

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

def run_gpt_oss_agy(input_text, model=DEFAULT_MODEL, backup_model=BACKUP_MODEL):
    pred, should_fallback, err_msg = run_single_model_agy(input_text, model=model, max_retries=3)
    if pred:
        return pred, model

    if (should_fallback or not pred) and backup_model and backup_model != model:
        if is_quota_error(err_msg):
            reason_msg = f"quota reached: {err_msg}"
        elif is_503_error(err_msg):
            reason_msg = f"503 / capacity: {err_msg}"
        else:
            reason_msg = f"{err_msg}"
        print(
            f"[gpt-oss-120b] ⚠️ Model '{model}' error ({reason_msg}). "
            f"Switching to backup model '{backup_model}'...",
            file=sys.stderr,
        )
        backup_pred, _, backup_err = run_single_model_agy(input_text, model=backup_model, max_retries=3)
        if backup_pred:
            print(f"[gpt-oss-120b] Successfully received analysis from backup model '{backup_model}'!", file=sys.stderr)
            return backup_pred, backup_model
        print(f"[gpt-oss-120b] ERROR: Backup model '{backup_model}' also failed: {backup_err}", file=sys.stderr)

    return None, model

def build_input_text(prompt, context_blocks):
    instructions = (
        "CRITICAL HANDICAPPING DIRECTIVE:\n"
        "1. You MUST base your spread, moneyline, total, and split analysis ON THE ATTACHED GAME CONTEXT BELOW.\n"
        "2. Do NOT hallucinate or substitute generic consensus lines when exact database lines (DraftKings, Circa, Pikkit, SBD) are provided in the attached context.\n"
        "3. Use your web search tool for supplementary news, injuries, starting lineups, and weather.\n\n"
        "WIN PROBABILITY & SCORING DIRECTIVE:\n"
        "You must assign confidence_score strictly based on the estimated win probability of the wager:\n"
        "- If estimated win probability is >= 60% (or strong value edge), score confidence_score AT LEAST 8.0/10 (range 8.0 - 10.0).\n"
        "- If estimated win probability is ~50% (fair line / no clear edge), score confidence_score 5.0/10.\n"
        "- If estimated win probability is <= 40% (negative value edge / prefer opposite side), score confidence_score 2.0/10 OR LOWER (range 0.0 - 2.0).\n"
        "Do NOT default to a neutral 5.0/10 score when recommending a play with a win probability > 50%.\n"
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
    model = os.environ.get("GPT_OSS_MODEL", DEFAULT_MODEL)
    backup_model = os.environ.get("GPT_OSS_BACKUP_MODEL", BACKUP_MODEL)
    prediction, used_model = run_gpt_oss_agy(input_text, model=model, backup_model=backup_model)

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
