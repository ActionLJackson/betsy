import discord
import asyncio
import sys
import os

import argparse

TOKEN = 'MTQ4NjAwMjU4MTAzMjQwMzA2Ng.GZaBcy.MV8iHYv-Oa7lp0P0T7YwgjZiuEUcp8ligHS7Tk'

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

parser = argparse.ArgumentParser(description='Post a message to Discord')
parser.add_argument('message',    help='Message text to post')
parser.add_argument('channel',    nargs='?', default='service-plays',
                    help='Channel name (default: service-plays)')
parser.add_argument('--reply-to', type=int, default=None, metavar='MSG_ID',
                    help='Discord message ID to reply to in a thread')
parser.add_argument('--score',    type=float, default=0,
                    help='Gemini score for emoji reaction (>0: 👍, <0: 👎)')
args = parser.parse_args()

message       = args.message.strip()
channel_name  = args.channel
reply_to_id   = args.reply_to
reaction_score = args.score

if not message:
    print('Error: Message is empty. Nothing to send.')
    import sys; sys.exit(0)

# Resolve channel_id
if reply_to_id:
    # Thread-reply mode: read the saved channel from discord-msg-id.txt
    channel_id = CHANNEL_MAP.get('service-plays')  # safe default
    for id_file in ['discord-msg-id.txt', '../discord-msg-id.txt']:
        if os.path.isfile(id_file):
            with open(id_file) as f:
                parts = f.read().strip().split(':')
                if len(parts) == 2:
                    try:
                        channel_id = int(parts[0])
                    except ValueError:
                        print(f'Warning: discord-msg-id.txt has unexpected content: {parts[0]!r}, using default channel.')
            break
else:
    channel_id = CHANNEL_MAP.get(channel_name, 1493698096801255485)

# Set up the bot with default intents
intents = discord.Intents.default()
client = discord.Client(intents=intents)

@client.event
async def on_ready():
    print(f'Successfully logged in as {client.user}!')
    not_found = False
    try:
        channel = await client.fetch_channel(channel_id)
    except discord.NotFound:
        print('Error: Could not find the specified channel. Does Betsy have read/send permissions?')
        await client.close()
        return

    # Guard against blank messages (e.g. Gemini returned empty output)
    if not message.strip():
        print('Error: Message is empty — nothing to send. Skipping.')
        await client.close()
        return

    if reply_to_id:
        # --- Thread mode ---
        # Create a thread on the original pick message and post the Gemini
        # analysis as the first message inside it.
        try:
            original_msg = await channel.fetch_message(reply_to_id)
            # Thread name: first 80 chars of the pick text (max 100 allowed by Discord)
            thread_name = "Gemini Analysis"
            try:
                thread = await original_msg.create_thread(name=thread_name)
            except discord.errors.HTTPException as e:
                if e.code == 160004:  # Thread already exists — just use it
                    thread = original_msg.thread
                else:
                    raise
            if len(message) <= 2000:
                await thread.send(message)
            else:
                chunks = [message[i:i+2000] for i in range(0, len(message), 2000)]
                for chunk in chunks:
                    await thread.send(chunk)
            print(f'Thread posted under message {reply_to_id}.')

            # Reactions: keycap digit (floor .5) + 👍 if >=7.5 / 👎 if <=2.5
            if reaction_score:
                digit = min(10, max(1, int(reaction_score)))  # floor .5, clamp 1-10
                num_emoji = NUMBER_EMOJI.get(digit)
                if num_emoji:
                    await original_msg.add_reaction(num_emoji)
                if reaction_score >= 7.5:
                    await original_msg.add_reaction('\U0001f44d')  # 👍
                elif reaction_score <= 2.5:
                    await original_msg.add_reaction('\U0001f44e')  # 👎
                print(f'Added reactions for score: {reaction_score} (digit {digit})')


        except discord.NotFound:
            print(f'Error: Original message {reply_to_id} not found in channel.')
            not_found = True

    elif (reply_to_id and not_found):
        # --- Normal post in gemini channel mode ---
        try:
            channel = await client.fetch_channel(CHANNEL_MAP.get(channel_name, 1493698096801255485))
        except discord.NotFound:
            print('Error: Could not find the specified channel. Does Betsy have read/send permissions?')
            await client.close()
            return
        first_msg = None
        if len(message) <= 2000:
            first_msg = await channel.send(message)
        else:
            chunks = [message[i:i+2000] for i in range(0, len(message), 2000)]
            for chunk in chunks:
                sent = await channel.send(chunk)
                if first_msg is None:
                    first_msg = sent  # capture only the first chunk

        if first_msg and not not_found:
                guild_id = channel.guild.id
                jump_url = f"https://discord.com/channels/{guild_id}/{channel_id}/{first_msg.id}"
                discord_link = f"[View in Discord]({jump_url})"
                with open("gemini-link.txt", "w") as f:
                    f.write(discord_link)
                print(f"Link written to gemini-link.txt: {discord_link}")

        print('Message successfully posted.')
    else:
        # --- Normal post channel mode ---
        try:
            channel = await client.fetch_channel(CHANNEL_MAP.get('gemini310', 1493698096801255485))
        except discord.NotFound:
            print('Error: Could not find the specified channel. Does Betsy have read/send permissions?')
            await client.close()
            return
        first_msg = None
        if len(message) <= 2000:
            first_msg = await channel.send(message)
        else:
            chunks = [message[i:i+2000] for i in range(0, len(message), 2000)]
            for chunk in chunks:
                sent = await channel.send(chunk)
                if first_msg is None:
                    first_msg = sent  # capture only the first chunk

        if first_msg and not not_found:
                guild_id = channel.guild.id
                jump_url = f"https://discord.com/channels/{guild_id}/{channel_id}/{first_msg.id}"
                discord_link = f"[View in Discord]({jump_url})"
                with open("gemini-link.txt", "w") as f:
                    f.write(discord_link)
                print(f"Link written to gemini-link.txt: {discord_link}")

        print('Message successfully posted.')
        print("Error: Could not find the specified channel. Does Betsy have read/send permissions?")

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