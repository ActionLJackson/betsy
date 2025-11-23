# -*- coding: utf-8 -*-
#from asyncio.unix_events import _UnixSelectorEventLoop
from bs4 import BeautifulSoup
import re
import datetime as dt
import psycopg2
import sys
import os
import gzip



# ALTER TABLE sports.data
# ADD COLUMN tickets_circa NUMERIC,
# ADD COLUMN tickets_circa_t NUMERIC, 
# ADD COLUMN tickets_circa_ml NUMERIC,
# ADD COLUMN cash_circa NUMERIC,
# ADD COLUMN cash_circa_t NUMERIC,
# ADD COLUMN cash_circa_ml NUMERIC;

try:
   conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
except Exception as e:
    print("I am unable to connect to the database: ", e)
    exit(1)
conn.autocommit = True
cur = conn.cursor()
try:
    print_all = bool(sys.argv[1] == "print")
except Exception as e:
    print_all = False

from subprocess import call

today_ = dt.datetime.now()
strdate = today_.strftime("%Y-%m-%d")
date = strdate
filename = "selenium/dk-" + strdate + ".circa.cfb.html.gz"
if print_all:
    call(["python", "test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?bookid=circa&view=cfb", filename])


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

def parse_dkid_sport(text):
    match = re.match('\d+([A-Z]{3})\d+', text)
    try:
        d = match.group(1)
    except:
        d = "n/a" 
    return d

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
        print("no conversion found")
        return team_name

all_sports = soup.find_all(class_='freezetable')

#query = "INSERT into sports.data as rd (date, rot, tickets_dk, tickets_dk_t, tickets_dk_ml, cash_dk, cash_dk_t, cash_dk_ml) VALUES (%s::date, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (date,rot)" \
#       " DO UPDATE SET tickets_dk=%s, tickets_dk_t=%s, tickets_dk_ml=%s, cash_dk=%s, cash_dk_t=%s, cash_dk_ml=%s where rd.date::date=%s::date and rd.rot=%s"
query = "UPDATE sports.data SET tickets_circa=%s, tickets_circa_t=%s, tickets_circa_ml=%s, cash_circa=%s, cash_circa_t=%s, cash_circa_ml=%s, dk_id=%s where left(sport,3) = %s and (date::date=%s::date and (away_team=%s or home_team=%s)) returning id"

for sports in all_sports:
    sport_id = "MLB" #sports.get('id')
    print("sport_id", sport_id)
    if sport_id not in ["dk-cbbbystate","dk-ufc"]:
        for games in sports.find_all('tr'):
            data = games.find_all('td')
            if len(data) > 0:
                x = 0
                try:
                    #x = data[0]['data-sort']
                    links = data[0].find_all('a',href=True)
                    url = links[0]['href']
                    url = "https://data.vsin.com" + url
                    gameid = parse_dkid(url)
                    sport_id = parse_dkid_sport(gameid)
                    print("gameid: ", gameid, "found url", url)
                    filename2 = "selenium/dk-" + gameid + ".html.gz"
                    #url = "https://stats.vsinstats.com/pageviewer/" + url
                    # if not os.path.isfile(filename2) or print_all:
                    #     print "downloading..",
                    #     call(["python", "test_dk_gz.py", url, filename2])
                    
                    # with gzip.open(filename2) as fp2:
                    #     soup = BeautifulSoup(fp2, "html.parser")
                    # data_table = soup.find(id='summarytable')
                    # g = data_table.find_all('tr')
                    # d = g[1].find_all('td')
                    # x = d[1]['data-sort']
                    
                except Exception as e:
                    print(e)
                    continue
                # for i in data:
                #     #print i.text,
                #     match = re.match('^(\d+)%',i.text)
                #     try:
                #         d = match.group(1)
                #     except:
                #         d = -1
                #     print d,

                try:
                    y = int(x)
                except:
                    print("cant find rot, using gameid")
                    try: 
                        x = int(re.sub(r'^[a-zA-Z]*', '', gameid))
                    except:
                          print("cant find gameid")

                try:
                    teams = data[0].text.encode("ascii", "ignore")
                    tms = teams.split()
                    len_tms = len(tms)
                    nonsense = []
                    away_team = "n/a"
                    
                    print("length: ", len_tms)
                    print("teams: ", teams)
                    
                    away_team = translate_team_name_to_code(tms[1])
                    home_team = translate_team_name_to_code(tms[3])
                    # for team in tms:
                    #     print team
                    #     # try: 
                    #     #     print team.text.split()[0]
                    #     #     tms.append(team.text.split()[0])
                    #     # except:
                    #     #     print team.text
                    #     #     nonsense.append(team.text)
                    # if len_tms == 4:
                    #     away_team = tms[0] + " " + tms[1]
                    #     home_team = tms[2] + " " + tms[3]
                    # elif len_tms == 5:
                    #     away_team = tms[0] + " " + tms[1]
                    #     home_team = tms[3] + " " + tms[4]
                    # elif len_tms == 6:
                    #     away_team = tms[0] + " " + tms[1] + " " + tms[2]
                    #     home_team = tms[3] + " " + tms[4] + " " + tms[5]                
                    print("\naway:", away_team, "home: ", home_team)
                except Exception as e:
                    print(e)
                    print("no team name data")
                    away_team = "naaaaa"
                    home_team = "nnnnnaaa"
                

                try:
                    tickets_rl = parse_perc(data[3].text)
                    handle_rl = parse_perc(data[2].text)
                except:
                    print("no 1st column data")
                    tickets_rl = 0
                    handle_rl = 0
                
                try: 
                    tickets_total = parse_perc(data[6].text)
                    handle_total = parse_perc(data[5].text)
                except:
                    print("no 2nd column data")
                    tickets_total = 0
                    handle_total = 0

                try:
                    tickets_ml = parse_perc(data[9].text)
                    handle_ml = parse_perc(data[8].text)
                except:
                    print("no 3rd column data")
                    tickets_ml = 0
                    handle_ml = 0

                print("game:", teams.encode("ascii", "ignore"), "rot: ", x, "tickets: ", tickets_total, " handle: ", handle_total, "date: ", date)
                print("tickets ml: ", tickets_ml, " handle ml: ", handle_ml, "tickets rl: ", tickets_rl, " handle rl: ", handle_rl)

                cur.execute(query, (tickets_rl, tickets_total, tickets_ml, handle_rl, handle_total, handle_ml, gameid, "CFB", date, away_team, home_team))
                try:
                    if cur.rowcount > 0:
                        row = cur.fetchone()
                        print("CIRCA found id! :", row[0])
                    else:
                        print("butwhy1")
                except Exception as e:
                    print("but why???")
                    print(e)
            else:
                try:
                    data = games.find_all('th')
                    date_ = data[0].text.encode("ascii", "ignore")   
                    date = dt.datetime.strptime(date_ + " 2024", "%A, %B %d %Y")
                    print(date_, " converted: ", date)
                except:
                    date = "now()"
    else:
        print("skipping this sport")
            
       

