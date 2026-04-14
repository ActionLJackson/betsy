import discord
import asyncio
import sys
import requests

# --- Configuration ---
# REMEMBER: Never share your bot token with anyone or commit it to GitHub!
TOKEN = 'MTQ4NjAwMjU4MTAzMjQwMzA2Ng.GZaBcy.MV8iHYv-Oa7lp0P0T7YwgjZiuEUcp8ligHS7Tk' 
CHANNEL_ID = 1493698096801255485  # ID for #service-plays in Wall Street Sports

# def get_channel_id_by_name(guild_id, channel_name, bot_token):
#     url = f"https://discord.com/api/v10/guilds/{guild_id}/channels"
#     headers = {"Authorization": f"Bot {bot_token}"}
    
#     response = requests.get(url, headers=headers)
#     channels = response.json()
    
#     for channel in channels:
#         if channel["name"] == channel_name:
#             return channel["id"]
    
#     return None

try:
    message = sys.argv[1]
    channel_name = CHANNEL_ID
except IndexError as e:
    print(f"Error: {e}")
    sys.exit(1)


# Set up the bot with default intents
intents = discord.Intents.default()
client = discord.Client(intents=intents)

@client.event
async def on_ready():
    print(f'Successfully logged in as {client.user}!')
    
    # Locate the specific channel
    channel = client.get_channel(CHANNEL_ID)
    
    if channel:
        # Send the message as Betsy
        await channel.send(sys.argv[1])
        print('Message successfully posted.')
    else:
        print('Error: Could not find the specified channel. Does Betsy have read/send permissions?')
    
    # Close the bot connection after sending the message
    await client.close()

# Run the bot
client.run(TOKEN)