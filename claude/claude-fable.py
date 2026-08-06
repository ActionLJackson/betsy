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

    # REPLACED WITH GROK CLI INVOCATION (COMMENTED OUT)
    # grok_bin = os.environ.get("GROK_BIN") or shutil.which("grok") or "/Users/joe/.local/bin/grok"
    # print(f"[grok-fable] Using Grok CLI (replacing Claude): {grok_bin}", file=sys.stderr)

    # REPLACED WITH KIMI 3 INVOCATION
    print(f"[kimi-fable] Executing Kimi 3 script (replacing Claude/Grok)...", file=sys.stderr)
    kimi_script = REPO_DIR / "kimi" / "kimi-3.py"
    if kimi_script.is_file():
        cmd = [sys.executable, str(kimi_script), prompt] + sys.argv[2:]
        proc = subprocess.run(cmd)
        return proc.returncode
    else:
        print(f"[kimi-fable] ERROR: Kimi script not found at {kimi_script}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    sys.exit(generate())
