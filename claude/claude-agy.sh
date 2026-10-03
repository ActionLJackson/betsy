#!/usr/bin/env bash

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
      CLAUDE_MODEL|CLAUDE_EFFORT|AGY_BIN)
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

GAME=$1
GAME_ID=$2
MESSAGE_ID=$3
SPORT_MD=${4:-"MAJOR.md"}
PIKKIT_FILE=${5:-}

LOCAL_SPLITS_DIR="../todays_splits"
LOCAL_FILES=()

if [ -n "$SPORT_MD" ] && [ "$SPORT_MD" != "MAJOR.md" ] && [ -f "${LOCAL_SPLITS_DIR}/${SPORT_MD}" ]; then
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${SPORT_MD}")
elif [ -f "${SPORT_MD}" ]; then
  LOCAL_FILES+=("${SPORT_MD}")
elif [ "$SPORT_MD" = "MAJOR.md" ]; then
  [ -f "${LOCAL_SPLITS_DIR}/dk.all.md" ] && LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/dk.all.md")
  [ -f "${LOCAL_SPLITS_DIR}/circa.all.md" ] && LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/circa.all.md")
else
  # Find or generate single-game snapshot context file for GAME_ID
  SNAPSHOT_FILE=$(ls -t ${LOCAL_SPLITS_DIR}/analysis_snapshot_*${GAME_ID}*.md ${LOCAL_SPLITS_DIR}/game_splits_*${GAME_ID}*.md 2>/dev/null | head -n 1)
  if [ -n "$SNAPSHOT_FILE" ] && [ -f "$SNAPSHOT_FILE" ]; then
    LOCAL_FILES+=("$SNAPSHOT_FILE")
  else
    # Generate database single-game context on the fly
    python3 -c "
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

if [ -n "$PIKKIT_FILE" ]; then
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${PIKKIT_FILE}")
fi

FULL_PROMPT="Search the internet for any possible inside info on this game or hidden advantages that may not be priced into the market. Also consider the hidden advantages of the opposite side of the bet to be unbiased. Also evaluate derivative market value: assess if an implied team total (Over/Under) or 1H/First 5 Innings wager provides better value than the full game line (or for Tennis, evaluate Set Spread +1.5/-1.5 vs match line). \
    If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the very end of the output text.\
    If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. \
    Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! \
    Also, if you strongly agree or disagree with a play, at the end of the analysis also rank it on a scale of 0-10, with 10 being the strongest agreement, and 1 being the strongest disagreement. \
    You can use fractions to be more precise, for exampe, I would expect any bets that you strongly agree with would rank at a minimum of 7.5 on this scale, and a strong disagreement as a 2.5 or lower. \
    Lastly, if the player or team in question has a strong recent revenge narrative, or it's a starters birthday on the team, consider this a strong factor, but it has be their exact birthday, not week or month."

if [ -n "$CUSTOM_PROMPT" ]; then
  FULL_PROMPT="$CUSTOM_PROMPT"
fi

# Clean up any existing outputs first
rm -f answer_approval.html approval.md ../approval.md last_model_used.txt

# Check if agy CLI executable is available
AGY_BIN="${AGY_BIN:-agy}"
if ! command -v "$AGY_BIN" >/dev/null 2>&1; then
  if [ -x "$HOME/.local/bin/agy" ]; then
    AGY_BIN="$HOME/.local/bin/agy"
  fi
fi

PRIMARY_MODEL="${CLAUDE_MODEL:-claude-opus-5-5-medium}"
FALLBACK_MODEL="${CLAUDE_FALLBACK_MODEL:-claude-sonnet-5-5-medium}"

CANDIDATES=("$PRIMARY_MODEL")
if [ "$PRIMARY_MODEL" != "$FALLBACK_MODEL" ]; then
  CANDIDATES+=("$FALLBACK_MODEL")
fi

COMBINED_PROMPT="$FULL_PROMPT"$'\n\n'"Target Selection: $GAME"$'\n\n'"Here is the context data:"
for f in "${LOCAL_FILES[@]}"; do
  if [ -f "$f" ]; then
    COMBINED_PROMPT="$COMBINED_PROMPT"$'\n\n'"--- $(basename "$f") ---"$'\n'"$(cat "$f")"
  fi
done

MODEL_SUCCESS=0
MODEL_USED=""

for CANDIDATE in "${CANDIDATES[@]}"; do
  echo "Using Antigravity CLI (agy) with ${CANDIDATE} (timeout: 5m)..."
  rm -f answer_approval.html

  "$AGY_BIN" --print "$COMBINED_PROMPT" --model="$CANDIDATE" --print-timeout 5m0s --dangerously-skip-permissions > answer_approval.html
  agy_exit=$?

  if [ $agy_exit -eq 0 ] && [ -f answer_approval.html ] && [ -s answer_approval.html ] && ! grep -q "Error:" answer_approval.html; then
    MODEL_SUCCESS=1
    MODEL_USED="$CAND_MODEL"
    echo "$CAND_MODEL" > last_model_used.txt
    break
  else
    echo "Warning: '${CAND_MODEL}' failed (exit code: $agy_exit) or timed out (>5m). Trying fallback..." >&2
  fi
done

if [ $MODEL_SUCCESS -eq 1 ] && [ -f answer_approval.html ] && [ -s answer_approval.html ]; then
  cp -f answer_approval.html approval.md
  export API_RESPONSE=$(cat approval.md)
  DISPLAY_MODEL="Claude Opus 5.5"
  if [[ "$MODEL_USED" == *"sonnet"* ]]; then
    DISPLAY_MODEL="Claude Sonnet 5.5"
  fi
  perl -i -pe "print \"*== ${DISPLAY_MODEL}: $GAME ===*\n\" if $. == 1" approval.md
  # Archive raw response (plain text)
  cp -f approval.md raw_response_${GAME_ID}.claude.txt
  mkdir -p ~/tmp/responses
  tar -rvf ~/tmp/responses/raw_responses.tar.gz raw_response_*.txt 2>/dev/null || true
  rm -f raw_response_*.txt

  if [ ! -f full_prompt_$GAME_ID.md ]; then
    echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
  fi
  tar -rvf ~/tmp/responses/raw_prompts.tar.gz full_prompt_$GAME_ID.md 2>/dev/null || true
  rm -f full_prompt_$GAME_ID.md

  # Extract score from approval.md so we can add the correct reactions to the original pick
  SCORE=$(python3 -c "import re; t=open('approval.md').read(); m=re.search(r'(?:confidence|rating|score)\s*:?\s*(\d+(?:\.\d+)?)\s*/\s*10', t, re.I) or re.search(r'\b(\d+(?:\.\d+)?)\s*/\s*10\b', t); print(m.group(1) if m else '')" 2>/dev/null)
  if [ -z "$SCORE" ]; then
      SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' approval.md | head -1 | sed 's/\/.*//' | tr -d ' ')
  fi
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
        python3 ../post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db-claude --slack-provider claude
    else
        python3 ../post_slack.py "$API_RESPONSE" --score "$SCORE" --update-score-db-claude --slack-provider claude
    fi
  fi
  cp -f approval.md ../
else
  echo "Error: Claude analysis failed across all candidates or did not generate answer_approval.html"
  exit 1
fi
