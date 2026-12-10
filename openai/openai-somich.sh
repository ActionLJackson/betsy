#!/usr/bin/env bash
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=../betsy_venv_python.sh
source "${REPO_DIR}/betsy_venv_python.sh"
cd "${SCRIPT_DIR}"

# Read arguments
PICKS_FILE=$1
if [ -z "$PICKS_FILE" ]; then
    PICKS_FILE="somich_picks.md"
fi
MESSAGE_ID=$2

SPLITS_DIR=../todays_splits
SPLITS_CONTEXT=""

MAJOR_FILES=("dk.all.md" "circa.all.md")
for fname in "${MAJOR_FILES[@]}"; do
    f="$SPLITS_DIR/$fname"
    [ -f "$f" ] || continue
    content=$(cat "$f")
    SPLITS_CONTEXT="${SPLITS_CONTEXT}[${fname}]:\n${content}\n\n"
done

SOMICH_PICKS_CONTEXT=""
if [ -f "$PICKS_FILE" ]; then
    content=$(cat "$PICKS_FILE")
    SOMICH_PICKS_CONTEXT="${SOMICH_PICKS_CONTEXT}[${PICKS_FILE}]:\n${content}\n\n"
elif [ -f "$SPLITS_DIR/$PICKS_FILE" ]; then
    content=$(cat "$SPLITS_DIR/$PICKS_FILE")
    SOMICH_PICKS_CONTEXT="${SOMICH_PICKS_CONTEXT}[${PICKS_FILE}]:\n${content}\n\n"
fi

FULL_PROMPT="--- Splits Context ---
$SPLITS_CONTEXT
--- End Context ---
These are Mike Somich's expert picks and best bets for today's Horse Racing:
--- Mike Somich Picks Context ---
$SOMICH_PICKS_CONTEXT
--- End Context ---

Please review and analyze Mike Somich's horse racing picks, predictions, and commentary.
Corroborate his selections using your own internal deep knowledge of horse racing handicapping (including track biases, speed figures, trip notes, class changes, trainers, and jockeys for active tracks mentioned). Provide a comprehensive evaluation of each play and check if they represent a high-value bet. At the end of your analysis, rank his plays on a scale of 0-10 based on how strongly you agree with them."

"$PYTHON_BIN" openai-business.py "$FULL_PROMPT"

cp -f answer_approval.html somich_approval.md
export API_RESPONSE=$(cat somich_approval.md)
perl -i -pe "print \"*== OpenAI API: Mike Somich's Horse Racing Analysis ===*\n\" if $. == 1" somich_approval.md
cp -f somich_approval.md raw_response_somich.txt
"$PYTHON_BIN" "${REPO_DIR}/betsy_tar_store.py" response --rm raw_response_somich.txt 2>/dev/null || rm -f raw_response_*.txt

echo "$FULL_PROMPT" > full_prompt_somich.md
"$PYTHON_BIN" "${REPO_DIR}/betsy_tar_store.py" prompt --rm full_prompt_somich.md 2>/dev/null || rm -f full_prompt_somich.md
export API_RESPONSE=$(cat somich_approval.md)
export SLACK_API_TOKEN="xoxb-624891322981-10905874634738-fnf6yNN1XlC4ImKwnz6pQYXJ"
echo "printing to slack $API_RESPONSE"
if [ -n "$MESSAGE_ID" ]; then
    "$PYTHON_BIN" ../post_slack.py --reply-to "$MESSAGE_ID" "$API_RESPONSE" "horse-racing"
else
    if ! "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" "horse-racing"; then
        echo "Failed to post to horse-racing. Falling back to ai-service-plays..."
        "$PYTHON_BIN" ../post_slack.py "$API_RESPONSE" "ai-service-plays"
    fi
fi
