#!/usr/bin/env python3
"""
build_splits_model.py — Build a daily Ollama model with today's splits baked in.

Usage:
  python3 build_splits_model.py [--base-model <model>] [--splits-dir <path>]
                                 [--model-name <name>] [--num-ctx <int>]
                                 [--exclude-files <f1> <f2> ...]

This generates a Modelfile that:
  1. Inherits from a base Ollama model (default: llama3)
  2. Sets num_ctx to avoid truncation (default: 32768)
  3. Bakes today's splits .md files into the SYSTEM prompt

Then it runs:
  ollama create <model-name> -f <Modelfile>

After that, ollama_query.py can be called with --no-splits and --model <model-name>
so only the bet question is sent in the user turn.

Run once each morning after upload_splits_to_drive.py has refreshed todays_splits/.
"""

import os
import sys
import glob
import argparse
import subprocess
from datetime import date

from venv_python import is_ollama_paused

if is_ollama_paused():
    print("[build] PAUSED: Local Ollama model builds are paused (security hold). Set ALLOW_OLLAMA=1 to re-enable.", file=sys.stderr)
    sys.exit(42)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
parser = argparse.ArgumentParser(
    description="Build a daily Ollama model with splits baked into SYSTEM prompt"
)
parser.add_argument("--base-model",  default="llama3",
                    help="Base Ollama model to extend (default: llama3)")
parser.add_argument("--splits-dir",
                    default=os.path.join(SCRIPT_DIR, "todays_splits"),
                    help="Directory of *.md splits files (default: ./todays_splits)")
parser.add_argument("--model-name",  default=f"betsy-splits-{date.today()}",
                    help="Name for the new model (default: betsy-splits-YYYY-MM-DD)")
parser.add_argument("--num-ctx",     type=int, default=32768,
                    help="Context window size (default: 32768)")
parser.add_argument("--exclude-files", nargs="*",
                    default=["vsin.picks.md", "errors.md", "run.log.errors.md",
                             "TEN.md", "CBASE.md", "UFC.md", "SOCCER.md"],
                    help="Filenames to exclude from the SYSTEM prompt")
parser.add_argument("--modelfile",   default=os.path.join(SCRIPT_DIR, "Modelfile.splits"),
                    help="Path to write the generated Modelfile")
parser.add_argument("--dry-run",     action="store_true",
                    help="Generate the Modelfile but don't run ollama create")
args = parser.parse_args()

# ---------------------------------------------------------------------------
# Load splits files
# ---------------------------------------------------------------------------
exclude = set(args.exclude_files)
md_files = sorted(glob.glob(os.path.join(args.splits_dir, "*.md")))
parts = []
for path in md_files:
    if os.path.basename(path) in exclude:
        print(f"[build] Skipping excluded file: {os.path.basename(path)}")
        continue
    try:
        with open(path, "r", encoding="utf-8") as f:
            parts.append(f"### {os.path.basename(path)}\n{f.read()}")
    except Exception as e:
        print(f"[build] WARNING: Could not read {path}: {e}")

if not parts:
    print(f"[build] ERROR: No splits files found in {args.splits_dir}")
    sys.exit(1)

print(f"[build] Loaded {len(parts)} splits file(s).")

splits_text = "\n\n".join(parts)
system_prompt = (
    "You are an expert sports betting analyst with 20+ years of experience. "
    "The following are today's betting splits data files. Use them as supporting "
    "context when evaluating any bet the user asks about.\n\n"
    + splits_text
)

# ---------------------------------------------------------------------------
# Write Modelfile
# ---------------------------------------------------------------------------
modelfile_content = f"""FROM {args.base_model}

PARAMETER num_ctx {args.num_ctx}

SYSTEM \"\"\"
{system_prompt}
\"\"\"
"""

with open(args.modelfile, "w", encoding="utf-8") as f:
    f.write(modelfile_content)

total_chars = len(system_prompt)
print(f"[build] Modelfile written to: {args.modelfile}")
print(f"[build] System prompt size: {total_chars:,} chars (~{total_chars // 4:,} tokens)")
print(f"[build] Context window: {args.num_ctx:,} tokens")

if args.dry_run:
    print("[build] --dry-run: skipping ollama create.")
    print(f"[build] To build manually: ollama create {args.model_name} -f {args.modelfile}")
    sys.exit(0)

# ---------------------------------------------------------------------------
# Run ollama create
# ---------------------------------------------------------------------------
print(f"[build] Running: ollama create {args.model_name} -f {args.modelfile}")
result = subprocess.run(
    ["ollama", "create", args.model_name, "-f", args.modelfile],
    capture_output=False,   # stream output live
)

if result.returncode != 0:
    print(f"[build] ERROR: ollama create failed (exit {result.returncode})")
    sys.exit(result.returncode)

print(f"\n[build] ✓ Model '{args.model_name}' ready.")
print(f"[build] Query it with:")
print(f"  python3 ollama_query.py approval.html \"<your prompt>\" --model {args.model_name} --no-splits")
