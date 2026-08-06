#!/usr/bin/env python3
import json
import os
import sys
import urllib.request
import urllib.error
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
DEFAULT_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-reasoner")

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

    print(f"[deepseek-r1] Attached local file: {path.name}", file=sys.stderr)
    return f"\n\n--- Attached file: {path.name} ---\n{content}"

def build_input_text(prompt, context_blocks):
    instructions = (
        "CRITICAL HANDICAPPING DIRECTIVE:\n"
        "You MUST base your spread, moneyline, total, and split analysis ON THE ATTACHED GAME CONTEXT BELOW.\n"
        "Do NOT hallucinate or substitute generic consensus lines when exact database lines (DraftKings, Circa, Pikkit, SBD) are provided in the attached context.\n"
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

def call_deepseek_api(input_text, api_key, model="deepseek-reasoner", base_url="https://api.deepseek.com/v1"):
    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}"
    }

    system_instructions = (
        "You are an expert sports handicapper. Analyze betting split data and market lines.\n"
        "Only choose MAD_GOOD_BET when you strongly agree the bet is valuable (confidence >= 7.5), and only choose VERY_BAD_BET when you strongly prefer the opposite side (confidence <= 2.5).\n"
        "You MUST respond ONLY with a valid JSON object matching the schema below. Do not wrap in markdown or backticks.\n"
        f"Schema: {json.dumps(PREDICTION_SCHEMA)}"
    )

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_instructions},
            {"role": "user", "content": input_text}
        ],
        "temperature": 0.3,
        "response_format": {"type": "json_object"}
    }

    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            return json.loads(content)
    except Exception as exc:
        print(f"[deepseek-r1] API error: {exc}", file=sys.stderr)
        return None

def call_gemini_grounded_fallback(input_text):
    try:
        import re
        from google import genai
        from google.genai import types
        print("[deepseek-r1] Using Google Search Grounded fallback (gemini-2.5-flash)...", file=sys.stderr)
        client = genai.Client(vertexai=True, project="project-0d3571c1-0ca7-4d45-9e1", location="us-central1")
        prompt = (
            "You are an expert sports handicapper. Respond ONLY with a valid JSON object matching this schema:\n"
            f"{json.dumps(PREDICTION_SCHEMA)}\n\n"
            f"{input_text}"
        )
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
            ),
        )
        if response.text:
            cleaned = re.sub(r"^```(?:json)?\s*", "", response.text.strip(), flags=re.IGNORECASE)
            cleaned = re.sub(r"\s*```$", "", cleaned)
            return json.loads(cleaned)
    except Exception as exc:
        print(f"[deepseek-r1] Grounded fallback error: {exc}", file=sys.stderr)
    return None

def generate():
    if len(sys.argv) < 2:
        print("Usage: python3 deepseek-r1.py <prompt> [context-file ...]", file=sys.stderr)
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
    api_key = os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("OPENROUTER_API_KEY")
    model = DEFAULT_MODEL
    base_url = "https://api.deepseek.com/v1"

    if os.environ.get("OPENROUTER_API_KEY") and not os.environ.get("DEEPSEEK_API_KEY"):
        base_url = "https://openrouter.ai/api/v1"
        model = os.environ.get("DEEPSEEK_MODEL", "deepseek/deepseek-r1")

    prediction = None
    if api_key:
        print(f"[deepseek-r1] Calling DeepSeek R1 API via {base_url} ({model})...", file=sys.stderr)
        prediction = call_deepseek_api(input_text, api_key, model, base_url)

    if not prediction:
        prediction = call_gemini_grounded_fallback(input_text)

    if not prediction:
        print("[deepseek-r1] ERROR: DeepSeek R1 analysis failed.", file=sys.stderr)
        return 1

    full_response = build_response_text(prediction)
    print(full_response, end="", flush=True)

    out_path = Path.cwd() / "answer_approval.html"
    try:
        out_path.write_text(full_response, encoding="utf-8")
        print(f"[deepseek-r1] Written to {out_path}", file=sys.stdout)
    except Exception as exc:
        print(f"[deepseek-r1] WARNING: Failed to write output file: {exc}", file=sys.stderr)

    return 0

if __name__ == "__main__":
    sys.exit(generate())
