import discord
import asyncio
import sys

# --- Configuration ---
# REMEMBER: Never share your bot token with anyone or commit it to GitHub!
TOKEN = 'MTQ4NjAwMjU4MTAzMjQwMzA2Ng.GZaBcy.MV8iHYv-Oa7lp0P0T7YwgjZiuEUcp8ligHS7Tk' 
channel_id = 1493698096801255485

try:
    message = sys.argv[1]
    if sys.argv[2] == "nhl":
        channel_id = 1493688539865550848  # ID for #nhl in Wall Street Sports
    elif sys.argv[2] == "ufc":
        channel_id = 1493688539865550848  # ID for #ufc in Wall Street Sports
    elif sys.argv[2] == "gemini310":
        channel_id = 1493699742654529657
    elif sys.argv[2] == "tennis":
        channel_id = 1493699646462361691
    elif sys.argv[2] == "betsy":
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
    
    # Locate the specific channel
    channel = client.get_channel(channel_id)
    
    if channel:
        # Send the message, chunking if over Discord's 2000 char limit
        first_msg = None
        if len(message) <= 2000:
            first_msg = await channel.send(message)
        else:
            chunks = [message[i:i+2000] for i in range(0, len(message), 2000)]
            for chunk in chunks:
                sent = await channel.send(chunk)
                if first_msg is None:
                    first_msg = sent  # capture only the first chunk

        # Build a Discord jump link to the first message and write to gemini-link.txt
        # (mirrors slack3.py's gemini-link.txt pattern)
        if first_msg and sys.argv[2] == "gemini310":
            guild_id = channel.guild.id
            jump_url = f"https://discord.com/channels/{guild_id}/{channel_id}/{first_msg.id}"
            discord_link = f"[View in Discord]({jump_url})"
            with open("gemini-link.txt", "w") as f:
                f.write(discord_link)
            print(f"Link written to gemini-link.txt: {discord_link}")

        print('Message successfully posted.')
    else:
        print('Error: Could not find the specified channel. Does Betsy have read/send permissions?')
    
    # Close the bot connection after sending the message
    await client.close()

# Run the bot
client.run(TOKEN)