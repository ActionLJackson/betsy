#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${SCRIPT_DIR}"

load_env_file() {
  local file="$1"
  [ -f "$file" ] || return 0

  while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [ -z "$line" ] && continue
    [[ "$line" == \#* ]] && continue
    [[ "$line" != *=* ]] && continue

    local key="${line%%=*}"
    local value="${line#*=}"
    key="${key#"${key%%[![:space:]]*}"}"
    key="${key%"${key##*[![:space:]]}"}"
    value="${value#"${value%%[![:space:]]*}"}"
    value="${value%"${value##*[![:space:]]}"}"
    value="${value%\"}"
    value="${value#\"}"
    value="${value%\'}"
    value="${value#\'}"

    case "$key" in
      GEMINI_API_KEY|GEMINI_API_KEY2|GEMINI_MODEL|GEMINI_MODEL_CANDIDATES|ANTIGRAVITY_MODEL|AGENTAPI_BIN|AGY_BIN|AGY_MODEL|AGY_EFFORT|AGY_BACKUP_MODEL|AGY_SECOND_BACKUP_MODEL)
        if [ -z "${!key:-}" ]; then
          export "$key=$value"
        fi
        ;;
    esac
  done < "$file"
}

load_env_file "${REPO_DIR}/.env.local"
load_env_file "${REPO_DIR}/.env"
load_env_file "${REPO_DIR}/env.txt"
load_env_file "${SCRIPT_DIR}/.env"

if [ -z "$PYTHON_BIN" ]; then
    if [ -x "${REPO_DIR}/.venv/bin/python" ]; then
        PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
    else
        PYTHON_BIN="python3"
    fi
fi

PICKS_FILE=${1:-"jd_picks.md"}
MESSAGE_ID=${2:-}
CHANNEL=${3:-"player-props"}

SPLITS_DIR="${REPO_DIR}/todays_splits"
mkdir -p "$SPLITS_DIR"
NHL_CTX_FILE="${SPLITS_DIR}/nhl_jd_splits_and_props.md"

# Generate fresh NHL-ONLY splits + Pikkit NHL per-slip prop breakdown (excluding CBB/CFB/NFL/NBA noise)
"${PYTHON_BIN}" -c "
import os, sys, psycopg2
sys.path.insert(0, '${REPO_DIR}')
from splits_helper import generate_nhl_only_jd_splits_and_props_markdown
dsn = os.environ.get('SPORTS_DB_DSN', \"dbname='sports' user='postgres' host='localhost' port='5432'\")
conn = psycopg2.connect(dsn)
conn.autocommit = True
generate_nhl_only_jd_splits_and_props_markdown(conn.cursor(), target_date=os.environ.get('JD_TARGET_DATE') or None, output_path='${NHL_CTX_FILE}')
conn.close()
" 2>/dev/null || true

SPLITS_CONTEXT=""
if [ -f "$NHL_CTX_FILE" ]; then
    SPLITS_CONTEXT=$(cat "$NHL_CTX_FILE")
elif [ -f "$SPLITS_DIR/pikkit_nhl.md" ]; then
    SPLITS_CONTEXT=$(cat "$SPLITS_DIR/pikkit_nhl.md")
fi

JD_PICKS_CONTEXT=""
if [ -f "$PICKS_FILE" ]; then
    JD_PICKS_CONTEXT=$(cat "$PICKS_FILE")
elif [ -f "$SPLITS_DIR/$PICKS_FILE" ]; then
    JD_PICKS_CONTEXT=$(cat "$SPLITS_DIR/$PICKS_FILE")
elif [ -f "jd_picks.html" ]; then
    JD_PICKS_CONTEXT=$(cat "jd_picks.html")
fi

# Build the full prompt
FULL_PROMPT="--- NHL Splits & Pikkit Per-Slip Prop Context ---
$SPLITS_CONTEXT
--- End NHL Context ---
These are Jonathan Davis' best bets for today in NHL:
--- JD Picks Context ---
$JD_PICKS_CONTEXT
--- End Context ---

Extract mainly the 1+ unit plays (sides, totals, period bets, player props, and prop parlays) and research those the most to see if each play is backed by sharp action or contrarian value according to:
1. The NHL-only game betting splits provided from DraftKings (DK), Circa, Pikkit, SportsBettingDime (SBD), and PlayerProps (tickets %, cash/handle %, cash-ticket gap, Pikkit line movement %, and total handle).
2. The Pikkit NHL Per-Slip Player & Game Prop Data provided for each matchup (Over Slips vs Under Slips, Total Tracked Slips, Over %, Top Side, and Over/Under Odds).
It should ONLY look at the NHL game splits and Pikkit NHL prop slip data provided (do NOT reference other sports or Pregame data). Take the game splits seriously when there is a meaningful divergence/gap (e.g. >=15-20% gap between cash/handle and tickets) or strong line movement, and use the Pikkit per-slip prop breakdown to evaluate public crowd concentration vs contrarian value on player props, point parlays, and period totals. Also check general sentiment using trusted NHL handicapping sources and latest injury/goalie news.
If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the very end of the output text.
If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end.
Also rank each analyzed pick on a scale of 0-10 (e.g. 8.5/10) at the end of each section."

# Clean up previous analysis
rm -f answer_approval.html jd_approval.md

# Check if agy CLI executable is available
AGY_BIN="${AGY_BIN:-agy}"
if ! command -v "$AGY_BIN" >/dev/null 2>&1; then
  if [ -x "$HOME/.local/bin/agy" ]; then
    AGY_BIN="$HOME/.local/bin/agy"
  fi
fi

if command -v "$AGY_BIN" >/dev/null 2>&1 || [ -x "$AGY_BIN" ]; then
  echo "Using Antigravity CLI (agy) for JD Gemini analysis..."
  normalize_agy_model() {
    case "$1" in
      gemini-argon-4*|gemini-4-argon*) echo "gemini-4-carbon-high" ;;
      gemini-carbon-4-high) echo "gemini-4-carbon-high" ;;
      gemini-carbon-4-medium) echo "gemini-4-carbon-medium" ;;
      gemini-carbon-4-low) echo "gemini-4-carbon-low" ;;
      gemini-carbon-4) echo "gemini-4-carbon-high" ;;
      *) echo "$1" ;;
    esac
  }

  run_with_timeout() {
    local secs="$1"
    shift
    if command -v timeout >/dev/null 2>&1; then
      timeout --foreground "$secs" "$@" < /dev/null
    elif command -v gtimeout >/dev/null 2>&1; then
      gtimeout --foreground "$secs" "$@" < /dev/null
    else
      "$@" < /dev/null
    fi
  }

  AGY_MODEL="$(normalize_agy_model "${AGY_MODEL:-gemini-4-neon-xhigh}")"
  AGY_EFFORT="${AGY_EFFORT:-xhigh}"
  AGY_BACKUP_MODEL="$(normalize_agy_model "${AGY_BACKUP_MODEL:-gemini-4-carbon-high}")"
  AGY_SECOND_BACKUP_MODEL="$(normalize_agy_model "${AGY_SECOND_BACKUP_MODEL:-gemini-3.8-flash-high}")"
  AGY_PRIMARY_TIMEOUT="${AGY_PRIMARY_TIMEOUT:-420}"
  AGY_BACKUP_TIMEOUT="${AGY_BACKUP_TIMEOUT:-360}"
  USED_MODEL="$AGY_MODEL"

  PRIMARY_EFFORT_ARGS=()
  case "$AGY_MODEL" in
    *-low|*-medium|*-high|*-xhigh|*-max) ;;
    *) PRIMARY_EFFORT_ARGS=(--effort="$AGY_EFFORT") ;;
  esac

  run_with_timeout $((AGY_PRIMARY_TIMEOUT + 15)) "$AGY_BIN" --print "$FULL_PROMPT" --model="$AGY_MODEL" "${PRIMARY_EFFORT_ARGS[@]}" --print-timeout="${AGY_PRIMARY_TIMEOUT}s" --dangerously-skip-permissions > answer_approval.html
  python_exit=$?
  if [ $python_exit -ne 0 ] || [ ! -s answer_approval.html ]; then
    for BACKUP_CANDIDATE in "$AGY_BACKUP_MODEL" "$AGY_SECOND_BACKUP_MODEL"; do
      [ -n "$BACKUP_CANDIDATE" ] || continue
      [ "$BACKUP_CANDIDATE" != "$AGY_MODEL" ] || continue
      echo "Primary/prior model failed (exit code: ${python_exit}). Falling back to '${BACKUP_CANDIDATE}'..."
      USED_MODEL="$BACKUP_CANDIDATE"
      run_with_timeout $((AGY_BACKUP_TIMEOUT + 15)) "$AGY_BIN" --print "$FULL_PROMPT" --model="$BACKUP_CANDIDATE" --print-timeout="${AGY_BACKUP_TIMEOUT}s" --dangerously-skip-permissions > answer_approval.html
      python_exit=$?
      if [ $python_exit -eq 0 ] && [ -s answer_approval.html ]; then
        break
      fi
    done
  fi
  MODEL_LABEL="agy (${USED_MODEL})"
