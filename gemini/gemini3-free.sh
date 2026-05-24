#!/usr/bin/env bash

GAME=$1
GAME_ID=$2
MESSAGE_ID=$3
SPORT_MD=${4:-"MAJOR.md"}
PIKKIT_FILE=${5:-}

# Read split files from ~/todays_splits and build context string
SPLITS_DIR=../todays_splits
SPLITS_CONTEXT=""

if [ "$SPORT_MD" = "MAJOR.md" ]; then
  # MAJOR.md: load the 5 combined source files
  MAJOR_FILES=("dk.all.md" "circa.all.md")
  for fname in "${MAJOR_FILES[@]}"; do
    f="$SPLITS_DIR/$fname"
    [ -f "$f" ] || continue
    content=$(cat "$f")
    SPLITS_CONTEXT="${SPLITS_CONTEXT}[${fname}]:\n${content}\n\n"
  done
else
  # Normal case: just load the single sport file
  f="$SPLITS_DIR/$SPORT_MD"
  if [ -f "$f" ]; then
    content=$(cat "$f")
    SPLITS_CONTEXT="[${SPORT_MD}]:\n${content}\n\n"
  fi
fi

if [ -n "$PIKKIT_FILE" ]; then
  f="$SPLITS_DIR/$PIKKIT_FILE"
  if [ -f "$f" ]; then
    content=$(cat "$f")
    SPLITS_CONTEXT="${SPLITS_CONTEXT}[${PIKKIT_FILE}]:\n${content}\n\n"
  fi
fi

# Build the full prompt (system instruction baked in for web UI)
FULL_PROMPT="--- Splits Context ---
$SPLITS_CONTEXT
--- End Context ---

If the play is within 8 hours of start time, you can use the combined betting split data as a basis to discover whether the selection is a sharp play: match the tournament name with the tournament section and look to the rightmost column to compare the handle and ticket %s to see if it's a sharp bet or not.
Betting split data will be found in the above in the Splits context section as a markdown.

Dig deep and try to find some good hidden advantages in the following bet: $GAME. \
    Also consider the hidden advantages of the opposite side of the bet. \
    If in the end you strongly agree this a good value bet, please emit the keyword MAD_GOOD_BET at the very end of the output text.\
    If you strongly disagree enough to bet the opposite please emit VERY_BAD_BET at the end. \
    Anything other than strong agreement or disagreement do not emit these keywords anywhere or even discuss those words anywhere in the output becuase I'm grepping the output for it to see if you strongly agree or disagree, thanks! \
    Also, if you strongly agree or disagree with a play, at the end of the analysis also rank it on a scale of 0-10, with 10 being the strongest agreement, and 1 being the strongest disagreement. \
    You can use fractions to be more precise, for exampe, I would expect any bets that you strongly agree with would rank at a minimum of 7.5 on this scale, and a strong disagreement as a 2.5 or lower. \
    Lastly, if the player or team in question has a strong recent revenge narrative, or it's a starters birthday on the team, consider this a strong factor, but it has be their exact birthday, not week or month."

# Clean up any existing outputs first
rm -f answer_approval.html approval.md ../approval.md

python3 gemini-free.py "$FULL_PROMPT"
python_exit=$?

if [ $python_exit -eq 0 ] && [ -f answer_approval.html ]; then
  cp -f answer_approval.html approval.md
  export API_RESPONSE=$(cat approval.md)
  perl -i -pe "print \"*== Gemme 4b-free-preview: $GAME ===*\n\" if $. == 1" approval.md
  # Archive raw response (plain text)
  cp -f approval.md raw_response_${GAME_ID}.txt
  tar -rvf ~/tmp/responses/raw_responses.tar.gz raw_response_*.txt
  rm -f raw_response_*.txt

  echo "$FULL_PROMPT" > full_prompt_$GAME_ID.md
  tar -rvf ~/tmp/responses/raw_prompts.tar.gz full_prompt_$GAME_ID.md
  rm full_prompt_$GAME_ID.md

  # Send analysis to slack
  # Extract score from approval.md so we can add the correct reactions to the original pick
  SCORE=$(grep -oE '[0-9]+(\.[0-9]+)?\s*/\s*10' approval.md | head -1 | sed 's/\/.*//' | tr -d ' ')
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
  echo "printing to slack (score: $SCORE): $API_RESPONSE"
  if [ -n "$MESSAGE_ID" ]; then
      ./post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE" --update-score-db
  else
      ./post_slack.py "$API_RESPONSE"  
  fi
  cp -f approval.md ../
else
  echo "Error: gemini-free.py failed or did not generate answer_approval.html"
  exit 1
fi
