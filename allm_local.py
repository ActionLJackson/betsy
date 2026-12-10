#!/usr/bin/env python3
"""
allm.py — Query a local AnythingLLM instance via its OpenAI-compatible API.

Usage:
  python3 allm.py <MATCH_NAME> [--model <model>] [--splits-dir <path>]
                               [--no-splits] [--include-only <file> ...]
                               [--exclude-files <file> ...]

Examples:
  python3 allm.py "Lakers vs Celtics"
  python3 allm.py "Lakers vs Celtics" --include-only NBA.md
  python3 allm.py "Lakers vs Celtics" --no-splits
"""

import sys
import os
import glob
import json
import argparse

from venv_python import is_allm_paused

if is_allm_paused():
    print("[allm_local] PAUSED: Local AnythingLLM queries are paused (security hold). Set ALLOW_ALLM=1 to re-enable.", file=sys.stderr)
    sys.exit(42)

from openai import OpenAI

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
ALLM_HOST  = "http://localhost:3001"
API_KEY    = "ZH09DE4-V8CM8CX-MPXBFCY-HZQSJE1"

DEFAULT_SPLITS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "todays_splits")
DEFAULT_EXCLUDE    = ["vsin.picks.md", "errors.md", "run.log.errors.md",
                      "TEN.md", "CBASE.md", "UFC.md", "SOCCER.md"]

client = OpenAI(
    base_url=f"{ALLM_HOST}/api/v1/openai",
    api_key=API_KEY,
)

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
parser = argparse.ArgumentParser(description="Query local AnythingLLM instance")
parser.add_argument("match_name",       help="Match to analyze, e.g. 'Lakers vs Celtics'")
parser.add_argument("--model",          default="my-workspace",
                                        help="AnythingLLM workspace slug to use as 'model' (default: my-workspace)")
parser.add_argument("--splits-dir",     default=DEFAULT_SPLITS_DIR,
                                        help="Directory of *.md splits files to inline as context")
parser.add_argument("--exclude-files",  default=DEFAULT_EXCLUDE, nargs="*",
                                        help="Filenames to exclude from context")
parser.add_argument("--include-only",   default=None, nargs="*",
                                        help="Only include these filenames from splits dir")
parser.add_argument("--no-splits",      action="store_true",
                                        help="Skip auto-loading splits files")
args = parser.parse_args()


# ---------------------------------------------------------------------------
# Load splits MD files as context (same pattern as ollama_query.py)
# ---------------------------------------------------------------------------
def load_splits(splits_dir: str, exclude: list, include_only: list | None) -> str:
    if include_only:
        md_files = [
            os.path.join(splits_dir, fn) if not os.path.isabs(fn) else fn
            for fn in include_only
        ]
    else:
        md_files = sorted(glob.glob(os.path.join(splits_dir, "*.md")))

    parts = []
    for path in md_files:
        if os.path.basename(path) in exclude:
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                parts.append(f"### {os.path.basename(path)}\n{f.read()}")
        except Exception as e:
            print(f"[allm] WARNING: Could not read {path}: {e}")

    if parts:
        print(f"[allm] Loaded {len(parts)} splits file(s) as context.")
        return (
            "I am including today's betting splits files below as supporting context:\n\n"
            + "\n\n".join(parts)
        )
    print(f"[allm] No *.md files found in {splits_dir}; sending prompt only.")
    return ""


# ---------------------------------------------------------------------------
# Prompt builder
# ---------------------------------------------------------------------------
def build_prompt(match_name: str, context_block: str) -> str:
    ctx_section = f"\n\n---\n\n{context_block}" if context_block else ""
    return f"""You are an expert sports analytics predictor and handicapper. Your task is to analyze the provided context regarding a sports match and provide a comprehensive, highly structured output.

**MATCH:** [{match_name}]

**BETTING SPLIT DATA**
Call your web scraping tool to find the betting splits from these sites. You should already have necessary cookies saved.
https://data.vsin.com/betting-splits/
https://pregame.com/game-center/?t=2
{ctx_section}

**INSTRUCTIONS FOR ANALYSIS:**
1.  **Fundamental & Derivative Analysis:** Based on the provided context, synthesize the core fundamental handicaps. Evaluate whether an implied team total (Over/Under) or 1H/First 5 Innings wager provides better value than the full game line (or for Tennis, evaluate Set Spread +1.5/-1.5).
2.  **Prediction/Pick:** State a clear prediction (e.g., "Home Team Win," "Over 2.5 Goals," or "Draw").
3.  **Evidence Scoring:** Assign a score from 1 (Weak/Speculative) to 10 (Overwhelming Evidence).
4.  **Justification:** Write a detailed, objective justification for the score and the pick, citing specific evidence from the provided context.

**REQUIRED OUTPUT FORMAT:**
You must respond ONLY in a single JSON object following this schema:
{{
    "match_name": "...",
    "prediction": "...",
    "evidence_score": 0,
    "justification": "..."
}}"""


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    context_block = ""
    if not args.no_splits:
        context_block = load_splits(args.splits_dir, args.exclude_files, args.include_only)

    prompt = build_prompt(args.match_name, context_block)
    print(f"[allm] Sending prompt ({len(prompt)} chars) to {ALLM_HOST} (model: {args.model}) …")

    try:
        response = client.chat.completions.create(
            model=args.model,
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as e:
        print(f"[allm] ERROR: API call failed: {e}")
        sys.exit(1)

    raw = response.choices[0].message.content.strip()

    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        result = {"raw_response": raw}

    print(json.dumps(result, indent=2))