elif [ -n "$GEMINI_API_KEY" ]; then
  echo "Using GEMINI_API_KEY to call Gemini directly..."
  "${PYTHON_BIN}" ./gemini-free.py "$FULL_PROMPT" > answer_approval.html
  python_exit=$?
  MODEL_LABEL="Direct API"
else
  echo "Error: Neither Antigravity CLI (agy) nor GEMINI_API_KEY is configured."
  exit 1
fi

if [ $python_exit -eq 0 ] && [ -f answer_approval.html ]; then
  cp -f answer_approval.html jd_approval.md
  export API_RESPONSE=$(cat jd_approval.md)
  perl -i -pe "print \"*== Gemini ${MODEL_LABEL}: JD's pick analysis ===*\n\" if $. == 1" jd_approval.md

  # Send analysis to Slack
  SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' jd_approval.md | head -1 | sed 's/\/.*//' | tr -d ' ')
  if [ -z "$SCORE" ]; then
      if grep -q "MAD_GOOD_BET" jd_approval.md; then
          SCORE=8
      elif grep -q "VERY_BAD_BET" jd_approval.md; then
          SCORE=2
      else
          SCORE=5
      fi
  fi
  SCORE=${SCORE:-5}

  export API_RESPONSE=$(cat jd_approval.md)
  echo "Posting JD Gemini analysis to Slack #${CHANNEL} (score: $SCORE)..."
  if [ -n "$MESSAGE_ID" ]; then
      "$PYTHON_BIN" ../post_slack.py --reply-to "$MESSAGE_ID" --slack-provider gemini "$API_RESPONSE" "$CHANNEL"
      "$PYTHON_BIN" ../post_slack.py --slack-provider gemini "$API_RESPONSE" "ai-service-plays"
  else
      "$PYTHON_BIN" ../post_slack.py --slack-provider gemini "$API_RESPONSE" "$CHANNEL"
      "$PYTHON_BIN" ../post_slack.py --slack-provider gemini "$API_RESPONSE" "ai-service-plays"
  fi
  cp -f jd_approval.md ../
else
  echo "Error: Gemini analysis failed or did not generate answer_approval.html"
  exit 1
fi
