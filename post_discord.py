import discord
import asyncio
import sys
import os

# --- Configuration ---
# REMEMBER: Never share your bot token with anyone or commit it to GitHub!
TOKEN = 'MTQ4NjAwMjU4MTAzMjQwMzA2Ng.GZaBcy.MV8iHYv-Oa7lp0P0T7YwgjZiuEUcp8ligHS7Tk'
channel_id = 1493698096801255485
reply_to_id = None  # set when in thread-reply mode

try:
    message = sys.argv[1]
    arg2 = sys.argv[2]

    if arg2.isdigit():
        # Numeric arg → reply mode: arg2 is the Discord message ID to reply to
        reply_to_id = int(arg2)
        # Read channel_id from discord-msg-id.txt (try local dir then parent)
        for id_file in ["discord-msg-id.txt", "../discord-msg-id.txt"]:
            if os.path.isfile(id_file):
                with open(id_file) as f:
                    parts = f.read().strip().split(":")
                    if len(parts) == 2:
                        channel_id = int(parts[0])
                break
    elif arg2 == "nhl":
        channel_id = 1493688539865550848  # ID for #nhl in Wall Street Sports
    elif arg2 == "ufc":
        channel_id = 1493688539865550848  # ID for #ufc in Wall Street Sports
    elif arg2 == "gemini310":
        channel_id = 1493699742654529657
    elif arg2 == "tennis":
        channel_id = 1493699646462361691
    elif arg2 == "betsy":
        channel_id = 1493743600993960016
    else:
        channel_id = 1493698096801255485  # service-plays
except IndexError:
    message = "No message provided"
    channel_id = 1493698096801255485  # default to service-plays

# Set up the bot with default intents
intents = discord.Intents.default()
client = discord.Client(intents=intents)

@client.event
async def on_ready():
    print(f'Successfully logged in as {client.user}!')

    channel = client.get_channel(channel_id)

    if not channel:
        print('Error: Could not find the specified channel. Does Betsy have read/send permissions?')
        await client.close()
        return

    if reply_to_id:
        # --- Thread reply mode ---
        # Fetch the original message and reply to it so the Gemini analysis
        # appears as the first response in the thread of the original pick post.
        try:
            original_msg = await channel.fetch_message(reply_to_id)
            if len(message) <= 2000:
                await original_msg.reply(message)
            else:
                chunks = [message[i:i+2000] for i in range(0, len(message), 2000)]
                first = True
                for chunk in chunks:
                    if first:
                        await original_msg.reply(chunk)
                        first = False
                    else:
                        await channel.send(chunk)
            print(f'Reply successfully posted to message {reply_to_id}.')
        except discord.NotFound:
            print(f'Error: Original message {reply_to_id} not found in channel.')

    else:
        # --- Normal post mode ---
        first_msg = None
        if len(message) <= 2000:
            first_msg = await channel.send(message)
        else:
            chunks = [message[i:i+2000] for i in range(0, len(message), 2000)]
            for chunk in chunks:
                sent = await channel.send(chunk)
                if first_msg is None:
                    first_msg = sent  # capture only the first chunk

        if first_msg:
            # Save channel_id:message_id so the shell scripts can thread replies
            with open("discord-msg-id.txt", "w") as f:
                f.write(f"{channel_id}:{first_msg.id}")
            print(f"Message ID saved: {channel_id}:{first_msg.id}")

            # Also write gemini-link.txt for gemini310 channel (legacy Slack pattern)
            if sys.argv[2] == "gemini310":
                guild_id = channel.guild.id
                jump_url = f"https://discord.com/channels/{guild_id}/{channel_id}/{first_msg.id}"
                discord_link = f"[View in Discord]({jump_url})"
                with open("gemini-link.txt", "w") as f:
                    f.write(discord_link)
                print(f"Link written to gemini-link.txt: {discord_link}")

        print('Message successfully posted.')

    await client.close()

# Run the bot
import time

MAX_RETRIES = 3
for attempt in range(1, MAX_RETRIES + 1):
    try:
        client.run(TOKEN)
        break  # success — exit retry loop
    except discord.errors.DiscordServerError as e:
        print(f"Discord 503 error (attempt {attempt}/{MAX_RETRIES}): {e}")
        if attempt < MAX_RETRIES:
            wait = 5 * attempt  # 5s, 10s, 15s
            print(f"Retrying in {wait}s...")
            time.sleep(wait)
        else:
            print("Max retries reached. Message was not sent.")
            raise