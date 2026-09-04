#!/usr/bin/env python3
import json
import os
import re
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
            "type": "number",
            "description": "A 0-10 rating of the overall stance on the bet, a reflection of the EXPECTED VALUE (+EV) and ROI of the wager relative to the odds, where 10 is strongest positive value / ROI and 1 is strongest negative value. For moneyline underdogs (+plus money), do NOT penalize them simply for lower win probability; rate based on expected value vs fair price.",
        },
        "confidence_": {
            "type": "string",
            "enum": [
                "strong_agree",
                "lean_agree",
                "neutral",
                "lean_disagree",
                "strong_disagree",
            ],
            "description": "A 0-10 rating reflecting the model's confidence in its prediction based on how strong the supporting evidence is, and how subtle the factors may be that they aren't baked into the line already.  Not based on how likely the prediction is to hit.  You can have a high confidence score with a low prediction value, and vice versa.",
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
        f"Confidence: {score}/10",
        f"Prediction: {prediction.get('prediction', 'neutral')}",
    ]
    if factors:
        lines.extend(["", "Supporting factors:"])
        lines.extend(f"- {factor}" for factor in factors)
    if keyword:
        lines.extend(["", keyword])
    return "\n".join(line for line in lines if line is not None).strip() + "\n"

def resolve_effort(state_file: Path) -> str:
    env_effort = os.environ.get("CLAUDE_EFFORT", "").lower().strip()
    if env_effort:
        if env_effort in ("extra", "xhigh", "extra_high"):
            return "xhigh"
        if env_effort in ("high", "medium", "low", "max"):
            return env_effort

    if state_file.is_file():
        try:
            last_state = state_file.read_text(encoding="utf-8").strip()
            if last_state == "timeout_xhigh":
                print("[claude-fable] Previous run timed out with effort 'xhigh'; falling back to 'high'.", file=sys.stderr)
                return "high"
        except Exception:
            pass

    return "xhigh"


