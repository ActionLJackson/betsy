#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#from asyncio.unix_events import _UnixSelectorEventLoop
from bs4 import BeautifulSoup
import re
import datetime as dt
import psycopg2
import sys
import os
import gzip

from dk_splits_db import ensure_dk_line_columns, parse_vsin_section_date, upsert_dk_game, extract_dk_home_lines
from nhl_team_map import normalize_nhl_team

try:
   conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
except Exception as e:
   print(("I am unable to connect to the database: " , e))
   exit(1)
conn.autocommit = True
cur = conn.cursor()
ensure_dk_line_columns(cur)
try:
    print_all = bool(sys.argv[1] == "print")
except:
    print_all = False

from subprocess import call

today_ = dt.datetime.now()
strdate = today_.strftime("%Y-%m-%d")   
date = strdate
filename = "selenium/dk-" + strdate + ".all"
if print_all:
    call([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK", filename])
    call(["cp", filename + ".html", "todays_splits/dk.all.html"])
        
with gzip.open(filename + ".html.gz", 'rb') as fp:
    soup = BeautifulSoup(fp, "html.parser")
        
def parse_perc(text):
    # Remove any arrows or extra whitespace
    text = re.sub(r'[▲▼]', '', text).strip()
    match = re.search(r'(\d+)%', text)
    try:
        d = int(match.group(1))
    except:
        d = -1
    return d


def parse_line(text):
    cleaned = text.replace('\u2212', '-').replace(',', '').strip().upper()
    if cleaned in {'', '-', 'N/A'}:
        return None
    if cleaned in {'PK', 'PICK', 'PICKEM', "PICK'EM", 'EVEN'}:
        return 0.0
    match = re.search(r'[+-]?\d+(?:\.\d+)?', cleaned)
    return float(match.group(0)) if match else None

def parse_dkid(row):
    # New method: find the data-gamecode attribute in the action cell
    btn = row.find('button', class_='sp-act-history')
    if btn and btn.has_attr('data-gamecode'):
        return btn['data-gamecode']
    return "n/a"

TEAM_NAME_MAPPING = {
    # State abbreviations
    'Ball ST': 'Ball State',
    'Ohio ST': 'Ohio State',
    'Mississippi ST': 'Mississippi State',
    'Kent ST': 'Kent State',
    'Penn ST': 'Penn State',
    'Florida ST': 'Florida State',
    'Iowa ST': 'Iowa State',
    'Illinois ST': 'Illinois State',
    'SE Missouri ST': 'Southeast Missouri State',
    'Arkansas ST': 'Arkansas State',
    'Kansas ST': 'Kansas State',
    'Morgan ST': 'Morgan State',
    'Nicholls ST': 'Nicholls State',
    'Utah ST': 'Utah State',
    'Missouri ST': 'Missouri State',
    'Georgia ST': 'Georgia State',
    'Texas ST': 'Texas State',
    'Fresno ST': 'Fresno State',
    'Oregon ST': 'Oregon State',
    'Colorado ST': 'Colorado State',
    'Washington ST': 'Washington State',
    'Arizona ST': 'Arizona State',
    'Portland ST': 'Portland State',
    'New Mexico ST': 'New Mexico State',
    'Weber ST': 'Weber State',
    'Montana ST': 'Montana State',

    # Other abbreviations and standardizations
    'C Conn ST': 'Central Connecticut State',
    'Southern Miss': 'Southern Mississippi',
    'UConn': 'Connecticut',
    'UMass': 'Massachusetts',
    'UTSA': 'UT San Antonio',
    'LIU': 'Long Island University',
    'SE Louisiana': 'Southeastern Louisiana',
    'UTEP': 'UT El Paso',
    'LSU': 'Louisiana State',
    'USC': 'Southern California',
    'SMU': 'Southern Methodist',
    'BYU': 'Brigham Young',
    'Albany NY': 'Albany',
    'Ole Miss': 'Mississippi'
}

def translate_team_name(name, mapping):
    """
    Translates a team name using the provided mapping table.
    If no mapping exists, it returns the original name.
    """
    return mapping.get(name, name)

def translate_team_name_to_code(team_name):
    teams = {
        "Atlanta Braves": "ATL",
        "Arizona Diamondbacks": "ARI",
        "Chicago Cubs": "CHC",
        "Cincinnati Reds": "CIN",
        "San Francisco Giants": "SFO",
        "Houston Astros": "HOU",
        "St Louis Cardinals": "STL",
        "Colorado Rockies": "COL",
        "Kansas City Royals": "KAN",
        "Los Angeles Angels": "LAA",
        "Los Angeles Dodgers": "LAD",
        "Miami Marlins": "MIA",
        "Detroit Tigers": "DET",
        "New York Yankees": "NYY",
        "Athletics": "OAK",
        "Tampa Bay Rays": "TAM",
        "Pittsburgh Pirates": "PIT",
        "Minnesota Twins": "MIN",
        "Toronto Blue Jays": "TOR",
        "Philadelphia Phillies": "PHI",
        "Washington Nationals": "WAS",
        "Chicago White Sox": "CWS",
        "Cleveland Guardians": "CLE",
        "San Diego Padres": "SDG",
        "Texas Rangers": "TEX",
        "Boston Red Sox": "BOS",
        "New York Mets": "NYM",
        "Milwaukee Brewers": "MIL",
        "Baltimore Orioles": "BAL",
        "Seattle Mariners": "SEA"
    }
    matching_teams = [team_code for team, team_code in list(teams.items()) if team_name.lower() in team.lower()]
    if matching_teams:
        return matching_teams[0]
    else:
        print("no conversion found")
        return team_name


all_sports_containers = soup.find_all(class_='sp-table-wrap')

for container in all_sports_containers:
    table = container.find('table', class_='sp-table')
    if not table:
        continue
        
    for thead in table.find_all('thead'):
        tbody = thead.find_next_sibling('tbody')
        if not tbody:
            continue

        # Extract the heading text (e.g., "NBA - Sunday, Mar 29")
        headers = [header.text.strip() for header in thead.find_all('th')]
        
        print()
        print("Section Found")
        print("Headers:", headers)

        sport_id = ""
        try:
            # Parsing "NBA - Sunday, Mar 29"
            sport_id = headers[0].split("-", 1)[0].strip()
            date = parse_vsin_section_date(thead.find("th"))
            print("sport:", sport_id, "date:", date.strftime('%Y-%m-%d'))
        except Exception as e:
            print("Date parsing error:", e)
            date = dt.datetime.now().date()

        # 2. Iterate through rows in pairs (Away row, then Home row)
        all_rows = tbody.find_all('tr', class_='sp-row')
        for i in range(0, len(all_rows), 2):
            try:
                away_row = all_rows[i]
                home_row = all_rows[i+1]
                
                away_data = away_row.find_all('td')
                home_data = home_row.find_all('td')
                
                if len(away_data) < 11: continue

                # 3. Get Game ID and Team Names
                gameid = parse_dkid(away_row)
                if gameid == "n/a":
                    gameid = None
                
                # Find team links using the new class
                away_team_link = away_row.find('a', class_='sp-team-link')
                home_team_link = home_row.find('a', class_='sp-team-link')
                
                if not away_team_link or not home_team_link:
                    continue
                    
                away_team = away_team_link.text.strip()
                home_team = home_team_link.text.strip()
                
                # Clean names for specific sports as per original script
                if sport_id in ["NFL", "NBA"]:
                    away_team = away_team.split()[-1]
                    home_team = home_team.split()[-1]
                elif sport_id == "MLB":
                    away_team = translate_team_name_to_code(away_team)
                    home_team = translate_team_name_to_code(home_team)
                elif sport_id == "NHL":
                    away_team = normalize_nhl_team(away_team)
                    home_team = normalize_nhl_team(home_team)
                else:
                    away_team = translate_team_name(away_team, TEAM_NAME_MAPPING)
                    home_team = translate_team_name(home_team, TEAM_NAME_MAPPING)

                # 4. Extract Percentages
                # Spread: Handle (3), Bets (4)
                handle_rl = parse_perc(away_data[3].text)
                tickets_rl = parse_perc(away_data[4].text)
                
                # Total: Handle (6), Bets (7)
                handle_total = parse_perc(away_data[6].text)
                tickets_total = parse_perc(away_data[7].text)
                
                # Moneyline: Handle (9), Bets (10)
                handle_ml = parse_perc(away_data[9].text)
                tickets_ml = parse_perc(away_data[10].text)
                home_data = home_row.find_all('td') if home_row else []
                line_spread, line_total, line_moneyline = extract_dk_home_lines(away_data, home_data)

                print(("\nGame: {} @ {}".format(away_team, home_team)))
                print(("ID: {} | Date: {}".format(gameid, date.strftime('%Y-%m-%d'))))
                print(("Spread: H:{}% B:{}% | Total: H:{}% B:{}% | ML: H:{}% B:{}%".format(
                    handle_rl, tickets_rl, handle_total, tickets_total, handle_ml, tickets_ml)))

                result = upsert_dk_game(
                    cur,
                    tickets_spread=tickets_rl,
                    tickets_total=tickets_total,
                    tickets_moneyline=tickets_ml,
                    cash_spread=handle_rl,
                    cash_total=handle_total,
                    cash_moneyline=handle_ml,
                    line_spread=line_spread,
                    line_total=line_total,
                    line_moneyline=line_moneyline,
                    dk_id=gameid,
                    sport=sport_id,
                    game_date=date,
                    away_team=away_team,
                    home_team=home_team,
                )
                if result:
                    print(f"DK {result[1]} successful! DB ID: {result[0]}")

            except Exception as e:
                print(("Error processing row pair:", e))
                continue
