#!/usr/bin/env bash
set -euo pipefail

CHROME_BIN="${CHROME_BIN:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
GEMINI_PROFILE_ROOT="${GEMINI_PROFILE_ROOT:-${HOME}/.betsy-gemini-chrome}"
DEFAULT_CHROME_USER_DATA_DIR="${HOME}/Library/Application Support/Google/Chrome"

if [[ ! -x "$CHROME_BIN" ]]; then
  echo "Google Chrome was not found at: $CHROME_BIN" >&2
  exit 1
fi

FORCE_SYNC=0
if [[ "${1:-}" == "--sync" || "${1:-}" == "--force-sync" || "${1:-}" == "-f" ]]; then
  FORCE_SYNC=1
fi

sync_profile_from_chrome() {
  local src_profile="$1"
  local target_dir="$2"
  local force="${3:-0}"

  if [[ ! -d "$DEFAULT_CHROME_USER_DATA_DIR/$src_profile" ]]; then
    echo "Warning: Source Chrome profile '$src_profile' not found in $DEFAULT_CHROME_USER_DATA_DIR" >&2
    return 0
  fi

  if [[ "$force" -eq 1 || ! -f "$target_dir/Default/Preferences" ]]; then
    echo "Syncing saved Chrome profile '$src_profile' into $target_dir/Default..."
    mkdir -p "$target_dir/Default"
    if [[ -f "$DEFAULT_CHROME_USER_DATA_DIR/Local State" ]]; then
      cp -f "$DEFAULT_CHROME_USER_DATA_DIR/Local State" "$target_dir/Local State"
    fi
    rsync -a \
      --exclude="*Cache*" \
      --exclude="Cache*" \
      --exclude="Service Worker" \
      --exclude="GPUCache*" \
      "$DEFAULT_CHROME_USER_DATA_DIR/$src_profile/" "$target_dir/Default/"
  fi
}

launch_profile() {
  local label="$1"
  local port="$2"
  local data_dir="$3"
  local src_profile="$4"
  local profile_directory="${5:-Default}"
  local normalized_data_dir="${data_dir%/}"

  if curl --silent --fail --max-time 1 "http://127.0.0.1:${port}/json/version" >/dev/null; then
    echo "Reusing $label on port $port"
    return
  fi

  if [[ "$normalized_data_dir" == "$DEFAULT_CHROME_USER_DATA_DIR" ]]; then
    echo "Cannot remote-debug Chrome's default user data directory directly while Chrome is running: $data_dir" >&2
    echo "Syncing to dedicated profile root instead." >&2
    data_dir="$GEMINI_PROFILE_ROOT/$label"
  fi

  sync_profile_from_chrome "$src_profile" "$data_dir" "$FORCE_SYNC"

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
  echo "Started $label on port $port using $data_dir ($profile_directory)"
}

launch_profile \
  "Joe" \
  9225 \
  "${GEMINI_JOE_USER_DATA_DIR:-$GEMINI_PROFILE_ROOT/Joe}" \
  "${GEMINI_JOE_SRC_PROFILE:-Profile 1}" \
  "${GEMINI_JOE_PROFILE_DIRECTORY:-Default}"

launch_profile \
  "Joey" \
  9223 \
  "${GEMINI_JOEY_USER_DATA_DIR:-$GEMINI_PROFILE_ROOT/Joey}" \
  "${GEMINI_JOEY_SRC_PROFILE:-Profile 2}" \
  "${GEMINI_JOEY_PROFILE_DIRECTORY:-Default}"

launch_profile \
  "Joseph" \
  9224 \
  "${GEMINI_JOSEPH_USER_DATA_DIR:-$GEMINI_PROFILE_ROOT/Joseph}" \
  "${GEMINI_JOSEPH_SRC_PROFILE:-Default}" \
  "${GEMINI_JOSEPH_PROFILE_DIRECTORY:-Default}"

echo "Gemini Chrome profiles verified and running on ports 9225 (Joe), 9223 (Joey), and 9224 (Joseph)."
