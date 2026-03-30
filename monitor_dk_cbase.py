# -*- coding: utf-8 -*-
#from asyncio.unix_events import _UnixSelectorEventLoop
from bs4 import BeautifulSoup
import re
import datetime as dt
import psycopg2
import sys
import os
import gzip

try:
   conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
except Exception as e:
   print "I am unable to connect to the database: " , e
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
filename = "selenium/dk-" + strdate + ".cbase.html.gz"
if print_all:
    call(["python3", "test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&sport=cbase", filename])

with gzip.open(filename) as fp:
        soup = BeautifulSoup(fp, "html.parser")
        
def parse_perc(text):
    match = re.match('^(\d+)%',text)
    try:
        d = int(match.group(1))
    except:
        d = -1
    return d

def parse_dkid(text):
    match = re.match('.+outcomes=(.+)',text)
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
    matching_teams = [team_code for team, team_code in teams.items() if team_name.lower() in team.lower()]
    if matching_teams:
        return matching_teams[0]
    else:
        print "no conversion found"
        return team_name


all_sports = soup.find(class_='freezetable')
table_heads = all_sports.find_all('thead')
table_bodies = all_sports.find_all('tbody')
for i, thead in enumerate(table_heads):
    # Extract the heading text
    headers = [header.text.strip() for header in thead.find_all('th')]
    
    # Find the rows under the corresponding tbody
    try:
        tbody = table_bodies[i]
        rows = tbody.find_all('tr')
    except Exception as e:
        print e
        continue
    
    print" Section ", i + 1 
    print "Headers: ", headers

    sport_id=""

    try:
       info = headers[0].split("-")
       date_ = info[1].strip()
       sport_id = info[0].strip()
       print "sport: ", sport_id
       print "date: " , date_
       date = dt.datetime.strptime(date_ + " 2026","%A,%b %d %Y")
       print date_, " converted: ", date
    except:
        today_date = dt.datetime.now().date()
        print "something went wrong"      
         # Format the date as required by PostgreSQL
        formatted_date = today_date.strftime('%Y-%m-%d')
        date = formatted_date
        #date = "now()"
    
    # Loop through rows and extract cell data
    for row in rows:
        cells = [cell.text.strip() for cell in row.find_all('td')]
        #print "Row: ", cells

#query = "INSERT into sports.data as rd (date, rot, tickets_dk, tickets_dk_t, tickets_dk_ml, cash_dk, cash_dk_t, cash_dk_ml) VALUES (%s::date, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (date,rot)" \
#       " DO UPDATE SET tickets_dk=%s, tickets_dk_t=%s, tickets_dk_ml=%s, cash_dk=%s, cash_dk_t=%s, cash_dk_ml=%s where rd.date::date=%s::date and rd.rot=%s"
    query = "UPDATE sports.data SET tickets_dk=%s, tickets_dk_t=%s, tickets_dk_ml=%s, cash_dk=%s, cash_dk_t=%s, cash_dk_ml=%s, dk_id=%s where left(sport, 3)=%s and (date::date=%s::date and (away_team=%s or home_team=%s)) returning id"

#for sports in all_sports:
    #sport_id = sports.get('id')
    #print "sport_id", sport_id
    if sport_id not in ["dk-cbbbystate","dk-ufc"]:
        for games in tbody.find_all('tr'):
            data = games.find_all('td')
            if len(data) > 0:
                x = 0
                print "length of data:", len(data)
                try:
                    #x = data[0]['data-sort']
                    links = data[0].find_all('a',href=True)
                    url = links[0]['href']
                    gameid = parse_dkid(url)
                    print "gameid: ", gameid, "found url", url, 
                    filename2 = "selenium/dk-" + gameid + ".html.gz"

                    
                except Exception as e:
                    print(e)
                    continue


                try:
                    y = int(x)
                except:
                    print "cant find rot, using gameid"
                    try: 
                        x = int(re.sub(r'^[a-zA-Z]*', '', gameid))
                    except:
                        print "cant find gameid"

                teams = "yada yada yada yada"
                try:
                    teams = data[0].text.encode("ascii", "ignore")
                    tms = teams.split()
                    nonsense = []
                    # for team in tms:
                    #     print team
                        # try: 
                        #     print team.text.split()[0]
                        #     tms.append(team.text.split()[0])
                        # except:
                        #     print team.text
                        #     nonsense.append(team.text)


                    if sport_id in ["MLB"]:
                        print "converting MLB method"
                        away_team = translate_team_name_to_code(tms[1])
                        home_team = translate_team_name_to_code(tms[3])
                    elif sport_id in ["NHL"]: 
                        tms_ = tms[0].split()
                        tms_2 = tms[1].split()
                        away_team = tms_[0]
                        home_team = tms_2[0]
                    else:                       
                        # Within each cell, the team names are in 'a' tags with this specific class.
                        team_links = data[0].find_all('a', class_='txt-color-vsinred')
                        
                        if len(team_links) >= 2:
                            # The first team is the visitor, the second is the home team.
                            
                            away_team = team_links[0].text.strip()
                            home_team = team_links[1].text.strip()
                            if sport_id in ["NFL", "NBA"]:
                                away_team_ = away_team.split()
                                away_team = away_team_[len(away_team_)-1]
                                home_team_ = home_team.split()
                                home_team = home_team_[len(home_team_)-1]
                            else:
                                away_team = translate_team_name(away_team,TEAM_NAME_MAPPING)
                                home_team = translate_team_name(home_team,TEAM_NAME_MAPPING)
                        else:
                            away_team = tms[1]
                            home_team = tms[3]
                    print "\naway:", away_team, "home: ", home_team
                except Exception as e:
                    print e
                    print "no team name data"
                    away_team = "naaaaa"
                    home_team = "nnnnnaaa"
                

                try:
                    tickets_rl = parse_perc(data[3].text)
                    handle_rl = parse_perc(data[2].text)
                except:
                    print "no 1st column data"
                    tickets_rl = 0
                    handle_rl = 0
                
                try: 
                    tickets_total = parse_perc(data[6].text)
                    handle_total = parse_perc(data[5].text)
                except:
                    print "no 2nd column data"
                    tickets_total = 0
                    handle_total = 0

                try:
                    tickets_ml = parse_perc(data[9].text)
                    handle_ml = parse_perc(data[8].text)
                except:
                    print "no 3rd column data"
                    tickets_ml = 0
                    handle_ml = 0

                print "game:", teams.encode("ascii", "ignore"), "rot: ", x, "tickets: ", tickets_total, " handle: ", handle_total, "date: ", date
                print "tickets ml: ", tickets_ml, " handle ml: ", handle_ml, "tickets rl: ", tickets_rl, " handle rl: ", handle_rl

                cur.execute(query, (tickets_rl, tickets_total, tickets_ml, handle_rl, handle_total, handle_ml, gameid, sport_id, date, away_team, home_team))
                try:
                    if cur.rowcount > 0:
                        row = cur.fetchone()
                        print "DK found id! :", row[0]
                    else:
                        print "trying one other method"
                        cur.execute(query, (tickets_rl, tickets_total, tickets_ml, handle_rl, handle_total, handle_ml, gameid, sport_id, date, tms[0], tms[2]))
                        if cur.rowcount > 0:
                            row = cur.fetchone()
                            print "DK found id! :", row[0]
                except Exception as e:
                    print e

            else:
               print "not a game column"
    else:
        print "skipping this sport"
            
       

