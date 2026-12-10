#!/usr/bin/env bash

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=../betsy_venv_python.sh
source "${REPO_DIR}/betsy_venv_python.sh"
cd "${SCRIPT_DIR}"

if [ -f "../.grok_disabled" ] || [ -f ".grok_disabled" ] || [ "${DISABLE_GROK:-0}" = "1" ] || [ "${ENABLE_GROK:-0}" != "1" ]; then
  echo "Grok is paused/disabled (set ENABLE_GROK=1 and remove .grok_disabled to re-enable). Skipping Grok execution."
  exit 42
fi

GAME=$1
GAME_ID=$2
MESSAGE_ID=$3
SPORT_MD=${4:-"MAJOR.md"}
PIKKIT_FILE=${5:-}

# Build local file paths instead of GCS URIs.
LOCAL_SPLITS_DIR="../todays_splits"
LOCAL_FILES=()

if [ -n "$SPORT_MD" ] && [ "$SPORT_MD" != "MAJOR.md" ] && [ -f "${LOCAL_SPLITS_DIR}/${SPORT_MD}" ]; then
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${SPORT_MD}")
elif [ -f "${SPORT_MD}" ]; then
  LOCAL_FILES+=("${SPORT_MD}")
else
  # Find or generate single-game snapshot context file for GAME_ID
  SNAPSHOT_FILE=$(ls -t ${LOCAL_SPLITS_DIR}/analysis_snapshot_*${GAME_ID}*.md ${LOCAL_SPLITS_DIR}/game_splits_*${GAME_ID}*.md 2>/dev/null | head -n 1)
  if [ -n "$SNAPSHOT_FILE" ] && [ -f "$SNAPSHOT_FILE" ]; then
    LOCAL_FILES+=("$SNAPSHOT_FILE")
  else
    # Generate database single-game context on the fly
    "$PYTHON_BIN" -c "
import psycopg2, os
from splits_helper import generate_game_splits_context
try:
    conn = psycopg2.connect('dbname=sports user=postgres host=localhost port=5432')
    conn.autocommit = True
    fn = generate_game_splits_context(conn.cursor(), '${GAME_ID}', '', '', '${GAME}', context_id='${GAME_ID}', write_missing_context=True)
    if fn:
        print(fn)
except Exception as e:
    pass
" > tmp_ctx_${GAME_ID}.txt 2>/dev/null
    GEN_FN=$(cat tmp_ctx_${GAME_ID}.txt 2>/dev/null | tr -d ' \n\r')
    rm -f tmp_ctx_${GAME_ID}.txt
    if [ -n "$GEN_FN" ] && [ -f "${LOCAL_SPLITS_DIR}/${GEN_FN}" ]; then
      LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${GEN_FN}")
    fi
  fi
fi

FULL_PROMPT="$GAME : Combine the betting split data attached (if its a side or total play) and check player props or projections if available. Also evaluate derivative market value: check if an implied team total (Over/Under) or 1H/First 5 Innings wager provides better value than the full game line (or for Tennis, evaluate Set Spread +1.5/-1.5 vs match line). Provide handicapping analysis. Score based on Expected Value (EV) and ROI relative to odds (do NOT penalize moneyline underdogs for lower raw win probability). Return the complete final answer in this run. Do not say you need to do more work, check back later, or get back to me; if a piece of external information is unavailable, state the assumption and finish the analysis."
if [ -n "$CUSTOM_PROMPT" ]; then
  FULL_PROMPT="$CUSTOM_PROMPT"
fi
rm -f answer_approval.html approval.md ../approval.md

"$PYTHON_BIN" grok-4.5.py "$FULL_PROMPT" "${LOCAL_FILES[@]}"

if [ -f answer_approval.html ]; then
  cp -f answer_approval.html approval.md
  export API_RESPONSE=$(cat approval.md)
  perl -i -pe "print \"*== Grok 4.7: $GAME ===*\n\" if $. == 1" approval.md
  cp -f approval.md raw_response_${GAME_ID}.grok.txt
  mkdir -p ~/tmp/responses
  "$PYTHON_BIN" "${REPO_DIR}/betsy_tar_store.py" response --rm raw_response_*.txt 2>/dev/null || rm -f raw_response_*.txt

  echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
  "$PYTHON_BIN" "${REPO_DIR}/betsy_tar_store.py" prompt --rm full_prompt_$GAME_ID.md 2>/dev/null || rm -f full_prompt_$GAME_ID.md

  SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' approval.md | head -1 | sed 's/\/.*//' | tr -d ' ')
  if [ -z "$SCORE" ]; then
      if grep -q "MAD_GOOD_BET" approval.md; then
          SCORE=8
      elif grep -q "VERY_BAD_BET" approval.md; then
          SCORE=2
      else
          SCORE=5
      fi
  fi
  SCORE=${SCORE:-5}
  export API_RESPONSE=$(cat approval.md)
  if [ "${SKIP_SLACK:-0}" != "1" ]; then
    echo "printing to slack (score: $SCORE): $API_RESPONSE"
    if [ -n "$MESSAGE_ID" ]; then
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db-grok --slack-provider grok
    else
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --slack-provider grok
    fi
  fi
  cp -f approval.md ../
else
  echo "Error: grok CLI failed or did not generate answer_approval.html"
  exit 1
fi
