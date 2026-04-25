#!/usr/bin/env python3
import os

OLD_BLOCK = '''# Send Gemini analysis to slack
# If MESSAGE_ID is set, reply into the thread of the original pick post;
# otherwise fall back to posting directly in the gemini310 channel.
echo "printing to slack: $API_RESPONSE"
if [ -n "$MESSAGE_ID" ]; then
    python3 post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID"
else
    python3 post_slack.py "$API_RESPONSE" gemini310
fi'''

NEW_BLOCK = '''# Send Gemini analysis to slack
# Extract score from approval.md so we can add the correct reactions to the original pick
SCORE=$(grep -oE '[0-9]+(\\.[0-9]+)?/10' approval.md | head -1 | cut -d'/' -f1)
SCORE=${SCORE:-0}
echo "printing to slack (score: $SCORE): $API_RESPONSE"
if [ -n "$MESSAGE_ID" ]; then
    python3 post_slack.py "$API_RESPONSE" --reply-to "$MESSAGE_ID" --score "$SCORE"
else
    python3 post_slack.py "$API_RESPONSE" gemini310
fi'''

scripts = [
    'gemini/gemini3_major310.sh',
    'gemini/gemini3_ten310.sh',
    'gemini/gemini3_ufc310.sh',
    'gemini/gemini3_golf310.sh',
    'gemini/gemini3_test310.sh',
    'gemini/gemini3_test2.sh',
    'gemini/gemini3_jd.sh',
]

for path in scripts:
    if not os.path.exists(path):
        print(f"Skipping (not found): {path}")
        continue
    with open(path, 'r') as f:
        content = f.read()
    if OLD_BLOCK in content:
        new_content = content.replace(OLD_BLOCK, NEW_BLOCK)
        with open(path, 'w') as f:
            f.write(new_content)
        print(f"Updated: {path}")
    else:
        print(f"Block not found in: {path}")
