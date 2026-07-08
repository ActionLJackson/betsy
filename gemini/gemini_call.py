#!/usr/bin/env python3
import sys
import os
from google import genai

def main():
    if len(sys.argv) < 2:
        print("Usage: gemini_call.py <prompt> [files...]", file=sys.stderr)
        sys.exit(1)
        
    prompt = sys.argv[1]
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("Error: GEMINI_API_KEY is not set.", file=sys.stderr)
        sys.exit(1)
        
    combined_prompt = prompt
    for arg in sys.argv[2:]:
        if os.path.isfile(arg):
            with open(arg, "r", encoding="utf-8", errors="replace") as fh:
                content = fh.read().strip()
            if content:
                combined_prompt += f"\n\n--- Attached: {os.path.basename(arg)} ---\n{content}"

    try:
        client = genai.Client(api_key=api_key)
        # Use gemini-2.5-flash as default model, or override via environment variable
        model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        response = client.models.generate_content(
            model=model_name,
            contents=combined_prompt
        )
        print(response.text)
    except Exception as e:
        print(f"Error calling Gemini API: {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
