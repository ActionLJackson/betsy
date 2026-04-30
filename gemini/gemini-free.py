import os
import sys
from google import genai
from google.genai import types


def generate():
    client = genai.Client(
        api_key="AIzaSyBysBQDovCZAptbxwiMp9n-VLfmkgCbvt8",
    )

    model = "gemma-4-31b-it"
    contents = [
        types.Content(
            role="user",
            parts=[
                types.Part.from_text(text=sys.argv[1]),
            ],
        ),
    ]
    tools = [
        types.Tool(googleSearch=types.GoogleSearch(
        )),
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
    print(f"\n[gemini-free] Written to {out_path}", file=sys.stderr)

if __name__ == "__main__":
    generate()