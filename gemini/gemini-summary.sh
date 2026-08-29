#!/usr/bin/env bash
# gemini-summary.sh
# Invokes gemini_summary.py with agy CLI integration

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
REPO_DIR="$(dirname "$DIR")"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if [ -x "$REPO_DIR/.venv/bin/python" ]; then
    PYTHON_BIN="$REPO_DIR/.venv/bin/python"
fi

"$PYTHON_BIN" "$DIR/gemini_summary.py" "$@"
