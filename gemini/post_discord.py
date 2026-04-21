# -*- coding: utf-8 -*-
"""
post_discord.py — synchronous Discord poster via REST API (no async).

Drops discord.py entirely; uses requests + Discord HTTP API v10.
This avoids on_ready / await race conditions that caused channel-not-found
errors even when permissions were correct.
"""

import sys
import os
import time
import argparse
import urllib.parse

import requests

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

TOKEN = 'MTQ4NjAwMjU4MTAzMjQwMzA2Ng.GZaBcy.MV8iHYv-Oa7lp0P0T7YwgjZiuEUcp8ligHS7Tk'

API_BASE = 'https://discord.com/api/v10'

HEADERS = {
    'Authorization': f'Bot {TOKEN}',
    'Content-Type':  'application/json',
    'User-Agent':    'BetsyBot/1.0',
}

NUMBER_EMOJI = {
    1:  '1️⃣',
    2:  '2️⃣',
    3:  '3️⃣',
    4:  '4️⃣',
    5:  '5️⃣',
    6:  '6️⃣',
    7:  '7️⃣',
    8:  '8️⃣',
    9:  '9️⃣',
    10: '🔟',
}

CHANNEL_MAP = {
    'service-plays': 1493698096801255485,
    'nhl':           1493688539865550848,
    'ufc':           1493688539865550848,
    'gemini310':     1493699742654529657,
    'tennis':        1493699646462361691,
    'betsy':         1493743600993960016,
}

MAX_RETRIES = 3
RETRY_WAIT  = 5  # seconds between retries

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def api_get(path):
    """GET from Discord API with retry on 5xx / rate-limit."""
    url = f'{API_BASE}{path}'
    for attempt in range(1, MAX_RETRIES + 1):
        r = requests.get(url, headers=HEADERS)
        if r.status_code == 200:
            return r.json()
        if r.status_code == 429:
            retry_after = r.json().get('retry_after', RETRY_WAIT)
            print(f'Rate limited — waiting {retry_after}s...')
            time.sleep(float(retry_after))
            continue
        if r.status_code >= 500:
            print(f'Discord 5xx on GET {path} (attempt {attempt}): {r.status_code}')
            time.sleep(RETRY_WAIT * attempt)
            continue
        print(f'Error {r.status_code} on GET {path}: {r.text}')
        return None
    return None


def api_post(path, payload):
    """POST to Discord API with retry on 5xx / rate-limit. Returns response JSON or None."""
    url = f'{API_BASE}{path}'
    for attempt in range(1, MAX_RETRIES + 1):
        r = requests.post(url, headers=HEADERS, json=payload)
        if r.status_code in (200, 201):
            return r.json()
        if r.status_code == 429:
            retry_after = r.json().get('retry_after', RETRY_WAIT)
            print(f'Rate limited — waiting {retry_after}s...')
            time.sleep(float(retry_after))
            continue
        if r.status_code >= 500:
            print(f'Discord 5xx on POST {path} (attempt {attempt}): {r.status_code}')
            time.sleep(RETRY_WAIT * attempt)
            continue
        # 4xx — log and give up (wrong perms, bad channel, etc.)
        print(f'Error {r.status_code} on POST {path}: {r.text}')
        return None
    return None


def api_put(path):
    """PUT (used for adding reactions). Returns True on success."""
    url = f'{API_BASE}{path}'
    for attempt in range(1, MAX_RETRIES + 1):
        r = requests.put(url, headers={**HEADERS, 'Content-Type': 'application/octet-stream'})
        if r.status_code == 204:
            return True
        if r.status_code == 429:
            retry_after = r.json().get('retry_after', RETRY_WAIT)
            print(f'Rate limited (reaction) — waiting {retry_after}s...')
            time.sleep(float(retry_after))
            continue
        if r.status_code >= 500:
            print(f'Discord 5xx on PUT {path} (attempt {attempt}): {r.status_code}')
            time.sleep(RETRY_WAIT * attempt)
            continue
        print(f'Error {r.status_code} on PUT {path}: {r.text}')
        return False
    return False


def send_message(channel_id, text):
    """Send a (possibly long) message to a channel, splitting at 2000 chars.
    Returns the first sent message dict, or None on failure."""
    first = None
    chunks = [text[i:i+2000] for i in range(0, len(text), 2000)]
    for chunk in chunks:
        result = api_post(f'/channels/{channel_id}/messages', {'content': chunk})
        if result is None:
            print('Failed to send message chunk.')
            return first
        if first is None:
            first = result
    return first


def add_reaction(channel_id, message_id, emoji):
    """Add a reaction emoji to a message."""
    encoded = urllib.parse.quote(emoji)
    api_put(f'/channels/{channel_id}/messages/{message_id}/reactions/{encoded}/@me')


