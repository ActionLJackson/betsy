#!/usr/bin/env bash
set -euo pipefail

CHROME_BIN="${CHROME_BIN:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
GEMINI_PROFILE_ROOT="${GEMINI_PROFILE_ROOT:-${HOME}/.betsy-gemini-chrome}"

if [[ ! -x "$CHROME_BIN" ]]; then
  echo "Google Chrome was not found at: $CHROME_BIN" >&2
  exit 1
fi

launch_profile() {
  local label="$1"
  local port="$2"
  local data_dir="$GEMINI_PROFILE_ROOT/$label"
  mkdir -p "$data_dir"
  "$CHROME_BIN" \
    --remote-debugging-port="$port" \
    --user-data-dir="$data_dir" \
    --no-first-run \
    --new-window \
    "https://gemini.google.com/app" >/dev/null 2>&1 &
  echo "Started $label on port $port using $data_dir"
}

launch_profile "Joe" 9225
launch_profile "Joey" 9223
launch_profile "Joseph" 9224

echo "On first launch, sign each window into its matching Google account, then leave Chrome running."
