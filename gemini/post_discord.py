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
        if len(message) <= 2000:
            await channel.send(message)
        else:
            chunks = [message[i:i+2000] for i in range(0, len(message), 2000)]
            for chunk in chunks:
                await channel.send(chunk)

        print('Message successfully posted.')
    else:
        print('Error: Could not find the specified channel. Does Betsy have read/send permissions?')
    
    # Close the bot connection after sending the message
    await client.close()

# Run the bot
client.run(TOKEN)