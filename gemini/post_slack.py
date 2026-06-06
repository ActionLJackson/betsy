#!/usr/bin/env python3
import sys
import os
import argparse
import subprocess
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

TOKEN = os.getenv("SLACK_API_KEY", "xoxb-624891322981-10905874634738-fnf6yNN1XlC4ImKwnz6pQYXJ")
slack_client = WebClient(token=TOKEN)

# Map numeric digits to Slack emoji names
NUMBER_EMOJI = {
    0.0:  '0-0',
    0.5:  '0-5',
    1.0:  '1-0',
    1.5:  '1-5',
    2.0:  '2-0',
    2.5:  '2-5',
    3.0:  '3-0',
    3.5:  '3-5',
    4.0:  '4-0',
    4.5:  '4-5',
    5.0:  '5-0',
    5.5:  '5-5',
    6.0:  '6-0',
    6.5:  '6-5',
    7.0:  '7-0',
    7.5:  '7-5',
    8.0:  '8-0',
    8.5:  '8-5',
    9.0:  '9-0',
    9.5:  '9-5',
    10.0: '10-0',
}

CHANNEL_ID_MAP = {
    "ai-service-plays": "C0AKB9QPHJ8",
    "nhl": "C0A6TNRUHS8"
}

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

parser = argparse.ArgumentParser(description='Post a message to Slack')
parser.add_argument('message',   help='Message text to post')
parser.add_argument('channel',   nargs='?', default='ai-service-plays',
                    help='Channel name (default: ai-service-plays)')
parser.add_argument('--reply-to', type=str, default=None, metavar='MSG_TS',
                    help='Slack message ts (timestamp) to reply to in a thread')
parser.add_argument('--score',   type=float, default=None,
                    help='Gemini score for emoji reaction (>=7.5: thumbsup, <=2.5: thumbsdown)')
parser.add_argument('--result', type=str, default="0",
                    help='for end of day tracking: 1 = win, -1 = loss')
parser.add_argument('--update-score-db', action='store_true', help='Update the database with the new score')
parser.add_argument('--update-score-db-openai', action='store_true', help='Update the database with the new score for OpenAI')
parser.add_argument('--update-score-db-gemini', action='store_true', help='Update the database with the new score for Gemini')
parser.add_argument('--dry-run', action='store_true', help='Print what would be posted without actually posting')
args = parser.parse_args()

message        = args.message.strip().replace("\\n", "\n")
channel_name   = args.channel
reply_to_ts    = args.reply_to
reaction_score = args.score
dry_run        = args.dry_run

if not message and int(args.result) not in (1, -1) and args.score is None:
    print('Error: Message is empty. Nothing to send.')
    sys.exit(0)

# If thread-reply mode, try to resolve channel from a channel-specific ts file
if reply_to_ts:
    # Try channel-specific file first (e.g. slack-msg-ts-ai-service-plays.txt)
    # then fall back to the generic file, checking both local and parent dirs
    # candidate_files = [
    #     f'slack-msg-ts-{channel_name}.txt',
    #     f'../slack-msg-ts-{channel_name}.txt',
    #     'slack-msg-ts.txt',
    #     '../slack-msg-ts.txt',
    # ]
    # for id_file in candidate_files:
    #     if os.path.isfile(id_file):
    #         with open(id_file) as f:
    #             parts = f.read().strip().split(':')
    #             if len(parts) == 2:
    #                 channel_name = parts[0]
    #         break

    # Ensure channel name has no leading '#'
    if channel_name.startswith('#'):
        channel_name = channel_name[1:]

# ---------------------------------------------------------------------------
# Main logic
# ---------------------------------------------------------------------------

