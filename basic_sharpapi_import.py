import argparse
import datetime as dt
import json
import os
import requests
from dotenv import dotenv_values

parser = argparse.ArgumentParser(description="Fetch events from SharpAPI for a given date")
parser.add_argument("date", nargs="?", default=None, help="Target date (YYYY-MM-DD), default: today")
parser.add_argument("--date", "-d", dest="date_opt", default=None, help="Target date (YYYY-MM-DD)")
args = parser.parse_args()

target_date = args.date_opt or args.date or dt.date.today().strftime("%Y-%m-%d")

api_key = os.environ.get("SHARP_API_KEY") or dotenv_values(".env.local").get("SHARP_API_KEY")
headers = {'X-API-Key': api_key}

print(f"📡 Fetching SharpAPI events for {target_date}...")
response = requests.get(
    'https://api.sharpapi.io/api/v1/events',
    params={
        'date': target_date,
        'sportsbook': 'draftkings,fanduel'
    },
    headers=headers
)
data = response.json()
with open('sharp_api_data.json', 'w') as f:
    json.dump(data, f, indent=4)
print(f"💾 Saved events to sharp_api_data.json")