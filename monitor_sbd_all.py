#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import psycopg2
import urllib.request
import json
from datetime import datetime
from zoneinfo import ZoneInfo
import sys

# 1. Connect to PostgreSQL
try:
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
except Exception as e:
    print("I am unable to connect to the database: ", e)
    sys.exit(1)
conn.autocommit = True
cur = conn.cursor()

# 2. Define Team Abbreviation Translation Mappings
TEAM_CODE_MAPPING = {
    "ATH": "OAK",
    "WSH": "WAS",
    "SF": "SFO",
    "TB": "TAM",
    "SD": "SDG",
    "KC": "KAN",
    "CHC": "CUB"
}

def clean_team_code(code):
    if not code:
        return ""
    code_upper = code.upper().strip()
    return TEAM_CODE_MAPPING.get(code_upper, code_upper)

# 3. Helper to parse percentage float values
def parse_split_value(val):
    if val is None:
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None

# 4. Fetch the SportsBettingDime MLB trends API
url = "https://www.sportsbettingdime.com/wp-json/adpt/v1/mlb-odds?format=us"
req = urllib.request.Request(
    url, 
    headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    }
)

print(f"Fetching SBD splits from: {url}")
try:
    with urllib.request.urlopen(req) as response:
        payload = json.loads(response.read().decode('utf-8'))
except Exception as e:
    print("Error fetching SBD API:", e)
    sys.exit(1)

matches = payload.get("data", [])
print(f"Found {len(matches)} matches in SBD feed.\n")

# 5. Process matches and update DB
query = """
UPDATE sports.data SET
    tickets_sbd = %s,
    cash_sbd = %s,
    tickets_sbd_t = %s,
    cash_sbd_t = %s,
    tickets_sbd_ml = %s,
    cash_sbd_ml = %s
WHERE left(sport, 3) = 'MLB'
  AND date::date = %s::date
  AND (away_team = %s OR home_team = %s)
RETURNING id
"""

for match in matches:
    try:
        competitors = match.get("competitors", {})
        home = competitors.get("home", {})
        away = competitors.get("away", {})
        
        home_code = clean_team_code(home.get("abbreviation", home.get("abbr", "")))
        away_code = clean_team_code(away.get("abbreviation", away.get("abbr", "")))
        
        if not home_code or not away_code:
            print(f"Skipping match, missing team codes: {home} vs {away}")
            continue
            
        # Parse and convert UTC time to US/Eastern timezone to get the correct game date
        scheduled_utc_str = match.get("scheduled")
        if not scheduled_utc_str:
            print(f"Skipping match {away_code} @ {home_code}, missing scheduled time")
            continue
            
        scheduled_utc = datetime.fromisoformat(scheduled_utc_str.replace("Z", "+00:00"))
        eastern_tz = ZoneInfo("America/New_York")
        scheduled_est = scheduled_utc.astimezone(eastern_tz)
        game_date = scheduled_est.date()
        
        betting_splits = match.get("bettingSplits")
        if not betting_splits:
            print(f"No betting splits found for {away_code} @ {home_code} on {game_date.strftime('%Y-%m-%d')}")
            continue
            
        # Extract Spread splits (Away team)
        spread_splits = betting_splits.get("spread", {})
        away_spread = spread_splits.get("away", {})
        tickets_sbd = parse_split_value(away_spread.get("betsPercentage"))
        cash_sbd = parse_split_value(away_spread.get("stakePercentage"))
        
        # Extract Total splits (Over)
        total_splits = betting_splits.get("total", {})
        over_total = total_splits.get("over", {})
        tickets_sbd_t = parse_split_value(over_total.get("betsPercentage"))
        cash_sbd_t = parse_split_value(over_total.get("stakePercentage"))
        
        # Extract Moneyline splits (Away team)
        ml_splits = betting_splits.get("moneyline", {})
        away_ml = ml_splits.get("away", {})
        tickets_sbd_ml = parse_split_value(away_ml.get("betsPercentage"))
        cash_sbd_ml = parse_split_value(away_ml.get("stakePercentage"))
        
        print(f"Game: {away_code} @ {home_code} | Date: {game_date.strftime('%Y-%m-%d')}")
        print(f"  Spread: Cash: {cash_sbd}% / Tix: {tickets_sbd}%")
        print(f"  Total:  Cash: {cash_sbd_t}% / Tix: {tickets_sbd_t}%")
        print(f"  ML:     Cash: {cash_sbd_ml}% / Tix: {tickets_sbd_ml}%")
        
        # Run database update
        cur.execute(query, (
            tickets_sbd, cash_sbd,
            tickets_sbd_t, cash_sbd_t,
            tickets_sbd_ml, cash_sbd_ml,
            game_date,
            away_code, home_code
        ))
        
        if cur.rowcount > 0:
            updated_rows = cur.fetchall()
            print(f"  SBD Update Successful! DB Record ID(s): {[r[0] for r in updated_rows]}")
        else:
            print("  No matching DB record found to update.")
            
    except Exception as e:
        print(f"Error processing match: {e}")
        continue

cur.close()
conn.close()
print("\nDone processing SBD splits.")
