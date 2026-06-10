#!/usr/bin/env python3
import os
import sys

import google.api_core.exceptions

# Monkeypatch google-api-core exception formatting to handle REST list payloads
orig_format_error = google.api_core.exceptions.format_http_response_error
def patched_format_error(response, method, url, payload=None):
    if isinstance(payload, list):
        print(f"\n[gemini-free] WARNING: API error payload is a list: {payload}", file=sys.stderr)
        if payload and isinstance(payload[0], dict):
            payload = payload[0]
        else:
            payload = {"error": {"message": str(payload)}}
    return orig_format_error(response, method, url, payload)
google.api_core.exceptions.format_http_response_error = patched_format_error

import vertexai
from vertexai.generative_models import GenerativeModel, Part, Tool, Content

from vertex_adc import API_KEY_ENV_VARS, init_vertexai_with_adc


LOG_PREFIX = "gemini-free"


def load_dotenv(path):
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key in API_KEY_ENV_VARS:
                print(
                    f"[{LOG_PREFIX}] Skipping {key} from {os.path.basename(path)}; Vertex AI uses ADC.",
                    file=sys.stderr,
                )
                continue
            os.environ.setdefault(key, value.strip().strip('"').strip("'"))


def generate():
    repo_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    load_dotenv(os.path.join(repo_dir, ".env.local"))
    load_dotenv(os.path.join(repo_dir, ".env"))

    project = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("GCP_PROJECT")
    location = os.environ.get("GOOGLE_CLOUD_LOCATION") or "us-central1"
    init_vertexai_with_adc(vertexai, project, location, LOG_PREFIX)

    # In Vertex AI, gemini-2.5-flash is the standard default model if gemini-3.5-flash is not set/supported.
    model_name = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    parts = [Part.from_text(text=sys.argv[1])]
    combined_prompt = sys.argv[1]

    for arg in sys.argv[2:]:
        if arg.startswith("gs://"):
            parts.append(Part.from_uri(uri=arg, mime_type="text/markdown"))
            print(f"[gemini-free] Attached GCS URI: {arg}", file=sys.stderr)
        elif os.path.isfile(arg):
            with open(arg, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read().strip()
            if content:
                attachment_text = f"\n\n--- Attached: {os.path.basename(arg)} ---\n{content}"
                parts.append(Part.from_text(text=attachment_text))
                combined_prompt += attachment_text
                print(f"[gemini-free] Attached local file: {arg}", file=sys.stderr)
            else:
                print(f"[gemini-free] WARNING: empty file, skipping: {arg}", file=sys.stderr)
        else:
            print(
                f"[gemini-free] WARNING: not a gs:// URI or local file, skipping: {arg}",
                file=sys.stderr,
            )

    game_id = os.environ.get("GAME_ID")
    filename = f"full_prompt_{game_id}.md" if game_id else "full_prompt.md"
    try:
        with open(filename, "w", encoding="utf-8") as fh:
            fh.write(combined_prompt)
    except Exception:
        pass

    contents = [
        Content(
            role="user",
            parts=parts,
        ),
    ]

    # Google Search grounding tool
    tools = [
        Tool.from_dict({"google_search": {}})
    ]

    # Define generation config with thinking budget
    generation_config = {
        "thinking_config": {
            "thinking_budget": 2048
        }
    }

    model = GenerativeModel(model_name)

    output_parts = []
    try:
        response = model.generate_content(
            contents,
            generation_config=generation_config,
            tools=tools,
            stream=True
        )
        for chunk in response:
            if text := chunk.text:
                print(text, end="", flush=True)
                output_parts.append(text)
    except Exception as e:
        err_msg = str(e)
        if "thinking_config" in err_msg or "thinking_budget" in err_msg or "budget" in err_msg:
            print(f"\n[gemini-free] WARNING: model failed with thinking_config. Retrying without thinking config...", file=sys.stderr)
            generation_config.pop("thinking_config", None)
            output_parts = []
            response = model.generate_content(
                contents,
                generation_config=generation_config,
                tools=tools,
                stream=True
            )
            for chunk in response:
                if text := chunk.text:
                    print(text, end="", flush=True)
                    output_parts.append(text)
        else:
            raise e

    full_response = "".join(output_parts)
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "answer_approval.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(full_response)
    print(f"\n[gemini-free] Written to {out_path}", file=sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(generate())
