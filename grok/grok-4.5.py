#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path
import subprocess
import shutil

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
DEFAULT_MODEL = "grok-4.5"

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
        return None

    path = Path(arg)
    if not path.is_file():
        path = REPO_DIR / "todays_splits" / path.name
        if not path.is_file():
            return None

    content = path.read_text(encoding="utf-8", errors="replace").strip()
    if not content:
        return None

    print(f"[grok-fable] Attached local file: {path.name}", file=sys.stderr)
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
        print("Usage: python3 grok-4.5.py <prompt> [context-file ...]", file=sys.stderr)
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
    grok_bin = os.environ.get("GROK_BIN") or shutil.which("grok") or "/Users/joe/.local/bin/grok"
    print(f"[grok-fable] Using Grok CLI: {grok_bin}", file=sys.stderr)

    system_instructions = (
        "You are an expert sports handicapper. Evaluate the provided betting matchup, lines, and splits immediately.\n"
        "If the play is within 8 hours of start time, you can use the combined betting split data as a basis to discover whether the selection is a sharp play: for tennis matches compare handle/tickets, for other sports analyze DK, Circa and Pregame.\n"
        "Betting split data is in the attached split files.\n"
        "Dig deep and find the strongest advantages and risks for both sides of the bet.\n"
        "Provide your complete analysis immediately in this single response. Do NOT defer, say you will answer later, or tell the user to check back.\n"
        "Only choose MAD_GOOD_BET when you strongly agree the bet is valuable (confidence >= 7.5), and only choose VERY_BAD_BET when you strongly prefer the opposite side (confidence <= 2.5).\n"
        "Otherwise, leave keyword empty.\n"
        "You MUST respond ONLY with a valid JSON object matching the JSON schema below.\n"
        f"Schema: {json.dumps(PREDICTION_SCHEMA)}"
    )

    DEFAULT_MODEL = "grok-4.6"
    model = os.environ.get("GROK_MODEL", DEFAULT_MODEL)

    cmd = [
        grok_bin,
        "-m", model,
        "-p", input_text,
        "--output-format", "json",
        "--permission-mode", "dontAsk",
        "--system-prompt-override", system_instructions,
        "--no-plan",
        "--no-subagents",
        "--no-memory"
    ]

    print(f"[grok-fable] Sending request via Grok CLI to {model}...", file=sys.stderr)

    try:
        proc = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            check=True
        )
        stdout = proc.stdout
        stderr = proc.stderr
    except subprocess.CalledProcessError as exc:
        print(f"[grok-fable] ERROR: Grok CLI failed: {exc}", file=sys.stderr)
        print(f"Stdout: {exc.stdout}", file=sys.stderr)
        print(f"Stderr: {exc.stderr}", file=sys.stderr)
        return 1

    import re

    prediction = None
    try:
        data = json.loads(stdout.strip())
        text_content = data.get("text") or ""
        matches = re.findall(r'\{[\s\S]*?"analysis"[\s\S]*?\}', text_content)
        if matches:
            for m in reversed(matches):
                try:
                    p = json.loads(m)
                    if "analysis" in p and "confidence_score" in p:
                        prediction = p
                        break
                except Exception:
                    pass
        if not prediction and isinstance(data.get("structuredOutput"), dict):
            prediction = data["structuredOutput"]
    except Exception:
        pass

    if not prediction:
        matches = re.findall(r'\{[\s\S]*?"analysis"[\s\S]*?\}', stdout)
        if matches:
            for m in reversed(matches):
                try:
                    p = json.loads(m)
                    if "analysis" in p:
                        prediction = p
                        break
                except Exception:
                    pass

    if not prediction:
        # Fallback: if grok returned plain text analysis without full JSON
        try:
            data = json.loads(stdout.strip())
            raw_text = data.get("text") or stdout
            prediction = {
                "analysis": raw_text.strip(),
                "prediction": "neutral",
                "confidence_score": 5.0,
                "supporting_factors": [],
                "keyword": "",
            }
        except Exception:
            prediction = {
                "analysis": stdout.strip(),
                "prediction": "neutral",
                "confidence_score": 5.0,
                "supporting_factors": [],
                "keyword": "",
            }

    full_response = build_response_text(prediction)
    print(full_response, end="", flush=True)

    out_path = BASE_DIR / "answer_approval.html"
    try:
        out_path.write_text(full_response, encoding="utf-8")
        print(f"[grok-fable] Written to {out_path}", file=sys.stdout)
    except Exception as exc:
        print(f"[grok-fable] WARNING: Failed to write output file: {exc}", file=sys.stderr)

    return 0

if __name__ == "__main__":
    sys.exit(generate())
