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
    message = sys.argv[1].strip()
    if not message:
        print("Error: Message is empty. Nothing to send.")
        sys.exit(0)
    arg2 = sys.argv[2]

    if int(arg2) > 0:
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

    # Parse optional argv[3] as a numeric score for emoji reaction on the pick message
    # > 0 → 👍, < 0 → 👎, 0 or missing → no reaction
    try:
        reaction_score = float(sys.argv[3])
    except (IndexError, ValueError):
        reaction_score = 0
except IndexError:
    message = "No message provided"
    channel_id = 1493698096801255485  # default to service-plays
    reaction_score = 0

# Set up the bot with default intents
intents = discord.Intents.default()
client = discord.Client(intents=intents)
not_found = False

@client.event
async def on_ready():
    print(f'Successfully logged in as {client.user}!')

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

            # Add a reaction to the original pick message based on the Gemini score
            if reaction_score > 0:
                await original_msg.add_reaction('👍')
                print(f'Added 👍 reaction (score: {reaction_score})')
            elif reaction_score < 0:
                await original_msg.add_reaction('👎')
                print(f'Added 👎 reaction (score: {reaction_score})')
        except discord.NotFound:
            print(f'Error: Original message {reply_to_id} not found in channel.')
            not_found = True
            continue

    elif (reply_to_id and not_found) or not reply_to_id:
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

        if first_msg and not not_found:
            # Save channel_id:message_id so the shell scripts can thread replies
            with open("discord-msg-id.txt", "w") as f:
                f.write(f"{channel_id}:{first_msg.id}")
            print(f"Message ID saved: {channel_id}:{first_msg.id}")

            # Also write gemini-link.txt for gemini310 channel (legacy Slack pattern)
            if sys.argv[2] == "gemini310" or not_found:
                guild_id = channel.guild.id
                jump_url = f"https://discord.com/channels/{guild_id}/{channel_id}/{first_msg.id}"
                discord_link = f"[View in Discord]({jump_url})"
                with open("gemini-link.txt", "w") as f:
                    f.write(discord_link)
                print(f"Link written to gemini-link.txt: {discord_link}")

        print('Message successfully posted.')
    else:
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