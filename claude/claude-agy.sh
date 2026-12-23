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
      CLAUDE_MODEL|CLAUDE_EFFORT|CLAUDE_FALLBACK_MODEL|CLAUDE_SECOND_FALLBACK_MODEL|CLAUDE_THIRD_FALLBACK_MODEL|AGY_BIN)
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

if [ -n "$PIKKIT_FILE" ]; then
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${PIKKIT_FILE}")
fi

FULL_PROMPT="Search the internet for any possible inside info on this game or hidden advantages that may not be priced into the market. Also consider the hidden advantages of the opposite side of the bet to be unbiased. Also evaluate derivative market value: assess if an implied team total (Over/Under) or 1H/First 5 Innings wager provides better value than the full game line (or for Tennis, evaluate Set Spread +1.5/-1.5 vs match line). Lastly, if the player or team in question has a strong recent revenge narrative, or it's a starter's birthday on the team, consider this a strong factor, but it must be their exact birthday, not week or month.

Return the complete final answer in this run. Do not defer or say you need to do more work. If a piece of external information is unavailable, state the assumption and finish the analysis.

Every response MUST end with your final structured verdict in this exact format, as the last three lines (before any keyword), even if your view is only a lean or neutral:

Prediction: <strong_agree | lean_agree | neutral | lean_disagree | strong_disagree>
Confidence: <very confident | confident | neutral | low confidence | very low confidence>
Prediction Score: <score from 1 to 10>/10

Rating Guidelines for Prediction Score (1 to 10):
- Rate based on EXPECTED VALUE (+EV) and ROI of the wager relative to the odds (10 = strongest positive value / highest edge, 5 = neutral / fairly priced / no edge, 1 = strongest negative value / worst bet).
- Try to take into account factors that are underapprecaited by the linesmakers, such as intangible coaching, motivational, team chemistry, rest advantage, revenge narrative, and other situational factors. Also be on the lookout for recency bias in the lines.
- Use the whole scale. A lean toward the play should score above 5 (e.g. 6.0-7.0) and a lean against should score below 5 (e.g. 3.0-4.0). Reserve exactly 5 for a genuinely fair price with no edge either way.
- For moneyline underdogs (+plus money), do NOT penalize them simply for lower win probability; evaluate based on value vs fair price.
- You can use decimals for precision (e.g. 7.5, 6.2, 3.8).
- If you strongly agree this is a high-value bet (Prediction Score >= 7.5), append the keyword MAD_GOOD_BET on a new line at the very end.
- If you strongly disagree enough to bet the opposite (Prediction Score <= 2.5), append the keyword VERY_BAD_BET on a new line at the very end.
- Do not use or mention those two keywords anywhere else in the response."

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

PRIMARY_MODEL="$(normalize_agy_model "${CLAUDE_MODEL:-claude-opus-5-5-medium}")"
FALLBACK_MODEL="$(normalize_agy_model "${CLAUDE_FALLBACK_MODEL:-gemini-4-carbon-high}")"
SECOND_FALLBACK_MODEL="$(normalize_agy_model "${CLAUDE_SECOND_FALLBACK_MODEL:-claude-sonnet-5-5-medium}")"
THIRD_FALLBACK_MODEL="$(normalize_agy_model "${CLAUDE_THIRD_FALLBACK_MODEL:-gemini-3.8-flash-high}")"

CANDIDATES=()
for m in "$PRIMARY_MODEL" "$FALLBACK_MODEL" "$SECOND_FALLBACK_MODEL" "$THIRD_FALLBACK_MODEL"; do
  [ -n "$m" ] || continue
  already_added=0
  for existing in "${CANDIDATES[@]}"; do
    if [ "$existing" = "$m" ]; then
      already_added=1
      break
    fi
  done
  if [ "$already_added" -eq 0 ]; then
    CANDIDATES+=("$m")
  fi
done

COMBINED_PROMPT="$FULL_PROMPT"$'\n\n'"Target Selection: $GAME"$'\n\n'"Here is the context data:"
for f in "${LOCAL_FILES[@]}"; do
  if [ -f "$f" ]; then
    COMBINED_PROMPT="$COMBINED_PROMPT"$'\n\n'"--- $(basename "$f") ---"$'\n'"$(cat "$f")"
  fi
