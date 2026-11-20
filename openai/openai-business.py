#!/usr/bin/env python3
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from codex_accounts import is_rate_limit_error, handle_rate_limit, mark_codex_working
DEFAULT_MODELS = ("gpt-6-astra", "gpt-5.6-sol", "gpt-5.6-luna", "gpt-5.6-terra")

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
            "description": "A 0-10 rating, where 10 is strongest agreement and 0 is strongest disagreement.",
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

SYSTEM_INSTRUCTIONS = (
    "You are an expert sports handicapper and sharp betting analyst. "
    "Evaluate the user's bet using the attached markdown context files (Pikkit, DraftKings, Circa, SBD betting splits) and web search for latest injuries, chatter, and line movement.\n\n"
    "Respond strictly according to the required JSON schema:\n"
    "- 'analysis': Concise handicap analysis with reasons for and against the bet. Do not include prediction labels or keywords inside the analysis text itself.\n"
    "- 'prediction': Overall stance on the bet. Choose from 'strong_agree', 'lean_agree', 'neutral', 'lean_disagree', 'strong_disagree'.\n"
    "- 'confidence_score': A 0-10 rating, where 10 is strongest agreement and 0 is strongest disagreement. Strong agreement plays rank at 7.5 or higher; strong disagreement plays rank at 2.5 or lower.\n"
    "- 'keyword': Set to 'MAD_GOOD_BET' if you strongly agree (confidence >= 7.5), 'VERY_BAD_BET' if you strongly disagree (confidence <= 2.5), or '' for any other stance.\n"
    "- 'supporting_factors': A list of key supporting evidence bullet points.\n\n"
    "If the play is within 8 hours of start time, compare handle and ticket percentages in the split files to identify sharp play. "
    "Also consider revenge narratives or exact-day birthdays for starters as supporting factors. If scoring the game <2.5 this is an implied bet recommendation on the opposite side."
)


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


