#!/usr/bin/env python3
import os
import sys

from google import genai
from google.genai import types


def load_dotenv(path):
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def generate():
    repo_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    load_dotenv(os.path.join(repo_dir, ".env.local"))
    load_dotenv(os.path.join(repo_dir, ".env"))

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        print(
            "[gemini-free] ERROR: GEMINI_API_KEY or GOOGLE_API_KEY is not set.",
            file=sys.stderr,
        )
        return 1

    client = genai.Client(api_key=api_key)
    model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")

    parts = [types.Part.from_text(text=sys.argv[1])]

    for arg in sys.argv[2:]:
        if arg.startswith("gs://"):
            parts.append(types.Part.from_uri(file_uri=arg, mime_type="text/markdown"))
            print(f"[gemini-free] Attached GCS URI: {arg}", file=sys.stderr)
        elif os.path.isfile(arg):
            with open(arg, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read().strip()
            if content:
                parts.append(
                    types.Part.from_text(
                        text=f"\n\n--- Attached: {os.path.basename(arg)} ---\n{content}"
                    )
                )
                print(f"[gemini-free] Attached local file: {arg}", file=sys.stderr)
            else:
                print(f"[gemini-free] WARNING: empty file, skipping: {arg}", file=sys.stderr)
        else:
            print(
                f"[gemini-free] WARNING: not a gs:// URI or local file, skipping: {arg}",
                file=sys.stderr,
            )

    contents = [
        types.Content(
            role="user",
            parts=parts,
        ),
    ]
    tools = [
        types.Tool(
            googleSearch=types.GoogleSearch(),
        ),
    ]
    generate_content_config = types.GenerateContentConfig(
        thinking_config=types.ThinkingConfig(
            thinking_level="HIGH",
        ),
        tools=tools,
    )

    output_parts = []
    for chunk in client.models.generate_content_stream(
        model=model,
        contents=contents,
        config=generate_content_config,
    ):
        if text := chunk.text:
            print(text, end="", flush=True)
            output_parts.append(text)

    full_response = "".join(output_parts)
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "answer_approval.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(full_response)
    print(f"[gemini-free] Written to {out_path}", file=sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(generate())