done

HAS_AGY_AUTH=0
for auth_dir in "$HOME/.antigravity" "$HOME/.config/antigravity" "$HOME/.gemini"; do
  if [ -d "$auth_dir" ] && [ -n "$(ls -A "$auth_dir" 2>/dev/null)" ]; then
    HAS_AGY_AUTH=1
    break
  fi
done
if [ "$HAS_AGY_AUTH" -eq 0 ]; then
  echo "[claude-agy] Skipping unauthenticated agy CLI (no local agy credentials mounted)."
  exit 1
fi

MODEL_SUCCESS=0
MODEL_USED=""

for CANDIDATE in "${CANDIDATES[@]}"; do
  echo "Using Antigravity CLI (agy) with ${CANDIDATE} (timeout: 5m)..."
  rm -f answer_approval.html

  "$AGY_BIN" --print "$COMBINED_PROMPT" --model="$CANDIDATE" --print-timeout 5m0s --dangerously-skip-permissions > answer_approval.html
  agy_exit=$?

  if [ $agy_exit -eq 0 ] && [ -f answer_approval.html ] && [ -s answer_approval.html ] && ! grep -q "Error:" answer_approval.html; then
    MODEL_SUCCESS=1
    MODEL_USED="$CANDIDATE"
    echo "$CANDIDATE" > last_model_used.txt
    break
  else
    echo "Warning: '${CANDIDATE}' failed (exit code: $agy_exit) or timed out (>5m). Trying fallback..." >&2
  fi
done

if [ $MODEL_SUCCESS -eq 1 ] && [ -f answer_approval.html ] && [ -s answer_approval.html ]; then
  cp -f answer_approval.html approval.md
  export API_RESPONSE=$(cat approval.md)
  DISPLAY_MODEL="Claude Opus 5.5"
  if [[ "$MODEL_USED" == *"sonnet"* ]]; then
    DISPLAY_MODEL="Claude Sonnet 5.5"
  elif [[ "$MODEL_USED" != *"claude"* ]]; then
    DISPLAY_MODEL="Claude Opus 5.5 (Backup: ${MODEL_USED})"
  fi
  perl -i -pe "print \"*== ${DISPLAY_MODEL}: $GAME ===*\n\" if $. == 1" approval.md
  # Archive raw response & prompt into separate true .tar.gz archives
  cp -f approval.md raw_response_${GAME_ID}.claude.txt
  mkdir -p ~/tmp/responses
  "$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" response --rm raw_response_*.txt 2>/dev/null || rm -f raw_response_*.txt

  if [ ! -f full_prompt_$GAME_ID.md ]; then
    echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
  fi
  "$PYTHON_BIN" "$(cd "$(dirname "$0")/.." && pwd)/betsy_tar_store.py" prompt --rm full_prompt_$GAME_ID.md 2>/dev/null || rm -f full_prompt_$GAME_ID.md

  # Extract score from approval.md so we can add the correct reactions to the original pick
  # Prefer the LAST structured score line (the verdict block is at the bottom),
  # so in-text stats like "7/10 on third down" are not picked up.
  SCORE=$(grep -iE '(prediction\s*score|prediction\s*value|confidence\s*score|rating)' approval.md | grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' | tail -1 | sed 's/\/.*//' | tr -d ' ')
  if [ -z "$SCORE" ]; then
      SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' approval.md | tail -1 | sed 's/\/.*//' | tr -d ' ')
  fi
  if [ -z "$SCORE" ]; then
      if grep -qi "Prediction:.*strong_agree" approval.md; then
          SCORE=8.5
      elif grep -qi "Prediction:.*lean_agree" approval.md; then
          SCORE=6.5
      elif grep -qi "Prediction:.*lean_disagree" approval.md; then
          SCORE=3.5
      elif grep -qi "Prediction:.*strong_disagree" approval.md; then
          SCORE=1.5
      elif grep -q "MAD_GOOD_BET" approval.md; then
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
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db-claude --slack-provider claude
    else
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" --score "$SCORE" --update-score-db-claude --slack-provider claude
    fi
  fi
  cp -f approval.md ../
else
  echo "Error: Claude analysis failed across all candidates or did not generate answer_approval.html"
  exit 1
fi
