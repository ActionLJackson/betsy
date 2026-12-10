#!/usr/bin/env python3
"""
ollama_query.py — Send a prompt to a local Ollama endpoint using the OpenAI library.

Usage:
  python3 ollama_query.py <OUTPUT_FILE> <PROMPT> [--model <model>] [--splits-dir <path>]

  <OUTPUT_FILE>   File to write the raw response to.
                  The answer is also written to answer_<OUTPUT_FILE> (same dir).
  <PROMPT>        Prompt text.  If --splits-dir files are found they are
                  prepended to the prompt as context.
  --model         Ollama model name (default: openclaw)
  --splits-dir    Directory of *.md files to inline as context
                  (default: ./todays_splits)
  --no-splits     Skip auto-loading splits files even if they exist.
  --endpoint      Base URL for the OpenAI-compatible API
                  (default: http://10.0.0.239:50254/v1)

Requirements:
  pip install openai
"""

import sys
import os
import glob
import argparse

from venv_python import is_ollama_paused

if is_ollama_paused():
    print("[ollama] PAUSED: Local Ollama queries are paused (security hold). Set ALLOW_OLLAMA=1 to re-enable.", file=sys.stderr)
    sys.exit(42)

try:
    from openai import OpenAI
except ImportError:
    print("ERROR: openai library not found. Run: pip install openai")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
parser = argparse.ArgumentParser(
    description="Query a local Ollama endpoint (OpenAI-compatible API)"
)
parser.add_argument("output_file", help="File to save the raw response")
parser.add_argument("prompt",      help="Prompt text to send")
parser.add_argument("--model",     default="llama3",
                    help="Ollama model name (default: llama3)")
parser.add_argument("--endpoint",  default="http://10.0.0.239:3000/api/search",
                    help="Ollama API base URL (default: http://10.0.0.239:11434/v1)")
parser.add_argument("--splits-dir",
                    default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                         "todays_splits"),
                    help="Directory of *.md splits files to inline as context")
parser.add_argument("--exclude-files",
                    default=["vsin.picks.md", "errors.md", "run.log.errors.md",
                             "TEN.md", "CBASE.md", "UFC.md", "SOCCER.md"],
                    nargs="*",
                    help="Filenames to exclude from context (space-separated)")
parser.add_argument("--include-only",
                    default=None,
                    nargs="*",
                    help="If set, only include these filenames from splits dir")
parser.add_argument("--no-splits", action="store_true",
                    help="Skip auto-loading splits files")
args = parser.parse_args()

output_file  = args.output_file
prompt_text  = args.prompt
model_name   = args.model
endpoint     = args.endpoint
splits_dir   = args.splits_dir

output_dir   = os.path.dirname(os.path.abspath(output_file))
base_name    = os.path.basename(output_file)
answer_file  = os.path.join(output_dir, "answer_" + base_name)

# ---------------------------------------------------------------------------
# Build context from splits files (if available)
# ---------------------------------------------------------------------------
context_block = ""
if not args.no_splits:
    if args.include_only:
        # Resolve bare filenames to full paths under splits_dir
        md_files = [
            os.path.join(splits_dir, fn) if not os.path.isabs(fn) else fn
            for fn in args.include_only
        ]
    else:
        md_files = sorted(glob.glob(os.path.join(splits_dir, "*.md")))
    if md_files:
        parts = []
        for path in md_files:
            if os.path.basename(path) not in args.exclude_files:
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        parts.append(f"### {os.path.basename(path)}\n{f.read()}")
                except Exception as e:
                    print(f"[ollama] WARNING: Could not read {path}: {e}")
        if parts:
            context_block = (
                "I am including today's betting splits files below as supporting context:\n\n"
                + "\n\n".join(parts)
            )
            print(f"[ollama] Loaded {len(parts)} splits file(s) as context.")
    else:
        print(f"[ollama] No *.md files found in {splits_dir}; sending prompt only.")

if context_block:
    full_prompt = prompt_text + "\n\n---\n\n" + context_block
else:
    full_prompt = prompt_text

# ---------------------------------------------------------------------------
# Query the local Ollama endpoint
# ---------------------------------------------------------------------------
client = OpenAI(
    base_url=endpoint,
    api_key="ollama",   # Ollama doesn't require a real key — any non-empty string works
)

print(f"[ollama] Sending prompt to {endpoint} (model: {model_name}) …")
print(f"[ollama] Prompt ({len(full_prompt)} chars):\n{full_prompt}")

try:
    response = client.chat.completions.create(
        model=model_name,
        messages=[
            {"role": "user", "content": full_prompt},
        ],
    )
except Exception as e:
    print(f"[ollama] ERROR: API call failed: {e}")
    sys.exit(1)

response_text = response.choices[0].message.content or ""
print(f"[ollama] Received {len(response_text)} characters.")

# ---------------------------------------------------------------------------
# Write output files
# ---------------------------------------------------------------------------
with open(answer_file, "w", encoding="utf-8") as f:
    f.write(response_text)
print(f"[ollama] Answer written to: {answer_file}")

with open(output_file, "w", encoding="utf-8") as f:
    f.write(response_text)
print(f"[ollama] Raw response saved to: {output_file}")
