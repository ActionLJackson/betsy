#!/usr/bin/env python3
import sys
import os
from google import genai

DEFAULT_MODEL_CANDIDATES = (
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.1-pro",
    "gemini-3.5-flash",
    "gemma-4-31b-it",
    "gemini-2.5-pro",
)

def parse_csv_env(name):
    value = os.getenv(name, "")
    return [item.strip() for item in value.split(",") if item.strip()]

def dedupe(values):
    seen = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result

def candidate_models():
    explicit = parse_csv_env("GEMINI_MODEL_CANDIDATES")
    configured_default = os.getenv("GEMINI_MODEL", "").strip()
    if explicit:
        return dedupe([configured_default, *explicit])
    if configured_default:
        return dedupe([configured_default, *DEFAULT_MODEL_CANDIDATES])
    return list(DEFAULT_MODEL_CANDIDATES)

def main():
    if len(sys.argv) < 2:
        print("Usage: gemini_call.py <prompt> [files...]", file=sys.stderr)
        sys.exit(1)
        
    prompt = sys.argv[1]
    api_key = os.getenv("GEMINI_API_KEY")
    backup_key = os.getenv("GEMINI_API_KEY2")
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

    current_key = api_key
    client = genai.Client(api_key=current_key)
    errors = []

    for model_name in candidate_models():
        try:
            print(f"[gemini_call] Trying model: {model_name}", file=sys.stderr)
            
            def make_call():
                return client.models.generate_content(
                    model=model_name,
                    contents=combined_prompt
                )
                
            try:
                response = make_call()
            except Exception as e:
                # Check for 429 (Rate Limit) or 500 (Internal Server Error)
                is_retryable = (
                    getattr(e, 'code', None) in (429, 500) or
                    any(err_code in str(e) for err_code in ["429", "500"])
                )
                if is_retryable and backup_key and current_key == api_key:
                    print(f"[gemini_call] Request failed with {e}. Retrying with backup GEMINI_API_KEY2...", file=sys.stderr)
                    current_key = backup_key
                    client = genai.Client(api_key=current_key)
                    response = make_call()
                else:
                    raise e
                    
            text = getattr(response, "text", "") or ""
            if not text.strip():
                raise RuntimeError("empty response text")
            with open("last_model_used.txt", "w", encoding="utf-8") as fh:
                fh.write(model_name + "\n")
            print(text)
            return
        except Exception as e:
            errors.append(f"{model_name}: {e}")
            print(f"[gemini_call] {model_name} failed: {e}", file=sys.stderr)

    print("Error calling Gemini API: all candidate models failed.", file=sys.stderr)
    for error in errors:
        print(f"  - {error}", file=sys.stderr)
    sys.exit(1)

if __name__ == "__main__":
    main()
