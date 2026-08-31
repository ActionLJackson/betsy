#!/usr/bin/env bash
# ==============================================================================
# sports_radar.sh
#
# Sportradar Tennis Start Time & Confirmation Pipeline
# Fetches competitions.json, extracts confirmed start times, and enriches sports.data.
#
# Usage:
#   ./sports_radar.sh                         # Update today, yesterday, and upcoming days
#   ./sports_radar.sh --refresh-unconfirmed   # Check unconfirmed matches tracked in DB
#   ./sports_radar.sh 61449581                # Probe a specific sport_event ID
#   ./sports_radar.sh --dry-run               # Preview matching without DB updates
# ==============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

API_KEY="${SPORTRADAR_API_KEY:-AMTh0SlyFBhhmYqjBZF5sJckf7SAcFSLoR1lMrDj}"

PYTHON_BIN="${SCRIPT_DIR}/.venv/bin/python"
if [ ! -f "$PYTHON_BIN" ]; then
    PYTHON_BIN="python3"
fi

# If first argument looks like a Sportradar event ID (numeric or sr:sport_event:*)
if [[ "$1" =~ ^(sr:sport_event:)?[0-9]+$ ]]; then
    EVENT_ID="$1"
    echo "🎾 Probing single Sportradar event: $EVENT_ID..."
    "$PYTHON_BIN" update_tennis_start_times_sr.py --event-id "$EVENT_ID" --api-key "$API_KEY" "${@:2}"
    exit 0
fi

# Ensure competitions.json is downloaded if missing or older than 7 days
if [ ! -f "competitions.json" ] || [ $(find "competitions.json" -mtime +7 2>/dev/null) ]; then
    echo "📡 Downloading Sportradar competitions.json..."
    curl -s --request GET \
         --url "https://api.sportradar.com/tennis/trial/v3/en/competitions.json?type=singles" \
         --header 'accept: application/json' \
         --header "x-api-key: $API_KEY" > competitions.json
    echo "✅ Saved competitions.json ($(wc -c < competitions.json) bytes)"
fi

# Execute Python Sportradar Tennis Start Time updater
"$PYTHON_BIN" update_tennis_start_times_sr.py --api-key "$API_KEY" "$@"