#!/usr/bin/env bash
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

if [ -z "$PYTHON_BIN" ]; then
    if [ -x "${REPO_DIR}/.venv/bin/python" ]; then
        PYTHON_BIN="${REPO_DIR}/.venv/bin/python"
    else
        PYTHON_BIN="python3"
    fi
fi

SPLITS_DIR=../todays_splits
SPLITS_CONTEXT=""

MAJOR_FILES=("dk.all.md" "circa.all.md" "pikkit_nhl.md")
for fname in "${MAJOR_FILES[@]}"; do
    f="$SPLITS_DIR/$fname"
    [ -f "$f" ] || continue
    content=$(cat "$f")
    SPLITS_CONTEXT="${SPLITS_CONTEXT}[${fname}]:\n${content}\n\n"
done

JD_PICKS_CONTEXT=""
if [ -f "$PICKS_FILE" ]; then
    content=$(cat "$PICKS_FILE")
    JD_PICKS_CONTEXT="${JD_PICKS_CONTEXT}[${PICKS_FILE}]:\n${content}\n\n"
elif [ -f "$SPLITS_DIR/$PICKS_FILE" ]; then
    content=$(cat "$SPLITS_DIR/$PICKS_FILE")
    JD_PICKS_CONTEXT="${JD_PICKS_CONTEXT}[${PICKS_FILE}]:\n${content}\n\n"
fi

FULL_PROMPT="--- Splits Context ---
$SPLITS_CONTEXT
--- End Context ---
These are Jonathan Davis' best bets for today in NHL:
--- JD Picks Context ---
$JD_PICKS_CONTEXT
--- End Context ---

Extract mainly the 1+ unit plays and research those the most to see if it appears like a sharp play according to the betting splits for NHL that are provided from DraftKings (DK), Circa, and Pikkit. It should ONLY be looking at the DK, Circa, and Pikkit data provided (do NOT look for Pregame data). Only take the betting splits seriously if there is a significant divergence or gap (e.g. at least a 20% gap between cash/handle and tickets) or substantial handle in the provided DK, Circa, and Pikkit data. Also check general sentiment using other trusted NHL handicapping sources and latest injury news information from beat reporters on X or other sports media platforms. If it's a prop bet then the betting splits should just confirm whether the game should be expected to be higher or lower scoring and who should win the game will also be a slight indicator whether the prop has extra value."

"${PYTHON_BIN:-python3}" openai-business.py "$FULL_PROMPT"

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
tar -rvf ~/tmp/responses/raw_responses.tar.gz raw_response_jd.txt
rm -f raw_response_*.txt

echo "$FULL_PROMPT" > full_prompt_jd.md
tar -rvf ~/tmp/responses/raw_prompts.tar.gz full_prompt_jd.md
rm full_prompt_jd.md
export API_RESPONSE=$(cat jd_approval.md)
export SLACK_API_TOKEN="xoxb-624891322981-10905874634738-fnf6yNN1XlC4ImKwnz6pQYXJ"
echo "printing to slack $API_RESPONSE"
if [ -n "$MESSAGE_ID" ]; then
    "${PYTHON_BIN:-python3}" ../post_slack.py --reply-to "$MESSAGE_ID" "$API_RESPONSE" "$CHANNEL"
    "${PYTHON_BIN:-python3}" ../post_slack.py "$API_RESPONSE" "ai-service-plays"
else
    "${PYTHON_BIN:-python3}" ../post_slack.py "$API_RESPONSE" "$CHANNEL"
fi
