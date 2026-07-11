#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

from openai import OpenAI


BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
DEFAULT_MODELS = ("gpt-5.6-sol", "gpt-5.6-luna", "gpt-5.6-terra")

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
def build_input(input_text):
    game_id = os.environ.get("GAME_ID")
    filename = f"full_prompt_{game_id}.md" if game_id else "full_prompt.md"
    try:
        Path(filename).write_text(input_text, encoding="utf-8")
    except Exception as exc:
        print(f"[openai-business] WARNING: Failed to write {filename}: {exc}", file=sys.stderr)
    return [
        {
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": input_text
                }
            ],
        }
    ]


def supports_reasoning(model):
    return model.startswith("o") or model.startswith("gpt-5")


def model_candidates():
    configured_candidates = os.environ.get("OPENAI_MODEL_CANDIDATES", "")
    if configured_candidates.strip():
        return [
            model.strip()
            for model in configured_candidates.split(",")
            if model.strip()
        ]

    configured_model = os.environ.get("OPENAI_MODEL", "").strip()
    candidates = ([configured_model] if configured_model else []) + list(DEFAULT_MODELS)
    return list(dict.fromkeys(candidates))


def rough_token_estimate(text):
    # A cheap preflight sanity check; the API's usage field is authoritative after a run.
    return max(1, (len(text) + 3) // 4)


def usage_value(usage, name):
    if usage is None:
        return None
    if isinstance(usage, dict):
        return usage.get(name)
    return getattr(usage, name, None)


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

    if not os.environ.get("OPENAI_API_KEY"):
        print(
            "[openai-business] ERROR: OPENAI_API_KEY is not set. Add it to .env.local or the environment.",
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
    print(
        "[openai-business] Input size before hosted tools: "
        f"{len(input_text):,} chars (~{rough_token_estimate(input_text):,} tokens rough estimate)",
        file=sys.stderr,
    )

    timeout = float(os.environ.get("OPENAI_TIMEOUT", "900"))
    truncation = os.environ.get("OPENAI_TRUNCATION", "auto").strip()
    requested_max_output_tokens = int(os.environ.get("OPENAI_MAX_OUTPUT_TOKENS", "8000"))
    max_output_tokens = requested_max_output_tokens
    output_token_cap = int(os.environ.get("OPENAI_OUTPUT_TOKEN_CAP", "20000"))
    if max_output_tokens > output_token_cap:
        print(
            "[openai-business] WARNING: "
            f"OPENAI_MAX_OUTPUT_TOKENS={requested_max_output_tokens:,} is too high for this JSON output; "
            f"capping to {output_token_cap:,}.",
            file=sys.stderr,
        )
        max_output_tokens = output_token_cap
    use_web_search = os.environ.get("OPENAI_ENABLE_WEB_SEARCH", "1") != "0"

    client = OpenAI(timeout=timeout)
    request = {
        "instructions": (
            "If the play is within 8 hours of start time, you can use the combined betting split data as a basis to discover whether the selection is a sharp play: for tennis matches the tournament name with the tournament section and look to the rightmost column to compare the handle and ticket to see if it's a sharp bet or not, but takin into acount the whole picture with all data sources like pikkit, dk, and circa" 
            "Betting split data will be found in the attached local markdown splits files."
            "Dig deep and try to find some good hidden advantages for both sides of the bet in question" 
            "If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the very end of the output text." 
            "If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. "
            "Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks!"
            "Also, if you strongly agree or disagree with a play, at the end of the analysis also rank it on a scale of 0-10, with 10 being the strongest agreement, and 1 being the strongest disagreement." 
            "You can use fractions to be more precise, for exampe, I would expect any bets that you strongly agree with would rank at a minimum of 7.5 on this scale, and a strong disagreement as a 2.5 or lower. "
            "Lastly, if the player or team in question has a strong recent revenge narrative, or it's a starters birthday on the team, consider this a strong factor, but it has be their exact birthday, not week or month."
            "Use the user's bet splits markdown and see if all stars align amonst sites if available in the attached markdown context files, and web search when useful for latest injuries and chatter. Be direct about uncertainty. "
            "Only choose MAD_GOOD_BET when you strongly agree the bet is valuable, and only choose VERY_BAD_BET when you strongly prefer the opposite side. "
        ),
        "input": build_input(input_text),
        "reasoning": {"effort": os.environ.get("OPENAI_REASONING_EFFORT", "medium")},
        "max_output_tokens": max_output_tokens,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "bet_prediction",
                "strict": True,
                "schema": PREDICTION_SCHEMA,
            }
        },
    }
    if truncation:
        request["truncation"] = truncation
    if use_web_search:
        request["tools"] = [
            {
                "type": "web_search",
                "search_context_size": os.environ.get("OPENAI_SEARCH_CONTEXT_SIZE", "medium"),
                "user_location": {
                    "type": "approximate",
                    "country": "US",
                    "timezone": "America/New_York",
                },
            }
        ]
        request["tool_choice"] = "auto"

    response = None
    model_used = None
    last_error = None
    for model in model_candidates():
        model_request = dict(request)
        model_request["model"] = model
        if not supports_reasoning(model):
            model_request.pop("reasoning", None)

        print(f"[openai-business] Trying model: {model}", file=sys.stderr)
        try:
            response = client.responses.create(**model_request)
        except Exception as exc:
            if use_web_search:
                print(
                    f"[openai-business] WARNING: {model} web-search request failed; "
                    f"retrying without web search: {exc}",
                    file=sys.stderr,
                )
                model_request.pop("tools", None)
                model_request.pop("tool_choice", None)
                try:
                    response = client.responses.create(**model_request)
                except Exception as retry_exc:
                    last_error = retry_exc
                    response = None
            else:
                last_error = exc

        if response is not None:
            model_used = model
            break

        print(f"[openai-business] WARNING: {model} failed; trying next model.", file=sys.stderr)

    if response is None or model_used is None:
        print(f"[openai-business] ERROR: all model candidates failed: {last_error}", file=sys.stderr)
        return 1

    print(f"[openai-business] Model used: {model_used}", file=sys.stderr)

    raw_text = (response.output_text or "").strip()
    usage = getattr(response, "usage", None)
    input_tokens = usage_value(usage, "input_tokens")
    output_tokens = usage_value(usage, "output_tokens")
    total_tokens = usage_value(usage, "total_tokens")
    if input_tokens is not None or output_tokens is not None or total_tokens is not None:
        print(
            "[openai-business] Usage: "
            f"input={input_tokens}, output={output_tokens}, total={total_tokens}",
            file=sys.stderr,
        )
    try:
        prediction = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        print(f"[openai-business] ERROR: OpenAI returned non-JSON output: {exc}", file=sys.stderr)
        print(raw_text, file=sys.stderr)
        return 1
    full_response = build_response_text(prediction)

    print(full_response, end="", flush=True)
    out_path = BASE_DIR / "answer_approval.html"
    out_path.write_text(full_response, encoding="utf-8")
    print(f"[openai-business] Written to {out_path}", file=sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(generate())
