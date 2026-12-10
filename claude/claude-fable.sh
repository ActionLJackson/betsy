#!/usr/bin/env bash
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/betsy_venv_python.sh"

GAME=$1
GAME_ID=$2
MESSAGE_ID=$3
SPORT_MD=${4:-"MAJOR.md"}
PIKKIT_FILE=${5:-}

# Build local file paths instead of GCS URIs.
LOCAL_SPLITS_DIR="../todays_splits"
LOCAL_FILES=()

if [ "$SPORT_MD" = "MAJOR.md" ]; then
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/dk.all.md" "${LOCAL_SPLITS_DIR}/circa.all.md")
else
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${SPORT_MD}")
fi

if [ -n "$PIKKIT_FILE" ]; then
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${PIKKIT_FILE}")
fi

FULL_PROMPT="$GAME : Combine the betting split data attached (if its a side or total play) and check player props or projections if available. Also evaluate derivative market value: check if an implied team total (Over/Under) or 1H/First 5 Innings wager provides better value than the full game line (or for Tennis, evaluate Set Spread +1.5/-1.5 vs match line). Provide handicapping analysis. Return the complete final answer in this run. Do not say you need to do more work, check back later, or get back to me; if a piece of external information is unavailable, state the assumption and finish the analysis."
if [ -n "$CUSTOM_PROMPT" ]; then
  FULL_PROMPT="$CUSTOM_PROMPT"
fi
CLAUDE_SYSTEM_PROMPT="You are running inside Slack automation. Produce the final handicapping analysis in one response. Do not defer, promise future work, or ask the user to wait. If external information is unavailable, use the attached context and clearly state the assumption."
rm -f answer_approval.html approval.md

# Run the python wrapper script which handles the Claude CLI invocation and robust parsing
"$PYTHON_BIN" claude-fable.py "$FULL_PROMPT" "${LOCAL_FILES[@]}"

if [ -f answer_approval.html ] || [ -f approval.md ]; then
  if [ -f answer_approval.html ] && [ ! -f approval.md ]; then
    cp -f answer_approval.html approval.md
  fi
  export API_RESPONSE=$(cat approval.md)
  perl -i -pe "print \"*== Claude Opus 5.5 $GAME ===*\n\" if $. == 1" approval.md
  cp -f approval.md raw_response_${GAME_ID}.claude.txt
  mkdir -p ~/tmp/responses
  "$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" response --rm raw_response_*.txt 2>/dev/null || rm -f raw_response_*.txt

  echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
  "$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" prompt --rm full_prompt_$GAME_ID.md 2>/dev/null || rm -f full_prompt_$GAME_ID.md

  SCORE=$("$PYTHON_BIN" -c "import re; t=open('approval.md').read(); m=re.search(r'(?:confidence|rating|score)\s*:?\s*(\d+(?:\.\d+)?)\s*/\s*10', t, re.I) or re.search(r'\b(\d+(?:\.\d+)?)\s*/\s*10\b', t); print(m.group(1) if m else '')" 2>/dev/null)
  if [ -z "$SCORE" ]; then
      if grep -q "MAD_GOOD_BET" approval.md; then
          SCORE=8
      elif grep -q "VERY_BAD_BET" approval.md; then
          SCORE=2
      else
          SCORE=0
      fi
  fi
  SCORE=${SCORE:-0}
  export API_RESPONSE=$(cat approval.md)
  if [ "${SKIP_SLACK:-0}" != "1" ]; then
    echo "printing to slack (score: $SCORE): $API_RESPONSE"
    if [ -n "$MESSAGE_ID" ]; then
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db-claude --slack-provider claude
    else
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --slack-provider claude
    fi
  fi
  [ -f approval.md ] && cp -f approval.md ../ 2>/dev/null || true
else
  echo "Error: claude CLI failed or did not generate answer_approval.html or approval.md"
  exit 1
fi
