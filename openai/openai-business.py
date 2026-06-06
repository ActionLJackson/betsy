#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

from openai import OpenAI


BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
DEFAULT_MODEL = "gpt-5-5"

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


def build_input(prompt, context_blocks):
    context_text = "".join(context_blocks)
    return [
        {
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": prompt + context_text,
                }
            ],
        }
    ]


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

    model = os.environ.get("OPENAI_MODEL", DEFAULT_MODEL)
    timeout = float(os.environ.get("OPENAI_TIMEOUT", "900"))
    max_output_tokens = int(os.environ.get("OPENAI_MAX_OUTPUT_TOKENS", "3000"))
    use_web_search = os.environ.get("OPENAI_ENABLE_WEB_SEARCH", "1") != "0"

    client = OpenAI(timeout=timeout)
    request = {
        "model": model,
        "instructions": (
            "You are a sports betting analyst. Use the user's bet, attached markdown "
            "context files, and web search when useful. Be direct about uncertainty. "
            "Only choose MAD_GOOD_BET when you strongly agree the bet is valuable, "
            "and only choose VERY_BAD_BET when you strongly prefer the opposite side. "
            "Return only JSON matching the schema."
        ),
        "input": build_input(prompt, context_blocks),
        "reasoning": {"effort": os.environ.get("OPENAI_REASONING_EFFORT", "low")},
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
    if use_web_search:
        request["tools"] = [
            {
                "type": "web_search_preview",
                "search_context_size": os.environ.get("OPENAI_SEARCH_CONTEXT_SIZE", "medium"),
                "user_location": {
                    "type": "approximate",
                    "country": "US",
                    "timezone": "America/New_York",
                },
            }
        ]
        request["tool_choice"] = "auto"

    try:
        try:
            response = client.responses.create(**request)
        except Exception as exc:
            if use_web_search:
                print(
                    f"[openai-business] WARNING: web-search request failed, retrying without web search: {exc}",
                    file=sys.stderr,
                )
                request.pop("tools", None)
                request.pop("tool_choice", None)
                response = client.responses.create(**request)
            else:
                raise
    except Exception as exc:
        print(f"[openai-business] ERROR: OpenAI request failed: {exc}", file=sys.stderr)
        return 1

    raw_text = (response.output_text or "").strip()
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
