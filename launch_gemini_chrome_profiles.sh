#!/usr/bin/env bash
set -euo pipefail

CHROME_BIN="${CHROME_BIN:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
GEMINI_PROFILE_ROOT="${GEMINI_PROFILE_ROOT:-${HOME}/.betsy-gemini-chrome}"
DEFAULT_CHROME_USER_DATA_DIR="${HOME}/Library/Application Support/Google/Chrome"

if [[ ! -x "$CHROME_BIN" ]]; then
  echo "Google Chrome was not found at: $CHROME_BIN" >&2
  exit 1
fi

launch_profile() {
  local label="$1"
  local port="$2"
  local data_dir="$3"
  local profile_directory="${4:-}"
  local normalized_data_dir="${data_dir%/}"

  if curl --silent --fail --max-time 1 "http://127.0.0.1:${port}/json/version" >/dev/null; then
    echo "Reusing $label on port $port"
    return
  fi

  if [[ "$normalized_data_dir" == "$DEFAULT_CHROME_USER_DATA_DIR" ]]; then
    echo "Cannot remote-debug Chrome's default user data directory: $data_dir" >&2
    echo "Choose an existing non-default Chrome data directory or keep the dedicated default." >&2
    return 1
  fi

  mkdir -p "$data_dir"
  local chrome_args=(
    --remote-debugging-port="$port"
    --user-data-dir="$data_dir"
    --no-first-run
    --new-window
  )
  if [[ -n "$profile_directory" ]]; then
    chrome_args+=(--profile-directory="$profile_directory")
  fi
  chrome_args+=("https://gemini.google.com/app")

  "$CHROME_BIN" "${chrome_args[@]}" >/dev/null 2>&1 &
  echo "Started $label on port $port using $data_dir${profile_directory:+ ($profile_directory)}"
}

launch_profile \
  "Joe" \
  9225 \
  "${GEMINI_JOE_USER_DATA_DIR:-$GEMINI_PROFILE_ROOT/Joe}" \
  "${GEMINI_JOE_PROFILE_DIRECTORY:-}"
launch_profile \
  "Joey" \
  9223 \
  "${GEMINI_JOEY_USER_DATA_DIR:-$GEMINI_PROFILE_ROOT/Joey}" \
  "${GEMINI_JOEY_PROFILE_DIRECTORY:-}"
launch_profile \
  "Joseph" \
  9224 \
  "${GEMINI_JOSEPH_USER_DATA_DIR:-$GEMINI_PROFILE_ROOT/Joseph}" \
  "${GEMINI_JOSEPH_PROFILE_DIRECTORY:-}"

echo "If a selected data directory was not already signed in, sign in once and leave Chrome running."
