#!/usr/bin/env bash

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=../betsy_venv_python.sh
source "${REPO_DIR}/betsy_venv_python.sh"
cd "${SCRIPT_DIR}"

GAME=$1
GAME_ID=$2
MESSAGE_ID=$3
SPORT_MD=${4:-"MAJOR.md"}
PIKKIT_FILE=${5:-}

LOCAL_SPLITS_DIR="${SCRIPT_DIR}/../todays_splits"
LOCAL_FILES=()

if [ -n "$SPORT_MD" ] && [ "$SPORT_MD" != "MAJOR.md" ] && [ "$SPORT_MD" != "NO_DB_CONTEXT.md" ] && [ -f "${LOCAL_SPLITS_DIR}/${SPORT_MD}" ]; then
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${SPORT_MD}")
elif [ -f "${SPORT_MD}" ] && [ "$SPORT_MD" != "MAJOR.md" ]; then
  LOCAL_FILES+=("${SPORT_MD}")
else
  SNAPSHOT_FILE=$(ls -t ${LOCAL_SPLITS_DIR}/fundamental_knn_*${GAME_ID}*.md ${LOCAL_SPLITS_DIR}/analysis_snapshot_*${GAME_ID}*.md 2>/dev/null | head -n 1)
  if [ -n "$SNAPSHOT_FILE" ] && [ -f "$SNAPSHOT_FILE" ]; then
    LOCAL_FILES+=("$SNAPSHOT_FILE")
  else
    "$PYTHON_BIN" -c "
import sys, psycopg2, os
sys.path.insert(0, '${REPO_DIR}')
os.chdir('${REPO_DIR}')
from fundamental_knn_helper import generate_game_fundamental_knn_context
try:
    dsn = os.environ.get('SPORTS_DB_DSN') or f\"dbname=sports user=postgres host={os.environ.get('PGHOST', 'localhost')} port={os.environ.get('PGPORT', '5432')}\"
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    fn = generate_game_fundamental_knn_context(conn.cursor(), '${GAME_ID}', '', '', '''${GAME}''', context_id='${GAME_ID}', write_missing_context=True)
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

FULL_PROMPT="$GAME : Evaluate this play strictly using on-field matchup fundamentals, empirical cover-margin factor correlations (r > 0), and the attached Blinded Historical KNN Contests (doubled search radius via Home/Road & spread flipping). Do NOT use or reference betting splits, ticket %, cash %, or RLM. Also evaluate derivative market value: check if an implied team total Over/Under or 1H/First 5 Innings wager provides better value than the full game line. Return the complete final answer in this run."
if [ -n "$CUSTOM_PROMPT" ]; then
  FULL_PROMPT="$CUSTOM_PROMPT"
fi

rm -f answer_approval.html approval.md ../approval.md last_model_used.txt

"$PYTHON_BIN" gpt-oss-120b-v2.py "$FULL_PROMPT" "${LOCAL_FILES[@]}"

if [ -f answer_approval.html ]; then
  cp -f answer_approval.html approval.md
  export API_RESPONSE=$(cat approval.md)
  USED_MODEL=$(cat last_model_used.txt 2>/dev/null || echo "GPT-OSS 120B")
  if [[ "$USED_MODEL" != *"GPT-OSS"* && "$USED_MODEL" != *"gpt-oss"* ]]; then
    perl -i -pe "print \"*== GPT-OSS 120B v2 (Backup: ${USED_MODEL}): $GAME ===*\n\" if $. == 1" approval.md
  else
    perl -i -pe "print \"*== GPT-OSS 120B v2 (Fundamental+KNN): $GAME ===*\n\" if $. == 1" approval.md
  fi
  cp -f approval.md raw_response_${GAME_ID}.gpt_oss.txt
  mkdir -p ~/tmp/responses
  "$PYTHON_BIN" "${REPO_DIR}/betsy_tar_store.py" response --rm raw_response_*.txt 2>/dev/null || rm -f raw_response_*.txt

  echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
  "$PYTHON_BIN" "${REPO_DIR}/betsy_tar_store.py" prompt --rm full_prompt_$GAME_ID.md 2>/dev/null || rm -f full_prompt_$GAME_ID.md

  SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' approval.md | tail -1 | sed 's/\/.*//' | tr -d ' ')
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
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db-gpt-oss --slack-provider gpt_oss
    else
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --score "$SCORE" --update-score-db-gpt-oss --slack-provider gpt_oss
    fi
  fi
  cp -f approval.md ../
else
  echo "Error: gpt-oss-120b-v2.py failed or did not generate answer_approval.html"
  exit 1
fi
