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

from dk_splits_db import parse_vsin_section_date

try:
   conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
except Exception as e:
   print("I am unable to connect to the database:", e)
   exit(1)
conn.autocommit = True
cur = conn.cursor()
try:
    print_all = bool(sys.argv[1] == "print")
except:
    print_all = False

from subprocess import call

today_ = dt.datetime.now()
strdate = today_.strftime("%Y-%m-%d")   
date = strdate
filename = "selenium/circa-" + strdate + ".all"
if print_all:
    user_arg = os.environ.get("VSIN_COOKIE_USER", "auto")
    call([sys.executable, "./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=circa", filename, f"--user={user_arg}"])
    call(["cp", filename + ".html", "todays_splits/circa.all.html"])


with gzip.open(filename + ".html.gz", 'rb') as fp:
        soup = BeautifulSoup(fp, "html.parser")

try:
    from update_dk_circa_browser import parse_tab_splits
    res_circa = parse_tab_splits(soup, "CIRCA", cur, dry_run=False, quiet=False)
    print(f"[monitor_circa_all] parse_tab_splits updated {res_circa.get('updated_circa', 0)} Circa games.")
except Exception as _circa_err:
    print(f"[monitor_circa_all] parse_tab_splits fallback notice: {_circa_err}")
        
def parse_perc(text):
    # Remove any arrows or extra whitespace
    text = re.sub(r'[▲▼]', '', text).strip()
    match = re.search(r'(\d+)%', text)
    try:
        d = int(match.group(1))
    except:
        d = -1
    return d

def parse_dkid(text):
    match = re.match(r'.+outcomes=(.+)',text)
    try:
        d = match.group(1)
    except:
        d = "n/a"
    return d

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

        sport_name_th = thead.find('th', class_='sp-sport-name') or thead.find('th')
        if not sport_name_th:
            continue
        
        sport_id = "ALL"
        date = dt.datetime.now().date()
        
        try:
            link = sport_name_th.find('a')
            if link:
                sport_id = link.text.split('-')[0].strip()
            date = parse_vsin_section_date(sport_name_th)
            print()
            print("sport:", sport_id, "date:", date.strftime('%Y-%m-%d'))
        except Exception as e:
            print("Error parsing header:", e)

        query = """
        UPDATE sports.data
        SET tickets_circa = %s,
            tickets_circa_t = %s,
            tickets_circa_ml = %s,
            cash_circa = %s,
            cash_circa_t = %s,
            cash_circa_ml = %s
        WHERE id = (
            SELECT id
            FROM sports.data
            WHERE (
                (%s IS NOT NULL AND %s != 'n/a' AND dk_id = %s)
                OR (
                    date::date = %s::date
                    AND (UPPER(sport) = UPPER(%s) OR LEFT(UPPER(sport), 3) = LEFT(UPPER(%s), 3))
                    AND (
                        (away_team = %s AND home_team = %s)
                        OR (away_team ILIKE %s AND home_team ILIKE %s)
                    )
                )
            )
            ORDER BY
                CASE WHEN %s IS NOT NULL AND %s != 'n/a' AND dk_id = %s THEN 0 ELSE 1 END,
                id ASC
            LIMIT 1
        )
        RETURNING id;
        """

        # Iterate through rows in pairs (Away row, then Home row)
        all_rows = tbody.find_all('tr', class_='sp-row')
        for i in range(0, len(all_rows), 2):
            try:
                away_row = all_rows[i]
                home_row = all_rows[i+1]
                
                away_data = away_row.find_all('td')
                home_data = home_row.find_all('td')
                
                if len(away_data) < 11: continue

                # Get Game ID and Team Names
                gameid = "n/a"
                btn = away_row.find('button', class_='sp-act-history')
                if btn and btn.has_attr('data-gamecode'):
                    gameid = btn['data-gamecode']
                
                # Find team links
                away_team_link = away_row.find('a', class_='sp-team-link')
                home_team_link = home_row.find('a', class_='sp-team-link')
                
                if not away_team_link or not home_team_link:
                    continue
                    
                away_team = away_team_link.text.strip()
                home_team = home_team_link.text.strip()
                
                # Clean names for specific sports
                if sport_id in ["NFL", "NBA"]:
                    away_team = away_team.split()[-1]
                    home_team = home_team.split()[-1]
                elif sport_id == "MLB":
                    away_team = translate_team_name_to_code(away_team)
                    home_team = translate_team_name_to_code(home_team)
                elif sport_id == "NHL":
                    away_team = away_team.split()[0]
                    home_team = home_team.split()[0]
                else:
                    away_team = translate_team_name(away_team, TEAM_NAME_MAPPING)
                    home_team = translate_team_name(home_team, TEAM_NAME_MAPPING)

                # Extract Percentages
                # Spread: Handle (3), Bets (4)
                handle_rl = parse_perc(away_data[3].text)
                tickets_rl = parse_perc(away_data[4].text)
                
                # Total: Handle (6), Bets (7)
                handle_total = parse_perc(away_data[6].text)
                tickets_total = parse_perc(away_data[7].text)
                
                # Moneyline: Handle (9), Bets (10)
                handle_ml = parse_perc(away_data[9].text)
                tickets_ml = parse_perc(away_data[10].text)

                game_date_str = date.strftime('%Y-%m-%d') if hasattr(date, 'strftime') else str(date)
                print("game: {} @ {} dkid: {} date: {} tickets_rl: {} tickets_total: {} tickets_ml: {} handle_rl: {} handle_total: {} handle_ml: {}".format(away_team, home_team, gameid, game_date_str, tickets_rl, tickets_total, tickets_ml, handle_rl, handle_total, handle_ml))

                g_date = date.date() if isinstance(date, dt.datetime) else date
                cur.execute(query, (
                    tickets_rl, tickets_total, tickets_ml, handle_rl, handle_total, handle_ml,
                    gameid, gameid, gameid,
                    g_date,
                    sport_id, sport_id,
                    away_team, home_team,
                    f"%{away_team}%", f"%{home_team}%",
                    gameid, gameid, gameid
                ))
                
                if cur.rowcount > 0:
                    res = cur.fetchone()
                    print("Circa Update Successful! DB ID:", res[0])
                else:
                    print("No record found in DB to update.")

            except Exception as e:
                print("Error processing row pair:", e)
                continue
            
       

