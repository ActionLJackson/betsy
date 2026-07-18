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
      GEMINI_API_KEY|GEMINI_API_KEY2|GEMINI_MODEL|GEMINI_MODEL_CANDIDATES|ANTIGRAVITY_MODEL|AGENTAPI_BIN)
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
export GEMINI_MODEL_CANDIDATES="${GEMINI_MODEL_CANDIDATES:-gemini-flash-lite-latest,gemini-3-flash,gemini-3.5-flash,gemini-2.5-flash,gemini-2.5-pro}"

LOCAL_SPLITS_DIR="../todays_splits"
LOCAL_FILES=()

if [ "$SPORT_MD" = "MAJOR.md" ]; then
  # MAJOR.md: attach the 2 combined source files
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/dk.all.md" "${LOCAL_SPLITS_DIR}/circa.all.md")
else
  # Normal case: attach the single local splits file
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${SPORT_MD}")
fi

if [ -n "$PIKKIT_FILE" ]; then
  LOCAL_FILES+=("${LOCAL_SPLITS_DIR}/${PIKKIT_FILE}")
fi

FULL_PROMPT="If the play is within 8 hours of start time, you can use the combined betting split data as a basis to discover whether the selection is a sharp play: match the tournament name with the tournament section and look to the rightmost column to compare the handle and ticket %s to see if it's a sharp bet or not.
Betting split data will be found in the attached local markdown splits files.

Search the internet to find any hidden advantages in the following bet based on the combination of the splits (if applicable) and fundamental analysis of: $GAME. \
    Also consider the hidden advantages of the opposite side of the bet. \
    If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the very end of the output text.\
    If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. \
    Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! \
    Also, if you strongly agree or disagree with a play, at the end of the analysis also rank it on a scale of 0-10, with 10 being the strongest agreement, and 1 being the strongest disagreement. \
    You can use fractions to be more precise, for exampe, I would expect any bets that you strongly agree with would rank at a minimum of 7.5 on this scale, and a strong disagreement as a 2.5 or lower. \
    Lastly, if the player or team in question has a strong recent revenge narrative, or it's a starters birthday on the team, consider this a strong factor, but it has be their exact birthday, not week or month."

# Clean up any existing outputs first
rm -f answer_approval.html approval.md ../approval.md last_model_used.txt

# Combine prompt and files into a single prompt for agentapi
COMBINED_PROMPT="$FULL_PROMPT"$'\n\n'"Here is the context data:"
for f in "${LOCAL_FILES[@]}"; do
  if [ -f "$f" ]; then
    COMBINED_PROMPT="$COMBINED_PROMPT"$'\n\n'"--- $(basename "$f") ---"$'\n'"$(cat "$f")"
  fi
done

# Find agentapi executable
AGENTAPI_BIN="${AGENTAPI_BIN:-agentapi}"
if ! command -v "$AGENTAPI_BIN" >/dev/null 2>&1; then
  if [ -x "/Users/joe/.gemini/antigravity-ide/bin/agentapi" ]; then
    AGENTAPI_BIN="/Users/joe/.gemini/antigravity-ide/bin/agentapi"
  elif [ -x "/Users/joe/.gemini/antigravity/bin/agentapi" ]; then
    AGENTAPI_BIN="/Users/joe/.gemini/antigravity/bin/agentapi"
  fi
fi

# Check if GEMINI_API_KEY is available in the environment/loaded configs
if [ -n "$GEMINI_API_KEY" ]; then
  echo "Using GEMINI_API_KEY to call Gemini API directly..."
  python3 ./gemini_call.py "$FULL_PROMPT" "${LOCAL_FILES[@]}" > answer_approval.html
  python_exit=$?
  MODEL_USED=$(cat last_model_used.txt 2>/dev/null || true)
  MODEL_LABEL="${MODEL_USED:-Direct API}"
else
  if [ -z "${ANTIGRAVITY_LS_ADDRESS:-}" ] || [ -z "${ANTIGRAVITY_CSRF_TOKEN:-}" ]; then
    echo "Error: GEMINI_API_KEY is not set and Antigravity agentapi is not connected."
    echo "       Found no ANTIGRAVITY_LS_ADDRESS/ANTIGRAVITY_CSRF_TOKEN in the environment."
    echo "       Add GEMINI_API_KEY to .env.local, .env, env.txt, or the shell environment to use direct Gemini."
    exit 1
  fi

  # Run agentapi new-conversation with model pro under subscription
  echo "Calling agentapi..."
  "$AGENTAPI_BIN" new-conversation --model="${ANTIGRAVITY_MODEL:-pro}" "$COMBINED_PROMPT" > agentapi_resp.json
  agentapi_exit=$?

  if [ $agentapi_exit -eq 0 ] && [ -f agentapi_resp.json ]; then
    # Parse JSON using python to be extremely robust
    python3 -c '
import json, sys
try:
    data = json.load(open("agentapi_resp.json"))
    resp = data.get("response", {})
    if isinstance(resp, str):
        content = resp
    elif isinstance(resp, dict):
        content = resp.get("content") or resp.get("text") or list(resp.values())[0]
    else:
        content = str(resp)
    with open("answer_approval.html", "w") as f:
        f.write(content)
except Exception as e:
    sys.exit(1)
'
    python_exit=$?
    rm -f agentapi_resp.json
  else
    echo "Error: agentapi execution failed. Response output:"
    cat agentapi_resp.json 2>/dev/null
    echo ""
    echo "=========================================================================="
    echo "TIP: The Antigravity editor language server has a compiled-in gRPC bug"
    echo "     (nil projects store panic) when called via agentapi in this workspace."
    echo "     You can easily bypass this by creating a free Gemini API key on:"
    echo "     https://aistudio.google.com/"
    echo "     and adding it to your env.txt or .env file as:"
    echo "     GEMINI_API_KEY=AIzaSy..."
    echo "=========================================================================="
    python_exit=1
    rm -f agentapi_resp.json
  fi
  MODEL_LABEL="Pro (CLI)"
fi

if [ $python_exit -eq 0 ] && [ -f answer_approval.html ]; then
  cp -f answer_approval.html approval.md
  export API_RESPONSE=$(cat approval.md)
  perl -i -pe "print \"*== Gemini ${MODEL_LABEL}: $GAME ===*\n\" if $. == 1" approval.md
  # Archive raw response (plain text)
  cp -f approval.md raw_response_${GAME_ID}.txt
  tar -rvf ~/tmp/responses/raw_responses.tar.gz raw_response_*.txt
  rm -f raw_response_*.txt

  if [ ! -f full_prompt_$GAME_ID.md ]; then
    echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
  fi
  tar -rvf ~/tmp/responses/raw_prompts.tar.gz full_prompt_$GAME_ID.md
  rm -f full_prompt_$GAME_ID.md

  # Send analysis to slack
  # Extract score from approval.md so we can add the correct reactions to the original pick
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
        "${PYTHON_BIN:-python3}" ../post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db-gemini --slack-provider gemini
    else
        "${PYTHON_BIN:-python3}" ../post_slack.py "$API_RESPONSE"
    fi
  fi
  cp -f approval.md ../
else
  echo "Error: agentapi new-conversation failed or did not generate answer_approval.html"
  exit 1
fi
