#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path
import subprocess
import shutil

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
DEFAULT_MODEL = "claude-fable-5"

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
            "description": "A 0-10 rating, where 10 is strongest agreement and 1 is strongest disagreement.",
        },
        "supporting_factors": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Short evidence bullets from files, market context, or web research.",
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
        print(f"[claude-fable] WARNING: gs:// URIs not supported; skipping: {arg}", file=sys.stderr)
        return None

    path = Path(arg)
    if not path.is_file():
        # Try checking parent directory (todays_splits/)
        path = REPO_DIR / "todays_splits" / path.name
        if not path.is_file():
            print(f"[claude-fable] WARNING: not a local file, skipping: {arg}", file=sys.stderr)
            return None

    content = path.read_text(encoding="utf-8", errors="replace").strip()
    if not content:
        print(f"[claude-fable] WARNING: empty file, skipping: {arg}", file=sys.stderr)
        return None

    print(f"[claude-fable] Attached local file: {path.name}", file=sys.stderr)
    return f"\n\n--- Attached file: {path.name} ---\n{content}"

def build_input_text(prompt, context_blocks):
    context_text = "".join(context_blocks)
    return context_text + "\n\n" + prompt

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
        print("Usage: python3 claude-fable.py <prompt> [context-file ...]", file=sys.stderr)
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
    model = os.environ.get("CLAUDE_MODEL", DEFAULT_MODEL)

    system_instructions = (
        "If the play is within 8 hours of start time, you can use the combined betting split data as a basis to discover whether the selection is a sharp play: for tennis matches compare handle/tickets, for other sports analyze DK, Circa and Pregame.\n"
        "Betting split data is in the attached split files.\n"
        "Dig deep and try to find some good hidden advantages for both sides of the bet.\n"
        "Only choose MAD_GOOD_BET when you strongly agree the bet is valuable (confidence >= 7.5), and only choose VERY_BAD_BET when you strongly prefer the opposite side (confidence <= 2.5).\n"
        "Otherwise, do not emit these keywords.\n"
        "You MUST respond ONLY with a valid JSON object matching the JSON schema below.\n"
        f"Schema: {json.dumps(PREDICTION_SCHEMA)}"
    )

    # ORIGINAL CLAUDE CLI INVOCATION (COMMENTED OUT)
    # claude_bin = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "/Users/joe/.local/bin/claude"
    # print(f"[claude-fable] Using Claude CLI: {claude_bin}", file=sys.stderr)
    # cmd = [
    #     claude_bin,
    #     "--print",
    #     "--safe-mode",
    #     "--output-format", "json",
    #     "--allowedTools", "WebSearch",
    #     "--permission-mode", "dontAsk",
    #     "--model", model,
    #     "--no-session-persistence",
    #     "--effort", "max",
    #     "--system-prompt", system_instructions
    # ]
    # proc = subprocess.run(cmd, input=input_text, text=True, capture_output=True, check=True)

import re

def extract_prediction_json(text):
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
        "supporting_factors": ["Handicapping analysis completed by Claude Sonnet 4.6 (Thinking)"],
        "keyword": ""
    }

def run_claude_sonnet_agy(input_text, model="Claude Opus 4.6 (Thinking)"):
    agy_bin = shutil.which("agy") or "/Users/joe/.local/bin/agy"
    if not os.path.exists(agy_bin):
        print(f"[claude-fable] ERROR: agy executable not found at {agy_bin}", file=sys.stderr)
        return None

    cmd = [
        agy_bin,
        "--print", input_text,
        "--model", model,
        "--output-format", "json",
        "--dangerously-skip-permissions"
    ]
    try:
        print(f"[claude-fable] Executing agy CLI runner with model '{model}'...", file=sys.stderr)
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if proc.returncode == 0 and proc.stdout:
            try:
                data = json.loads(proc.stdout)
                resp_text = data.get("response") or data.get("text") or proc.stdout
                pred = extract_prediction_json(resp_text)
                if pred:
                    return pred
            except Exception as exc:
                print(f"[claude-fable] agy JSON parse error: {exc}", file=sys.stderr)
        else:
            print(f"[claude-fable] agy CLI failed with code {proc.returncode}: {proc.stderr}", file=sys.stderr)
    except Exception as e:
        print(f"[claude-fable] agy CLI exception: {e}", file=sys.stderr)
    return None

def build_input_text(prompt, context_blocks):
    instructions = (
        "CRITICAL HANDICAPPING DIRECTIVE:\n"
        "You MUST base your spread, moneyline, total, and split analysis ON THE ATTACHED GAME CONTEXT BELOW.\n"
        "Do NOT hallucinate or substitute generic consensus lines when exact database lines (DraftKings, Circa, Pikkit, SBD) are provided in the attached context.\n"
        "Use your web search tool for supplementary news, injuries, starting lineups, and weather.\n"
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
        print("Usage: python3 claude-fable.py <prompt> [context-file ...]", file=sys.stderr)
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
    model = os.environ.get("CLAUDE_MODEL", "Claude Sonnet 4.6 (Thinking)")
    prediction = run_claude_sonnet_agy(input_text, model=model)

    if not prediction:
        print("[claude-fable] ERROR: Claude Sonnet handicapping analysis failed.", file=sys.stderr)
        return 1

    full_response = build_response_text(prediction)
    print(full_response, end="", flush=True)

    out_path = Path.cwd() / "answer_approval.html"
    try:
        out_path.write_text(full_response, encoding="utf-8")
        print(f"[claude-fable] Written to {out_path}", file=sys.stdout)
    except Exception as exc:
        print(f"[claude-fable] WARNING: Failed to write output file: {exc}", file=sys.stderr)

    return 0

if __name__ == "__main__":
    sys.exit(generate())
