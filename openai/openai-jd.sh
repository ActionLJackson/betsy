#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"
# Read arguments
PICKS_FILE=$1
if [ -z "$PICKS_FILE" ]; then
    PICKS_FILE="jd_picks.md"
fi
MESSAGE_ID=$2
CHANNEL=${3:-"player-props"}
export OPENAI_MODEL="${OPENAI_MODEL:-gpt-6-1-astra}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${SCRIPT_DIR}"

if [ -z "$PYTHON_BIN" ]; then
    if [ -x "${REPO_DIR}/.venv/bin/python" ]; then
        PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
    else
        PYTHON_BIN="python3"
    fi
fi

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
    content=$(cat "$PICKS_FILE")
    JD_PICKS_CONTEXT="[${PICKS_FILE}]:
${content}"
elif [ -f "$SPLITS_DIR/$PICKS_FILE" ]; then
    content=$(cat "$SPLITS_DIR/$PICKS_FILE")
    JD_PICKS_CONTEXT="[${PICKS_FILE}]:
${content}"
fi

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
It should ONLY look at the NHL game splits and Pikkit NHL prop slip data provided (do NOT reference other sports or Pregame data). Take the game splits seriously when there is a meaningful divergence/gap (e.g. >=15-20% gap between cash/handle and tickets) or strong line movement, and use the Pikkit per-slip prop breakdown to evaluate public crowd concentration vs contrarian value on player props, point parlays, and period totals. Also check general sentiment using trusted NHL handicapping sources and latest injury/goalie news."

"$PYTHON_BIN" openai-business.py "$FULL_PROMPT"

cp -f answer_approval.html jd_approval.md
MODEL_USED="${OPENAI_MODEL:-gpt-6-1-astra}"
if [ -f last_model_used.txt ]; then
    READ_MODEL=$(cat last_model_used.txt 2>/dev/null | tr -d ' \n\r')
    if [ -n "$READ_MODEL" ]; then
        MODEL_USED="$READ_MODEL"
    fi
fi
perl -i -pe "print \"*== OpenAI (${MODEL_USED}): JD's pick analysis ===*\n\" if $. == 1" jd_approval.md
export API_RESPONSE=$(cat jd_approval.md)
cp -f jd_approval.md raw_response_jd.txt
mkdir -p ~/tmp/responses
"$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" response --rm raw_response_jd.txt 2>/dev/null || rm -f raw_response_*.txt

echo "$FULL_PROMPT" > full_prompt_jd.md
"$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" prompt --rm full_prompt_jd.md 2>/dev/null || rm -f full_prompt_jd.md

export API_RESPONSE=$(cat jd_approval.md)
echo "=== OpenAI JD Analysis ==="
echo "$API_RESPONSE"

if [ "${SKIP_SLACK:-0}" != "1" ]; then
    export SLACK_API_TOKEN="xoxb-624891322981-10905874634738-fnf6yNN1XlC4ImKwnz6pQYXJ"
    if [ -n "$MESSAGE_ID" ]; then
        "$PYTHON_BIN" ../post_slack.py --reply-to "$MESSAGE_ID" "$API_RESPONSE" "$CHANNEL"
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" "ai-service-plays"
    else
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" "$CHANNEL"
    fi
fi