def get_or_create_thread(channel_id, message_id, thread_name='Gemini Analysis'):
    """Create a thread on message_id, or return the existing thread id if already created."""
    data = api_post(
        f'/channels/{channel_id}/messages/{message_id}/threads',
        {'name': thread_name, 'auto_archive_duration': 1440},
    )
    if data:
        return data.get('id')
    # 160004 = thread already exists — fetch the message to get its thread id
    msg = api_get(f'/channels/{channel_id}/messages/{message_id}')
    if msg and msg.get('thread'):
        return msg['thread']['id']
    return None


def write_discord_link(channel_id, guild_id, message_id, link_file='gemini-link.txt'):
    jump_url = f'https://discord.com/channels/{guild_id}/{channel_id}/{message_id}'
    discord_link = f'[View in Discord]({jump_url})'
    with open(link_file, 'w') as f:
        f.write(discord_link)
    print(f'Link written to {link_file}: {discord_link}')


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

parser = argparse.ArgumentParser(description='Post a message to Discord (synchronous REST)')
parser.add_argument('message',   help='Message text to post')
parser.add_argument('channel',   nargs='?', default='service-plays',
                    help='Channel name (default: service-plays)')
parser.add_argument('--reply-to', type=int, default=None, metavar='MSG_ID',
                    help='Discord message ID to reply to in a thread')
parser.add_argument('--score',   type=float, default=0,
                    help='Gemini score for emoji reaction (>=7.5: 👍, <=2.5: 👎)')
args = parser.parse_args()

message        = args.message.strip()
channel_name   = args.channel
reply_to_id    = args.reply_to
reaction_score = args.score

if not message:
    print('Error: Message is empty. Nothing to send.')
    sys.exit(0)

# ---------------------------------------------------------------------------
# Resolve channel_id
# ---------------------------------------------------------------------------

if reply_to_id:
    # Thread-reply mode: read the channel that was saved when the original pick
    # was posted (format: "channel_id:message_id").
    channel_id = CHANNEL_MAP.get('service-plays')   # safe default
    for id_file in ['discord-msg-id.txt', '../discord-msg-id.txt']:
        if os.path.isfile(id_file):
            with open(id_file) as f:
                parts = f.read().strip().split(':')
                if len(parts) == 2:
                    try:
                        channel_id = int(parts[0])
                    except ValueError:
                        print(f'Warning: unexpected content in {id_file}: {parts[0]!r}, using default.')
            break
else:
    channel_id = CHANNEL_MAP.get(channel_name, CHANNEL_MAP['service-plays'])

# ---------------------------------------------------------------------------
# Main logic
# ---------------------------------------------------------------------------

if reply_to_id:
    # ------------------------------------------------------------------ #
    # Thread mode — post Gemini analysis as a thread under the pick msg  #
    # ------------------------------------------------------------------ #
    thread_id = get_or_create_thread(channel_id, reply_to_id)
    if thread_id is None:
        print(f'Error: Could not create/find thread for message {reply_to_id}.')
        sys.exit(1)

    result = send_message(thread_id, message)
    if result:
        print(f'Thread posted under message {reply_to_id}.')
    else:
        print('Error: Failed to post thread message.')
        sys.exit(1)

    # Reactions on the original pick message
    if reaction_score:
        digit     = min(10, max(1, int(reaction_score)))
        num_emoji = NUMBER_EMOJI.get(digit)
        if num_emoji:
            add_reaction(channel_id, reply_to_id, num_emoji)
        if reaction_score >= 7.5:
            add_reaction(channel_id, reply_to_id, '👍')
        elif reaction_score <= 2.5:
            add_reaction(channel_id, reply_to_id, '👎')
        print(f'Added reactions for score: {reaction_score} (digit {digit})')

else:
    # ------------------------------------------------------------------ #
    # Normal mode — post to the specified channel                         #
    # ------------------------------------------------------------------ #
    first_msg = send_message(channel_id, message)
    if first_msg is None:
        print('Error: Failed to post message.')
        sys.exit(1)

    msg_id   = int(first_msg['id'])
    guild_id = first_msg.get('guild_id')

    print('Message successfully posted.')

    # Save channel_id:message_id for downstream thread replies
    with open('discord-msg-id.txt', 'w') as f:
        f.write(f'{channel_id}:{msg_id}')
    print(f'Saved discord-msg-id.txt: {channel_id}:{msg_id}')

    # Write a clickable Discord link (used by monitor scripts)
    if guild_id:
        write_discord_link(channel_id, guild_id, msg_id)
    else:
        # guild_id may not be in the response for some channels — fetch it
        ch = api_get(f'/channels/{channel_id}')
        if ch and ch.get('guild_id'):
            write_discord_link(channel_id, ch['guild_id'], msg_id)