try:
    if reply_to_ts:
        resolved_channel = CHANNEL_ID_MAP.get(channel_name, f"#{channel_name}")
        
        # Thread mode — post Gemini analysis as a thread under the pick msg
        if message:
            if dry_run:
                print(f"[dry-run] Would post thread reply under message {reply_to_ts} in channel {channel_name}:\n{message[:100]}...")
                resolved_channel = "dry-run-channel"
            else:
                response = slack_client.chat_postMessage(
                    channel=resolved_channel,
                    text=message,
                    thread_ts=reply_to_ts
                )
                print(f"Thread posted under message {reply_to_ts} in channel {channel_name}.")
                resolved_channel = response["channel"]

        # Reactions on the original pick message
        if reaction_score is not None:
            rounded_score = min(10.0, max(0.0, round(reaction_score * 2) / 2))
            num_emoji = NUMBER_EMOJI.get(rounded_score)
            if num_emoji:
                if dry_run:
                    print(f"[dry-run] Would add reaction :{num_emoji}: to {reply_to_ts}")
                else:
                    try:
                        slack_client.reactions_add(
                            channel=resolved_channel, # actual channel ID from response or name
                            name=num_emoji,
                            timestamp=reply_to_ts
                        )
                    except SlackApiError as e:
                        # Ignore if already reacted
                        if e.response["error"] != "already_reacted":
                            print(f"Error adding number reaction: {e}")

            if dry_run:
                if reaction_score >= 7.5:
                    print(f"[dry-run] Would add reaction :thumbsup: to {reply_to_ts}")
                elif reaction_score <= 2.5:
                    print(f"[dry-run] Would add reaction :thumbsdown: to {reply_to_ts}")
            else:
                try:
                    if reaction_score >= 7.5:
                        slack_client.reactions_add(
                            channel=resolved_channel,
                            name="thumbsup",
                            timestamp=reply_to_ts
                        )
                    elif reaction_score <= 2.5:
                        slack_client.reactions_add(
                            channel=resolved_channel,
                            name="thumbsdown",
                            timestamp=reply_to_ts
                        )
                except SlackApiError as e:
                    if e.response["error"] != "already_reacted":
                        print(f"Error adding thumb reaction: {e}")
                    
            print(f'Added reactions for score: {reaction_score} (mapped to {rounded_score})')

        # Win/loss result reaction on original pick message — independent of score
        result = int(args.result)
        if result in (1, -1):
            result_emoji = "white_check_mark" if result == 1 else "x"
            if dry_run:
                print(f"[dry-run] Would add result reaction :{result_emoji}: to {reply_to_ts}")
            else:
                try:
                    slack_client.reactions_add(
                        channel=resolved_channel,
                        name=result_emoji,
                        timestamp=reply_to_ts
                    )
                except SlackApiError as e:
                    if e.response["error"] != "already_reacted":
                        print(f"Error adding result reaction: {e}")

        # DB update
        db_updates = []
        if args.update_score_db_openai:
            db_updates.append(("score_openai", "OpenAI"))
        if args.update_score_db_gemini:
            db_updates.append(("score_gemini", "Gemini"))
        if args.update_score_db:
            db_updates.append(("score", "General"))

        for col, label in db_updates:
            if dry_run:
                print(f"[dry-run] Would update temp.picks SET {col} = {reaction_score} WHERE slack_message_id = {reply_to_ts};")
            else:
                try:
                    subprocess.run(["psql", "-U", "postgres", "-d", "sports", "-c", f"UPDATE temp.picks SET {col} = {reaction_score} WHERE slack_message_id = {reply_to_ts};"], check=True)
                    print(f"Updated DB temp.picks with {label} score {reaction_score} for slack_message_id {reply_to_ts}")
                except subprocess.CalledProcessError as e:
                    print(f"Error updating DB ({label}): {e}")

    else:
        # Normal mode — post to the specified channel
        if dry_run:
            print(f"[dry-run] Would post to {channel_name}:\n{message[:100]}...")
            ts = "dry-run-ts"
            resolved_channel = "dry-run-channel"
        else:
            response = slack_client.chat_postMessage(
                channel=f"#{channel_name}",
                text=message
            )
            ts = response["ts"]
            resolved_channel = response["channel"]
            print(f"Message successfully posted to {channel_name} at ts {ts}.")

            # Save channel_name:ts for downstream thread replies
            # Use a channel-specific filename so different monitors don't overwrite each other
            ts_filename = f'slack-msg-ts-{channel_name}.txt'
            with open(ts_filename, 'w') as f:
                f.write(f'{channel_name}:{ts}')
            print(f'Saved {ts_filename}: {channel_name}:{ts}')

        # Add reactions to the initial post if score is provided
        if reaction_score is not None:
            rounded_score = min(10.0, max(0.0, round(reaction_score * 2) / 2))
            num_emoji = NUMBER_EMOJI.get(rounded_score)
            if num_emoji:
                if dry_run:
                    print(f"[dry-run] Would add reaction :{num_emoji}: to {ts}")
                else:
                    try:
                        slack_client.reactions_add(
                            channel=resolved_channel,
                            name=num_emoji,
                            timestamp=ts
                        )
                    except SlackApiError as e:
                        if e.response.get("error") != "already_reacted":
                            print(f"Error adding number reaction: {e}")

            if dry_run:
                if reaction_score >= 7.5:
                    print(f"[dry-run] Would add reaction :thumbsup: to {ts}")
                elif reaction_score <= 2.5:
                    print(f"[dry-run] Would add reaction :thumbsdown: to {ts}")
            else:
                try:
                    if reaction_score >= 7.5:
                        slack_client.reactions_add(
                            channel=resolved_channel,
                            name="thumbsup",
                            timestamp=ts
                        )
                    elif reaction_score <= 2.5:
                        slack_client.reactions_add(
                            channel=resolved_channel,
                            name="thumbsdown",
                            timestamp=ts
                        )
                except SlackApiError as e:
                    if e.response.get("error") != "already_reacted":
                        print(f"Error adding thumb reaction: {e}")

            print(f'Added reactions for score: {reaction_score} (mapped to {rounded_score})')

        # Win/loss result reaction — independent of score
        result = int(args.result)
        if result in (1, -1):
            result_emoji = "white_check_mark" if result == 1 else "x"
            if dry_run:
                print(f"[dry-run] Would add result reaction :{result_emoji}: to {ts}")
            else:
                try:
                    slack_client.reactions_add(
                        channel=resolved_channel,
                        name=result_emoji,
                        timestamp=ts
                    )
                except SlackApiError as e:
                    if e.response.get("error") != "already_reacted":
                        print(f"Error adding result reaction: {e}")

        # Try to get permalink
        # try:
        #     permalink_response = slack_client.chat_getPermalink(
        #         channel=resolved_channel,
        #         message_ts=ts
        #     )
        #     if permalink_response["ok"]:
        #         permalink = permalink_response["permalink"]
        #         with open("gemini-link.txt", "w") as f:
        #             f.write(permalink)
        #         print(f"Link written to gemini-link.txt: {permalink}")
        # except SlackApiError as e:
        #     print(f"Could not get permalink: {e}")

except SlackApiError as e:
    print(f"Error posting message: {e.response['error']}")
    sys.exit(1)
