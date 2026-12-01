#!/usr/bin/env python3
import json
import os
import sys
from datetime import datetime
from pathlib import Path
import subprocess
import shutil

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
DEFAULT_MODEL = "grok-4.7"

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
            "description": "A 0-10 rating reflecting the EXPECTED VALUE (+EV) and ROI of the wager relative to the odds, where 10 is strongest positive value / ROI and 1 is strongest negative value. For moneyline underdogs (+plus money), do NOT penalize them simply for lower win probability; rate based on expected value vs fair price.",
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

    disabled_marker = REPO_DIR / ".grok_disabled"
    if disabled_marker.is_file():
        print("[grok-fable] Grok is disabled via marker file (.grok_disabled). Skipping Grok.", file=sys.stderr)
        return 42

    prompt = sys.argv[1]
    context_blocks = []
    for arg in sys.argv[2:]:
        block = read_context_file(arg)
        if block:
            context_blocks.append(block)

    input_text = build_input_text(prompt, context_blocks)
    grok_bin = (
        os.environ.get("GROK_BIN")
        or shutil.which("grok")
        or (os.path.expanduser("~/.grok/bin/grok") if os.path.isfile(os.path.expanduser("~/.grok/bin/grok")) else None)
        or os.path.expanduser("~/.local/bin/grok")
    )
    print(f"[grok-fable] Using Grok CLI: {grok_bin}", file=sys.stderr)

    system_prefix = (
        "You are an expert sports handicapper. Evaluate the provided betting matchup, lines/line movement, and splits.\n"
        "Use search grounding to look up the latest news, injuries, weather, player form, and social media rumor mill.\n"
        "Dig deep into the matchup dynamics and find the strongest advantages (weight them more if they are subtle or hidden from most average bettors and likely not baked into the line) and risks for both sides of the bet.\n"
        "Provide your complete 2-4 paragraph handicapping analysis in this response.\n\n"
        "CRITICAL INSTRUCTION FOR SCORING & MONEYLINES:\n"
        "- Your Playability score (0-10) MUST reflect the EXPECTED VALUE (EV) and RETURN ON INVESTMENT (ROI) of the bet relative to the odds offered, NOT simply the raw probability of winning.\n"
        "- Do NOT penalize moneyline underdogs (e.g. +150, +250, +400) simply because their win probability is lower; evaluate whether the plus-money payout offers significant positive expected value (+EV) compared to the true fair probability.\n"
        "- Conversely, a heavy favorite (-300) with a 72% chance to win is negative EV (-4% ROI) and should receive a lower score.\n\n"
        "If you strongly agree this a good value bet, emit the keyword MAD_GOOD_BET at the end, score should be 7.5+\n"
        "If you strongly disagree, emit VERY_BAD_BET at the end, score should be 2.5 or less\n"
        "At the very end of your response, output:\n"
        "Confidence: [very confident / medium confidence / small lean / neutral / very little to no confidence in this prediction]\n"
        "Playablity Score: [0.0 to 10.0] (where 10 is strongest agreement/highest ROI value and 1 is strongest disagreement play the opposite aggressively)\n\n"
    )

    full_input_prompt = system_prefix + input_text

    DEFAULT_MODEL = "grok-4.7"
    model = os.environ.get("GROK_MODEL", DEFAULT_MODEL)
    effort = os.environ.get("GROK_EFFORT", "xhigh").strip().lower()
    if effort not in ("low", "medium", "high", "xhigh"):
        effort = "xhigh"

    def _build_cmd(selected_model, selected_effort=None):
        c = [grok_bin]
        if selected_model:
            c.extend(["-m", selected_model])
        if selected_effort:
            c.extend(["--reasoning-effort", selected_effort])
        c.extend([
            "-p", full_input_prompt,
            "--max-turns", "10",
            "--permission-mode", "bypassPermissions",
            "--always-approve",
            "--output-format", "json",
            "--no-memory",
        ])
        return c

    cmd = _build_cmd(model, effort)

    print(f"[grok-fable] Sending request via Grok CLI to {model} (reasoning effort: {effort}, web search enabled, max turns 10)...", file=sys.stderr)

    try:
        proc = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            timeout=1800,
            check=True
        )
        stdout = proc.stdout
        stderr = proc.stderr
    except subprocess.CalledProcessError as exc:
        err_combined = f"{exc.stdout or ''} {exc.stderr or ''} {exc}"
        err_lower = err_combined.lower()
        # If explicit model slug or reasoning-effort flag isn't recognized by the CLI proxy, retry once using CLI defaults
        if any(m in err_lower for m in ("unknown model", "model not found", "invalid model", "not available", "unsupported model", "reasoning-effort", "invalid value")):
            print(f"[grok-fable] Model/effort '{model}/{effort}' rejected by CLI; retrying with Grok CLI defaults...", file=sys.stderr)
            try:
                proc = subprocess.run(
                    _build_cmd(None, None),
                    text=True,
                    capture_output=True,
                    timeout=1800,
                    check=True,
                )
                stdout = proc.stdout
                stderr = proc.stderr
            except subprocess.CalledProcessError as exc2:
                exc = exc2
                err_combined = f"{exc.stdout or ''} {exc.stderr or ''} {exc}"
                err_lower = err_combined.lower()
                stdout = None
        else:
            stdout = None

        if stdout is None:
            print(f"[grok-fable] ERROR: Grok CLI failed: {exc}", file=sys.stderr)
            print(f"Stdout: {exc.stdout}", file=sys.stderr)
            print(f"Stderr: {exc.stderr}", file=sys.stderr)

            # Check for 429 / resource exhaustion / credit exhaustion
            if any(marker in err_lower for marker in ("429", "resource_exhausted", "resourceexhausted", "rate limit", "credits", "quota", "balance", "too many requests")):
                print("[grok-fable] Grok 429/Credits exhausted detected. Creating .grok_disabled marker file...", file=sys.stderr)
                try:
                    disabled_marker.write_text(
                        f"Grok credits exhausted / 429 error occurred at {datetime.now().isoformat()}.\n"
                        f"Error: {exc}\n\n"
                        f"To re-enable Grok once credits are added, delete this file: rm .grok_disabled\n",
                        encoding="utf-8"
                    )
                except Exception as w_exc:
                    print(f"[grok-fable] Warning: Could not write .grok_disabled: {w_exc}", file=sys.stderr)
            return 1

    final_text = ""
    try:
        data = json.loads(stdout.strip())
        final_text = (data.get("text") or "").strip()
    except Exception:
        final_text = stdout.strip()

    if not final_text:
        final_text = stdout.strip()

    # Clean leading meta-planning sentences (e.g. "I have the match context. Next I'll...")
    import re
    while re.match(r'^(?:I\'ll|I’ll|I will|I have|Next I\'ll|Next I’ll|Let me)\b', final_text, re.IGNORECASE):
        cleaned = re.sub(r'^(?:I\'ll|I’ll|I will|I have|Next I\'ll|Next I’ll|Let me)[^.!?\n*]+[.!?]\s*', '', final_text, flags=re.IGNORECASE)
        if cleaned == final_text:
            break
        final_text = cleaned.strip()

    # Ensure Confidence line is present if missing
    if not re.search(r'\b(?:Confidence|confidence):\s*\d+(\.\d+)?\s*/\s*10', final_text) and not re.search(r'\d+(\.\d+)?\s*/\s*10', final_text):
        if "MAD_GOOD_BET" in final_text:
            final_text += "\n\nPrediction: agree\nConfidence: 8.0/10"
        elif "VERY_BAD_BET" in final_text:
            final_text += "\n\nPrediction: disagree\nConfidence: 2.0/10"
        else:
            final_text += "\n\nConfidence: 5.0/10"

    print(final_text, flush=True)

    out_path = BASE_DIR / "answer_approval.html"
    try:
        out_path.write_text(final_text + "\n", encoding="utf-8")
        print(f"[grok-fable] Written to {out_path}", file=sys.stderr)
    except Exception as exc:
        print(f"[grok-fable] WARNING: Failed to write output file: {exc}", file=sys.stderr)

    return 0

if __name__ == "__main__":
    sys.exit(generate())