def find_codex_bin() -> str:
    env_bin = os.environ.get("CODEX_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    which_bin = shutil.which("codex")
    if which_bin and Path(which_bin).is_file():
        return which_bin
    for candidate in (
        "/opt/homebrew/bin/codex",
        "/Applications/ChatGPT.app/Contents/Resources/codex",
        "/usr/local/bin/codex",
        "/Applications/Codex.app/Contents/Resources/codex",
        str(Path.home() / ".local/bin/codex"),
    ):
        if Path(candidate).is_file():
            return candidate
    return "codex"


def read_context_file(arg):
    if arg.startswith("gs://"):
        print(
            f"[openai-business] WARNING: gs:// URIs are not directly attached; skipping: {arg}",
            file=sys.stderr,
        )
        return None

    path = Path(arg)
    if not path.is_file():
        print(
            f"[openai-business] WARNING: not a local file, skipping: {arg}",
            file=sys.stderr,
        )
        return None

    content = path.read_text(encoding="utf-8", errors="replace").strip()
    if not content:
        print(f"[openai-business] WARNING: empty file, skipping: {arg}", file=sys.stderr)
        return None

    print(f"[openai-business] Attached local file: {arg}", file=sys.stderr)
    return f"\n\n--- Attached file: {path.name} ---\n{content}"


def build_input_text(prompt, context_blocks):
    context_text = "".join(context_blocks)
    return context_text + "\n\n" + prompt


def record_prompt(input_text):
    game_id = os.environ.get("GAME_ID")
    filename = f"full_prompt_{game_id}.md" if game_id else "full_prompt.md"
    try:
        Path(filename).write_text(input_text, encoding="utf-8")
    except Exception as exc:
        print(f"[openai-business] WARNING: Failed to write {filename}: {exc}", file=sys.stderr)


def normalize_model(model_name: str) -> str:
    cleaned = model_name.strip().lower().replace(" ", "-").replace('"', "").replace("'", "")
    if "astra" in cleaned or "6.0" in cleaned or "gpt-6" in cleaned or "6-1" in cleaned or "6.1" in cleaned:
        return "gpt-6-astra"
    if "sol" in cleaned or "5.6-sol" in cleaned:
        return "gpt-5.6-sol"
    if "luna" in cleaned or "5.6-luna" in cleaned:
        return "gpt-5.6-luna"
    if "terra" in cleaned or "5.6-terra" in cleaned:
        return "gpt-5.6-terra"
    return model_name.strip()


def model_candidates():
    configured_candidates = os.environ.get("OPENAI_MODEL_CANDIDATES", "")
    if configured_candidates.strip():
        return [
            normalize_model(model)
            for model in configured_candidates.split(",")
            if model.strip()
        ]

    configured_model = os.environ.get("OPENAI_MODEL", "").strip()
    candidates = ([normalize_model(configured_model)] if configured_model else []) + list(DEFAULT_MODELS)
    return list(dict.fromkeys(candidates))


def normalize_reasoning_effort(val: str) -> str:
    effort = (val or "high").strip().lower()
    if effort in ("h", "hi", "high"):
        return "high"
    if effort in ("m", "med", "medium"):
        return "medium"
    if effort in ("l", "low"):
        return "low"
    if effort in ("min", "minimal"):
        return "minimal"
    if effort in ("xh", "xhigh"):
        return "xhigh"
    if effort in ("max",):
        return "high"
    if effort in ("none", "off", "disabled"):
        return "none"
    return "high"


def rough_token_estimate(text):
    return max(1, (len(text) + 3) // 4)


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
        print("Usage: python3 openai-business.py <prompt> [context-file ...]", file=sys.stderr)
        return 2

    load_dotenv(REPO_DIR / ".env.local")
    load_dotenv(REPO_DIR / ".env")

    codex_bin = find_codex_bin()
    if not shutil.which(codex_bin) and not Path(codex_bin).is_file():
        print(
            f"[openai-business] ERROR: Codex CLI binary '{codex_bin}' not found. "
            "Ensure codex is installed and accessible.",
            file=sys.stderr,
        )
        return 1

    prompt = sys.argv[1]
    context_blocks = []
    for arg in sys.argv[2:]:
        block = read_context_file(arg)
        if block:
            context_blocks.append(block)

    input_text = build_input_text(prompt, context_blocks)
    record_prompt(input_text)
    print(
        "[openai-business] Input size before hosted tools: "
        f"{len(input_text):,} chars (~{rough_token_estimate(input_text):,} tokens rough estimate)",
        file=sys.stderr,
    )

    timeout = float(os.environ.get("OPENAI_TIMEOUT", "900"))
    reasoning_effort = normalize_reasoning_effort(os.environ.get("OPENAI_REASONING_EFFORT", "high"))
    use_web_search = os.environ.get("OPENAI_ENABLE_WEB_SEARCH", "1") != "0"
    web_search_mode = "live" if use_web_search else "disabled"

    # Save JSON Schema to a temporary file for --output-schema enforcement
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as schema_file:
        json.dump(PREDICTION_SCHEMA, schema_file)
        schema_path = schema_file.name

    combined_input = (
        f"{SYSTEM_INSTRUCTIONS}\n\n"
        f"User Request & Context Data:\n"
        f"{input_text}"
    )

    prediction = None
    model_used = None
    last_error = None

    try:
        for model in model_candidates():
            print(f"[openai-business] Invoking Codex CLI with model: {model} (reasoning: {reasoning_effort}, search: {web_search_mode})", file=sys.stderr)
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as out_file:
                out_path = out_file.name

            cmd = [
                codex_bin,
                "exec",
                "-m",
                model,
                "-c",
                f"model_reasoning_effort={reasoning_effort}",
                "-c",
                f'web_search="{web_search_mode}"',
                "--ephemeral",
                "--dangerously-bypass-approvals-and-sandbox",
                "--output-schema",
                schema_path,
                "-o",
                out_path,
            ]

            try:
                proc = subprocess.run(
                    cmd,
                    input=combined_input,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=timeout,
                )

                parsed_json = None
                # Check output file first
                if Path(out_path).is_file():
                    out_content = Path(out_path).read_text(encoding="utf-8", errors="replace").strip()
                    if out_content:
                        try:
                            parsed_json = json.loads(out_content)
                        except json.JSONDecodeError:
                            m = re.search(r"\{.*\}", out_content, re.DOTALL)
                            if m:
                                try:
                                    parsed_json = json.loads(m.group(0))
                                except json.JSONDecodeError:
                                    pass

                # Fallback to checking stdout if output file was empty
                if not parsed_json and proc.stdout:
                    m = re.search(r"\{.*\}", proc.stdout, re.DOTALL)
                    if m:
                        try:
                            parsed_json = json.loads(m.group(0))
                        except json.JSONDecodeError:
                            pass

                if proc.returncode == 0 and isinstance(parsed_json, dict) and "analysis" in parsed_json:
                    prediction = parsed_json
                    model_used = model
                    mark_codex_working()
                    break
                else:
                    err_msg = proc.stderr.strip() or proc.stdout.strip() or f"Process exited with code {proc.returncode}"
                    print(f"[openai-business] WARNING: {model} failed ({err_msg}); checking next step.", file=sys.stderr)
                    last_error = err_msg

                    if is_rate_limit_error(err_msg):
                        print(f"[openai-business] 429 Rate limit detected on {model}. Attempting account rotation...", file=sys.stderr)
                        rotated = handle_rate_limit(error_text=err_msg, model=model)
                        if rotated:
                            print(f"[openai-business] Rotated to fresh account; retrying {model}...", file=sys.stderr)
                            # Retry this model with the new account
                            try:
                                retry_proc = subprocess.run(
                                    cmd,
                                    input=combined_input,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE,
                                    text=True,
                                    timeout=timeout,
                                )
                                if Path(out_path).is_file():
                                    retry_content = Path(out_path).read_text(encoding="utf-8", errors="replace").strip()
                                    if retry_content:
                                        try:
                                            retry_json = json.loads(retry_content)
                                            if isinstance(retry_json, dict) and "analysis" in retry_json:
                                                prediction = retry_json
                                                model_used = model
                                                mark_codex_working()
                                                break
                                        except json.JSONDecodeError:
                                            pass
                                if not prediction and retry_proc.stdout:
                                    m = re.search(r"\{.*\}", retry_proc.stdout, re.DOTALL)
                                    if m:
                                        try:
                                            retry_json = json.loads(m.group(0))
                                            if isinstance(retry_json, dict) and "analysis" in retry_json:
                                                prediction = retry_json
                                                model_used = model
                                                mark_codex_working()
                                                break
                                        except json.JSONDecodeError:
                                            pass
                            except Exception as retry_exc:
                                print(f"[openai-business] WARNING: Retry after account rotation failed: {retry_exc}", file=sys.stderr)
                        else:
                            print("[openai-business] No alternate Codex account available; stopping candidate loop.", file=sys.stderr)
                            break

            except subprocess.TimeoutExpired:
                print(f"[openai-business] WARNING: {model} timed out after {timeout}s; trying next model.", file=sys.stderr)
                last_error = f"Timeout after {timeout}s"
            except Exception as exc:
                err_str = str(exc)
                print(f"[openai-business] WARNING: {model} encountered error: {err_str}; trying next model.", file=sys.stderr)
                last_error = err_str
                if is_rate_limit_error(err_str):
                    handle_rate_limit(error_text=err_str, model=model)

            finally:
                try:
                    Path(out_path).unlink(missing_ok=True)
                except Exception:
                    pass

    finally:
        try:
            Path(schema_path).unlink(missing_ok=True)
        except Exception:
            pass

    if not prediction or not model_used:
        print(f"[openai-business] ERROR: all model candidates failed via Codex CLI: {last_error}", file=sys.stderr)
        return 1

    print(f"[openai-business] Model used (via Codex CLI): {model_used}", file=sys.stderr)
    full_response = build_response_text(prediction)

    print(full_response, end="", flush=True)

    # Write output to answer_approval.html and last_model_used.txt in script dir and cwd
    for target_dir in {BASE_DIR, Path.cwd()}:
        out_file_path = target_dir / "answer_approval.html"
        try:
            out_file_path.write_text(full_response, encoding="utf-8")
            print(f"[openai-business] Written to {out_file_path}", file=sys.stdout)
        except Exception as exc:
            print(f"[openai-business] WARNING: Failed to write {out_file_path}: {exc}", file=sys.stderr)

        model_file_path = target_dir / "last_model_used.txt"
        try:
            model_file_path.write_text(model_used, encoding="utf-8")
        except Exception as exc:
            print(f"[openai-business] WARNING: Failed to write {model_file_path}: {exc}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(generate())