def extract_prediction_or_fallback(result_text):
    if not result_text or not result_text.strip():
        return None

    cleaned = result_text.strip()

    # 1. Direct JSON parse
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict) and ("analysis" in data or "confidence_score" in data or "prediction" in data):
            return data
    except Exception:
        pass

    # 2. Extract ```json { ... } ``` fenced code block
    json_block_match = re.search(r'```(?:json)?\s*(\{[\s\S]*?\})\s*```', cleaned, re.IGNORECASE)
    if json_block_match:
        try:
            data = json.loads(json_block_match.group(1).strip())
            if isinstance(data, dict):
                return data
        except Exception:
            pass

    # 3. Extract JSON object from outermost braces { ... }
    start_brace = cleaned.find("{")
    end_brace = cleaned.rfind("}")
    if start_brace != -1 and end_brace != -1 and end_brace > start_brace:
        candidate = cleaned[start_brace:end_brace + 1]
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except Exception:
            pass

    # 4. Try any valid json object within the text
    for m in re.finditer(r'\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', cleaned):
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict) and ("analysis" in data or "confidence_score" in data):
                return data
        except Exception:
            pass

    # 5. Fallback: Parse non-JSON or mixed text directly into structured format
    score = None
    m_score = re.search(r'(?:Playablity Score|Playability Score|Confidence Score|score|rating)\s*:?\s*(\d+(?:\.\d+)?)(?:\s*/\s*10)?', cleaned, re.IGNORECASE)
    if m_score:
        try:
            score = float(m_score.group(1))
        except ValueError:
            score = None

    if score is None:
        m_conf_num = re.search(r'\b(\d+(?:\.\d+)?)\s*/\s*10\b', cleaned)
        if m_conf_num:
            try:
                score = float(m_conf_num.group(1))
            except ValueError:
                score = None

    if score is None:
        if "MAD_GOOD_BET" in cleaned:
            score = 8.0
        elif "VERY_BAD_BET" in cleaned:
            score = 2.0
        else:
            score = 5.0

    prediction_stance = "neutral"
    m_pred = re.search(r'(?:Prediction|Stance)\s*:\s*([a-z_]+)', cleaned, re.IGNORECASE)
    if m_pred:
        prediction_stance = m_pred.group(1).lower()
    elif score >= 7.0:
        prediction_stance = "strong_agree"
    elif score >= 6.0:
        prediction_stance = "lean_agree"
    elif score <= 3.0:
        prediction_stance = "strong_disagree"
    elif score <= 4.5:
        prediction_stance = "lean_disagree"

    keyword = ""
    if "MAD_GOOD_BET" in cleaned:
        keyword = "MAD_GOOD_BET"
    elif "VERY_BAD_BET" in cleaned:
        keyword = "VERY_BAD_BET"

    return {
        "analysis": cleaned,
        "prediction": prediction_stance,
        "confidence_score": score,
        "supporting_factors": [],
        "keyword": keyword,
    }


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

    claude_bin = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "/Users/joe/.local/bin/claude"
    print(f"[claude-fable] Using Claude CLI: {claude_bin}", file=sys.stderr)

    system_instructions = (
        "You are an expert sports handicapper. Evaluate the provided betting matchup, lines/line movement, and splits.\n"
        "Use search grounding to look up the latest news, injuries, weather, player form, and social media rumor mill.\n"
        "Dig deep into the matchup dynamics and find the strongest advantages (weight them more if they are subtle or hidden from most average bettors and likely not baked into the line) and risks for both sides of the bet.\n"
        "If the play is within 8 hours of start time, you can use the combined betting split data in attached files as a basis to discover whether the selection is a sharp play: for tennis matches compare handle/tickets, for other sports analyze DK, Circa and Pregame.\n\n"
        "CRITICAL INSTRUCTION FOR SCORING & MONEYLINES:\n"
        "- Your Playability score (0-10) MUST reflect the EXPECTED VALUE (EV) and RETURN ON INVESTMENT (ROI) of the bet relative to the odds offered, NOT simply the raw probability of winning.\n"
        "- Do NOT penalize moneyline underdogs (e.g. +150, +250, +400) simply because their win probability is lower; evaluate whether the plus-money payout offers significant positive expected value (+EV) compared to the true fair probability.\n"
        "- Conversely, a heavy favorite (-300) with a 72% chance to win is negative EV (-4% ROI) and should receive a lower score.\n\n"
        "If you strongly agree this a good value bet, emit the keyword MAD_GOOD_BET at the end, score should be 7.5+\n"
        "If you strongly disagree, emit VERY_BAD_BET at the end, score should be 2.5 or less\n"
        "At the very end of your response, output:\n"
        "Confidence: [very confident / medium confidence / small lean / neutral / very little to no confidence in this prediction]\n"
        "Playablity Score: [0.0 to 10.0] (where 10 is strongest agreement/highest ROI value and 1 is strongest disagreement play the opposite aggressively)\n\n"
    f"Schema: {json.dumps(PREDICTION_SCHEMA)}"
    )

    effort_state_file = BASE_DIR / ".claude_effort_state"
    effort = resolve_effort(effort_state_file)
    timeout_sec = int(os.environ.get("CLAUDE_ANALYSIS_TIMEOUT", "1800"))

    cmd = [
        claude_bin,
        "--print",
        "--safe-mode",
        "--output-format", "json",
        "--allowedTools", "WebSearch",
        "--permission-mode", "dontAsk",
       # "--model", model,
        "--no-session-persistence",
        "--effort", effort,
        "--system-prompt", system_instructions
    ]

    print(f"[claude-fable] Sending request via Claude CLI to {model} (effort: {effort})...", file=sys.stderr)

    try:
        proc = subprocess.run(
            cmd,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout_sec,
            check=True
        )
        stdout = proc.stdout
        stderr = proc.stderr
        # On successful completion, clear any previous timeout fallback state
        if effort_state_file.is_file():
            try:
                effort_state_file.unlink()
            except Exception:
                pass
    except subprocess.TimeoutExpired as exc:
        print(f"[claude-fable] ERROR: Claude CLI timed out after {timeout_sec}s with effort '{effort}'", file=sys.stderr)
        if effort in ("xhigh", "extra", "max"):
            try:
                effort_state_file.write_text("timeout_xhigh", encoding="utf-8")
                print("[claude-fable] Recorded timeout for 'xhigh'. Will automatically fallback to effort 'high' on next attempt.", file=sys.stderr)
            except Exception:
                pass
        return 1
    except subprocess.CalledProcessError as exc:
        err_out = f"{exc.stdout or ''} {exc.stderr or ''}"
        print(f"[claude-fable] ERROR: Claude CLI failed: {exc}", file=sys.stderr)
        print(f"Stdout: {exc.stdout}", file=sys.stderr)
        print(f"Stderr: {exc.stderr}", file=sys.stderr)
        if any(w in err_out.lower() for w in ("timeout", "timed out", "deadline")):
            if effort in ("xhigh", "extra", "max"):
                try:
                    effort_state_file.write_text("timeout_xhigh", encoding="utf-8")
                    print("[claude-fable] Recorded timeout error. Will fallback to effort 'high' on next attempt.", file=sys.stderr)
                except Exception:
                    pass
        return 1

    # Extract parsed response from JSON output
    try:
        data = json.loads(stdout.strip())
        result_text = data.get("result", "")
    except Exception as exc:
        result_text = None
        for line in stdout.splitlines():
            line_str = line.strip()
            if line_str.startswith("{") and line_str.endswith("}"):
                try:
                    data = json.loads(line_str)
                    result_text = data.get("result", "")
                    break
                except:
                    pass
        if result_text is None:
            print(f"[claude-fable] ERROR: Could not parse JSON from Claude CLI: {exc}", file=sys.stderr)
            print(f"Stdout was: {stdout}", file=sys.stderr)
            return 1

    prediction = extract_prediction_or_fallback(result_text)
    if not prediction:
        print(f"[claude-fable] ERROR: Could not extract prediction from Claude output.", file=sys.stderr)
        print(result_text, file=sys.stderr)
        return 1

    # If result_text contains sources, attach them to analysis if not already present
    m_sources = re.search(r'(\*\*Sources:\*\*[\s\S]*?)(?:\n\n```|\n\n\{|\n\nConfidence:|$)', result_text)
    if m_sources:
        sources_text = m_sources.group(1).strip()
        if sources_text and sources_text not in prediction.get("analysis", ""):
            prediction["analysis"] = (prediction.get("analysis", "").strip() + "\n\n" + sources_text).strip()

    full_response = build_response_text(prediction)
    print(full_response, end="", flush=True)

    out_path = BASE_DIR / "answer_approval.html"
    approval_path = BASE_DIR / "approval.md"
    try:
        out_path.write_text(full_response, encoding="utf-8")
        approval_path.write_text(full_response, encoding="utf-8")
        print(f"[claude-fable] Written to {out_path} and {approval_path}", file=sys.stdout)
    except Exception as exc:
        print(f"[claude-fable] WARNING: Failed to write output file: {exc}", file=sys.stderr)

    return 0

if __name__ == "__main__":
    sys.exit(generate())
