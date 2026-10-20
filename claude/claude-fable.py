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
DEFAULT_MODEL = "claude-opus-5-5"

PREDICTION_SCHEMA = {
    "type": "object",
    "properties": {
        "analysis": {
            "type": "string",
            "description": "Concise handicap analysis with the strongest reasons for and against the bet.",
        },
        "prediction_value": {
            "type": "number",
            "description": "A 0-10 rating of the overall stance on the bet, a reflection of the EXPECTED VALUE (+EV) and ROI of the wager relative to the odds, where 10 is strongest positive value / ROI and 1 is strongest negative value. For moneyline underdogs (+plus money), do NOT penalize them simply for lower win probability; rate based on expected value vs fair price.",
        },
        "confidence": {
            "type": "string",
            "enum": [
                "very confident",
                "confident",
                "neutral",
                "low confidence",
                "very low confidence",
            ],
            "description": "An enum string ( very confident, confident, neutral, low confidence, very low confidence ) rating reflecting the model's confidence in its prediction based on how strong the supporting evidence is, and how subtle the factors may be that they aren't baked into the line already.  Not based on how likely the prediction is to hit.  You can have a high confidence score with a low prediction value, and vice versa.",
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
        "prediction_value",
        "confidence",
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
    # prediction_value is the 0-10 rating of EV / ROI
    score = prediction.get("prediction_value")
    if score is None:
        score = prediction.get("score")
    if score is None:
        score = prediction.get("confidence_score", 0)
    try:
        score_val = float(score)
        score_str = f"{score_val:.1f}" if score_val % 1 != 0 else f"{int(score_val)}"
    except (ValueError, TypeError):
        score_str = "0"

    # confidence is the enum string (very confident, confident, etc.)
    confidence = prediction.get("confidence")
    if not confidence or isinstance(confidence, (int, float)):
        confidence = prediction.get("confidence_level") or "neutral"

    keyword = prediction.get("keyword", "")
    factors = prediction.get("supporting_factors") or []

    lines = [
        prediction.get("analysis", "").strip(),
        "",
        f"Confidence: {confidence}",
        f"Prediction Value: {score_str}/10",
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
        if env_effort in ("high", "h"):
            return "high"
        if env_effort in ("med", "medium", "m"):
            return "medium"
        if env_effort in ("low", "l", "min"):
            return "low"
        if env_effort in ("max",):
            return "max"

    if state_file.is_file():
        try:
            last_state = state_file.read_text(encoding="utf-8").strip()
            if last_state in ("timeout_xhigh", "timeout_high"):
                print(f"[claude-fable] Previous run timed out with effort '{last_state}'; falling back to 'medium'.", file=sys.stderr)
                return "medium"
            if last_state in ("timeout_medium", "timeout_med"):
                print("[claude-fable] Previous run timed out with effort 'medium'; falling back to 'low'.", file=sys.stderr)
                return "low"
        except Exception:
            pass

    return "medium"


def normalize_prediction_dict(data, raw_text=""):
    if not isinstance(data, dict):
        return data

    # 1. Extract numeric prediction_value (0-10)
    score = None
    for k in ("prediction_value", "score", "playability_score", "rating"):
        if k in data and isinstance(data[k], (int, float)):
            score = float(data[k])
            break

    if score is None:
        if "prediction" in data and isinstance(data["prediction"], (int, float)):
            score = float(data["prediction"])
        elif "confidence_score" in data and isinstance(data["confidence_score"], (int, float)):
            score = float(data["confidence_score"])
        elif "confidence" in data and isinstance(data["confidence"], (int, float)):
            score = float(data["confidence"])

    # Fallback to search in raw text
    if score is None:
        m_score = re.search(
            r'(?:Prediction Value|Playability Score|Playablity Score|Confidence Score|score|rating)\s*:?\s*(\d+(?:\.\d+)?)(?:\s*/\s*10)?',
            raw_text or str(data),
            re.IGNORECASE
        )
        if m_score:
            try:
                score = float(m_score.group(1))
            except ValueError:
                score = None

    if score is None:
        m_conf_num = re.search(r'\b(\d+(?:\.\d+)?)\s*/\s*10\b', raw_text or str(data))
        if m_conf_num:
            try:
                score = float(m_conf_num.group(1))
            except ValueError:
                score = None

    if score is None:
        if data.get("keyword") == "MAD_GOOD_BET" or "MAD_GOOD_BET" in raw_text:
            score = 8.0
        elif data.get("keyword") == "VERY_BAD_BET" or "VERY_BAD_BET" in raw_text:
            score = 2.0
        else:
            score = 5.0

    score = max(0.0, min(10.0, round(score, 1)))

    # 2. Extract confidence enum string
    confidence = None
    for k in ("confidence", "confidence_level", "confidence_"):
        if k in data and isinstance(data[k], str) and data[k].strip():
            confidence = data[k].strip().lower()
            break

    # If confidence was not provided as string, but 'prediction' was a string stance (legacy):
    if confidence is None and "prediction" in data and isinstance(data["prediction"], str):
        confidence = data["prediction"].strip().lower()

    valid_confidences = {
        "very confident": "very confident",
        "confident": "confident",
        "neutral": "neutral",
        "low confidence": "low confidence",
        "very low confidence": "very low confidence",
        # Synonyms / mappings
        "high confidence": "very confident",
        "medium confidence": "confident",
        "small lean": "neutral",
        "lean": "neutral",
        "very little to no confidence": "very low confidence",
        "strong_agree": "very confident",
        "lean_agree": "confident",
        "lean_disagree": "low confidence",
        "strong_disagree": "very low confidence",
    }

    if confidence in valid_confidences:
        confidence = valid_confidences[confidence]
    else:
        m_conf = re.search(
            r'Confidence\s*:\s*(very confident|confident|neutral|low confidence|very low confidence|medium confidence|small lean|very little to no confidence[a-z ]*)',
            raw_text or str(data),
            re.IGNORECASE
        )
        if m_conf:
            raw_c = m_conf.group(1).lower().strip()
            confidence = valid_confidences.get(raw_c, "neutral")
        else:
            confidence = "neutral"

    # Supporting factors
    factors = data.get("supporting_factors")
    if not isinstance(factors, list):
        factors = []

    # Keyword
    keyword = data.get("keyword") or ""
    if keyword not in ("MAD_GOOD_BET", "VERY_BAD_BET"):
        if "MAD_GOOD_BET" in raw_text:
            keyword = "MAD_GOOD_BET"
        elif "VERY_BAD_BET" in raw_text:
            keyword = "VERY_BAD_BET"
        else:
            keyword = ""

    analysis = data.get("analysis") or raw_text or ""

    return {
        "analysis": analysis,
        "prediction_value": score,
        "confidence": confidence,
        "confidence_score": score,  # for backward compatibility
        "prediction": data.get("prediction") if isinstance(data.get("prediction"), str) else score,  # for backward compatibility
        "supporting_factors": factors,
        "keyword": keyword,
    }


def extract_prediction_or_fallback(result_text):
    if not result_text or not result_text.strip():
        return None

    cleaned = result_text.strip()

    # 1. Direct JSON parse
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict) and ("analysis" in data or "prediction_value" in data or "confidence" in data or "confidence_score" in data or "prediction" in data):
            return normalize_prediction_dict(data, cleaned)
    except Exception:
        pass

    # 2. Extract ```json { ... } ``` fenced code block
    json_block_match = re.search(r'```(?:json)?\s*(\{[\s\S]*?\})\s*```', cleaned, re.IGNORECASE)
    if json_block_match:
        try:
            data = json.loads(json_block_match.group(1).strip())
            if isinstance(data, dict):
                return normalize_prediction_dict(data, cleaned)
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
                return normalize_prediction_dict(data, cleaned)
        except Exception:
            pass

    # 4. Try any valid json object within the text
    for m in re.finditer(r'\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', cleaned):
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict) and ("analysis" in data or "confidence_score" in data or "prediction_value" in data or "confidence" in data):
                return normalize_prediction_dict(data, cleaned)
        except Exception:
            pass

    # 5. Fallback: Parse non-JSON or mixed text directly into structured format
    score = None
    m_score = re.search(
        r'(?:Prediction Value|Playability Score|Playablity Score|Confidence Score|score|rating)\s*:?\s*(\d+(?:\.\d+)?)(?:\s*/\s*10)?',
        cleaned,
        re.IGNORECASE
    )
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

    confidence = "neutral"
    m_conf = re.search(
        r'Confidence\s*:\s*(very confident|confident|neutral|low confidence|very low confidence|medium confidence|small lean|very little to no confidence[a-z ]*)',
        cleaned,
        re.IGNORECASE
    )
    if m_conf:
        raw_c = m_conf.group(1).lower().strip()
        confidence = raw_c

    keyword = ""
    if "MAD_GOOD_BET" in cleaned:
        keyword = "MAD_GOOD_BET"
    elif "VERY_BAD_BET" in cleaned:
        keyword = "VERY_BAD_BET"

    clean_analysis = re.sub(
        r'\n+(?:Confidence|Prediction Value|Playability Score|Playablity Score)\s*:.*$',
        '',
        cleaned,
        flags=re.IGNORECASE | re.DOTALL
    ).strip()
    if keyword and clean_analysis.endswith(keyword):
        clean_analysis = clean_analysis[:-len(keyword)].strip()

    return normalize_prediction_dict({
        "analysis": clean_analysis or cleaned,
        "prediction_value": score,
        "confidence": confidence,
        "supporting_factors": [],
        "keyword": keyword,
    }, cleaned)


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

    claude_bin = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
    print(f"[claude-fable] Using Claude CLI: {claude_bin}", file=sys.stderr)

    system_instructions = (
        "CRITICAL HANDICAPPING DIRECTIVE:\n"
        "1. You MUST base your spread, moneyline, total, and split analysis ON THE ATTACHED GAME CONTEXT.\n"
        "2. Do NOT hallucinate or substitute generic consensus lines when exact database lines (DraftKings, Circa, Pikkit, SBD) are provided in the attached context.\n"
        "3. Use search grounding / web search to look up the latest news, injuries, starting lineups, weather, player form, and social media rumor mill.\n"
        "4. Dig deep into the matchup dynamics and find the strongest advantages (weight them more if they are subtle or hidden from most average bettors and likely not baked into the line) and risks for both sides of the bet.\n"
        "5. If the play is within 8 hours of start time, you can use the combined betting split data in attached files as a basis to discover whether the selection is a sharp play: for tennis matches compare handle/tickets, for other sports analyze DK, Circa and Pregame.\n\n"
        "QUANTITATIVE FACTOR WEIGHTING DIRECTIVE (EMPIRICAL BACKTEST CALIBRATION):\n"
        "Self-analysis of historical predictions shows specific factors drive real cover margin while others are negative-EV traps. You MUST calibrate your analysis, supporting_factors, confidence, and prediction_value accordingly:\n"
        "- UPREGULATE (High-Alpha Positive Drivers — Boost Confidence When Aligned with the Pick, Penalize When Opposed):\n"
        "  1. Steam Move / Line Movement Alignment (61.8% Win, +1.94 pts cover margin, +5.84% norm margin): Heavily weight confirmed steam moves and meaningful line movement aligned with the selection.\n"
        "  2. Run Defense Mismatch / Ground Dominance (55.0% Win, +2.88 pts cover margin, +5.61% norm margin): Strongly weight physical rushing attacks exploiting weak run defenses.\n"
        "  3. Secondary / CB Injury Mismatch (56.7% Win, +2.23 pts cover margin, +4.97% norm margin): Strongly weight cluster injuries in the defensive backfield / cornerbacks facing capable passing attacks.\n"
        "  4. Whale / Big Money Handle (56.4% Win, +1.12 pts cover margin, +3.34% norm margin): Up-weight confirmed large-money handle divergence and whale flips.\n"
        "  5. Contrarian / Public Dog / Lopsided Fade in CFB (59.6% Win, +1.03 pts cover margin): Specifically in College Football (CFB), up-weight contrarian underdogs fading lopsided public ticket counts.\n"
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
        "- FADE SYSTEM CALIBRATION (VERY_BAD_BET):\n"
        "  * Historical picks tagged VERY_BAD_BET win only 38.9% (-2.11 pts margin, p=0.0013***), making VERY_BAD_BET a premier 61.1% Fade System.\n"
        "  * When a target pick relies primarily on downregulated trap factors (e.g., red-zone efficiency, lookahead/sandwich spot, rest/bye week, weather, or backup QB overreaction) OR directly opposes upregulated drivers (steam move alignment, CB/secondary injury mismatch, run defense dominance, whale handle), aggressively grade prediction_value <= 2.5 (confidence='very low confidence' or 'low confidence') and emit keyword \"VERY_BAD_BET\".\n"
        "- SFT CALIBRATION EXEMPLARS (Target Reasoning & Scoring Behavior):\n"
        "  * Exemplar A (Upregulated Edge -> High Score): Pick is backed by +18.5% oriented steam/line movement toward the selection, whale handle divergence (41% tickets / 74% cash), and an opponent missing two starting cornerbacks. Even if opponent comes off a bye week (downregulated factor), ignore the bye-week narrative and grade confidence=\"very confident\", prediction_value=8.5, keyword=\"MAD_GOOD_BET\".\n"
        "  * Exemplar B (Downregulated Trap -> Fade Signal): Pick is justified by superior Red Zone TD%, a 'sandwich/lookahead spot' for the opponent, and windy weather, while line movement (-14.2% lm_spread_change_pk) and run-defense matchup favor the other side. Penalize the trap narratives and grade confidence=\"very low confidence\", prediction_value=1.8, keyword=\"VERY_BAD_BET\".\n\n"
        "WIN PROBABILITY & SCORING DIRECTIVE (EXPECTED VALUE & ROI):\n"
        "You must assign prediction_value (0.0 to 10.0) strictly based on the estimated EXPECTED VALUE (EV) and win probability of the wager relative to the odds offered, NOT simply raw win probability:\n"
        "- If estimated win probability is >= 60% (or strong +EV value edge), score prediction_value AT LEAST 8.0/10 (range 8.0 - 10.0).\n"
        "- If estimated win probability is ~50% (fair line / no clear edge), score prediction_value 5.0/10.\n"
        "- If estimated win probability is <= 40% (negative value edge / prefer opposite side), score prediction_value 2.0/10 OR LOWER (range 0.0 - 2.0).\n"
        "- Do NOT penalize moneyline underdogs (e.g. +150, +250, +400) simply because their win probability is lower; evaluate whether the plus-money payout offers significant positive expected value (+EV) compared to the true fair probability.\n"
        "- Conversely, a heavy favorite (-300) with a 72% chance to win is negative EV (-4% ROI) and should receive a lower score.\n"
        "- Do NOT default to a neutral 5.0/10 score when recommending a play with a win probability > 50% or clear positive EV.\n"
        "- Only choose MAD_GOOD_BET when prediction_value >= 7.5, and only choose VERY_BAD_BET when prediction_value <= 2.5.\n\n"
        f"Respond with a valid JSON object matching schema: {json.dumps(PREDICTION_SCHEMA)}\n\n"
        "At the very end of your response, output:\n"
        "Confidence: [very confident / confident / neutral / low confidence / very low confidence]\n"
        "Prediction Value: [0.0 to 10.0] (where 10 is strongest agreement/highest ROI value and 1 is strongest disagreement play the opposite aggressively)\n"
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
        if effort in ("xhigh", "extra", "max", "high"):
            try:
                effort_state_file.write_text("timeout_high", encoding="utf-8")
                print("[claude-fable] Recorded timeout for effort. Will automatically fallback to effort 'medium' on next attempt.", file=sys.stderr)
            except Exception:
                pass
        elif effort in ("medium", "med"):
            try:
                effort_state_file.write_text("timeout_medium", encoding="utf-8")
                print("[claude-fable] Recorded timeout for 'medium'. Will automatically fallback to effort 'low' on next attempt.", file=sys.stderr)
            except Exception:
                pass
        return 1
    except subprocess.CalledProcessError as exc:
        err_out = f"{exc.stdout or ''} {exc.stderr or ''}"
        print(f"[claude-fable] ERROR: Claude CLI failed: {exc}", file=sys.stderr)
        print(f"Stdout: {exc.stdout}", file=sys.stderr)
        print(f"Stderr: {exc.stderr}", file=sys.stderr)
        if any(w in err_out.lower() for w in ("timeout", "timed out", "deadline")):
            if effort in ("xhigh", "extra", "max", "high"):
                try:
                    effort_state_file.write_text("timeout_high", encoding="utf-8")
                    print("[claude-fable] Recorded timeout error. Will fallback to effort 'medium' on next attempt.", file=sys.stderr)
                except Exception:
                    pass
            elif effort in ("medium", "med"):
                try:
                    effort_state_file.write_text("timeout_medium", encoding="utf-8")
                    print("[claude-fable] Recorded timeout error. Will fallback to effort 'low' on next attempt.", file=sys.stderr)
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
