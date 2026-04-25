#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
delete_service_plays.py

Reads today's messages from #ai-service-plays and deletes any message
authored by Eric Cohen or Zachary Cohen.

Usage:
    python3 delete_service_plays.py
    python3 delete_service_plays.py --dry-run   # preview, don't actually delete
"""

import slack
import asyncio
import argparse
import datetime
import sys

TOKEN = 'MTQ4NjAwMjU4MTAzMjQwMzA2Ng.GZaBcy.MV8iHYv-Oa7lp0P0T7YwgjZiuEUcp8ligHS7Tk'

CHANNEL_ID = 1493698096801255485  # #ai-service-plays 

# Display names (case-insensitive partial match)
TARGET_NAMES = {"Eric Cohen", "Zachary Cohen"}

parser = argparse.ArgumentParser(description="Delete Eric/Zachary Cohen picks from #ai-service-plays")
parser.add_argument("--dry-run", action="store_true",
                    help="Print what would be deleted without actually deleting")
parser.add_argument("--days", type=float, default=1.0,
                    help="How many days back to scan (default: 1 = today)")
args = parser.parse_args()

intents = slack.Intents.default()
intents.message_content = True
client = slack.Client(intents=intents)


def is_target_author(member_or_user) -> bool:
    """Return True if the message author is Eric Cohen or Zachary Cohen."""
    name = ""
    if member_or_user is None:
        return False
    # Prefer server nickname, fall back to global display_name, then username
    if hasattr(member_or_user, "nick") and member_or_user.nick:
        name = member_or_user.nick
    elif hasattr(member_or_user, "display_name"):
        name = member_or_user.display_name
    else:
        name = str(member_or_user)
    return name.lower().strip() in TARGET_NAMES


@client.event
async def on_ready():
    print(f"Logged in as {client.user}")
    deleted = 0
    skipped = 0

    try:
        channel = await client.fetch_channel(CHANNEL_ID)
    except slack.NotFound:
        print(f"ERROR: Channel {CHANNEL_ID} not found.")
        await client.close()
        return

    # Scan back 'days' worth of messages
    after_dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=args.days)
    print(f"Scanning #{channel.name} for messages after {after_dt.strftime('%Y-%m-%d %H:%M UTC')} ...")
    print(f"Mode: {'DRY RUN' if args.dry_run else 'LIVE DELETE'}")
    print(("-" * 60))

    async for msg in channel.history(limit=None, after=after_dt, oldest_first=True):
        author = msg.author
        if is_target_author(author):
            display = getattr(author, "display_name", str(author))
            preview = msg.content[:80].replace("\n", " ")
            print(f"[{'DRY RUN' if args.dry_run else 'DELETE'}] {display}: {preview!r}")
            if not args.dry_run:
                try:
                    await msg.delete()
                    deleted += 1
                    await asyncio.sleep(0.5)   # rate-limit friendly
                except slack.Forbidden:
                    print(f"  ⚠️  No permission to delete message {msg.id}")
                    skipped += 1
                except slack.HTTPException as e:
                    print(f"  ⚠️  HTTP error deleting {msg.id}: {e}")
                    skipped += 1
            else:
                deleted += 1
        # else:
        #     print(f"  keep: {getattr(msg.author,'display_name',str(msg.author))}")

    action = "Would delete" if args.dry_run else "Deleted"
    print(("-" * 60))
    print(f"{action} {deleted} message(s). Skipped/errors: {skipped}.")
    await client.close()


import time

MAX_RETRIES = 3
for attempt in range(1, MAX_RETRIES + 1):
    try:
        client.run(TOKEN)
        break
    except slack.errors.slackServerError as e:
        print(f"slack 503 error (attempt {attempt}/{MAX_RETRIES}): {e}")
        if attempt < MAX_RETRIES:
            wait = 5 * attempt
            print(f"Retrying in {wait}s...")
            time.sleep(wait)
        else:
            print("Max retries reached.")
            sys.exit(1)
