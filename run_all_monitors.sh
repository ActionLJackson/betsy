#!/usr/bin/env bash
# A quick bash script to run the major monitor scripts locally

set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=./betsy_venv_python.sh
source "${REPO_DIR}/betsy_venv_python.sh"
cd "${REPO_DIR}"

echo "=== Running DraftKings Monitor ==="
"$PYTHON_BIN" monitor_dk_all.py print

echo "=== Running Circa Monitor ==="
"$PYTHON_BIN" monitor_circa_all.py print

# Note: monitor_sbd_all.py does not accept a positional "print" argument,
# so we run it directly (which prints update status by default).
echo "=== Running SportsBettingDime Monitor ==="
"$PYTHON_BIN" monitor_sbd_all.py
"$PYTHON_BIN" mdconvert.py
