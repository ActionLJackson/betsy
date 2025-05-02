# -*- coding: utf-8 -*-
#from asyncio.unix_events import _UnixSelectorEventLoop
from bs4 import BeautifulSoup
import re
import datetime as dt
import psycopg2
import sys
import os
import gzip

from symbol import except_clause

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
    call(["python", "test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?bookid=dk&view=cbase", filename])

with gzip.open(filename) as fp:
        soup = BeautifulSoup(fp, "html.parser")

sql_file = open("select_knn.sql")
sql_as_string = sql_file.read()

sql_file2 = open("select_knn_list.sql")
sql_as_string2 = sql_file2.read()
        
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

msg = ""

all_sports = soup.find_all(class_='freezetable')

query = "INSERT into sports.data as rd (date, rot, away_team, home_team, sport, tickets_dk, tickets_dk_t, tickets_dk_ml, cash_dk, cash_dk_t, cash_dk_ml, dk_id) VALUES (%s::date, %s, %s, %s,  %s,  %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (date,rot)" \
      " DO UPDATE SET away_team=%s, home_team=%s, sport=%s, tickets_dk=%s, tickets_dk_t=%s, tickets_dk_ml=%s, cash_dk=%s, cash_dk_t=%s, cash_dk_ml=%s where rd.dk_id=%s" \
#query = "UPDATE sports.data SET tickets_dk=%s, tickets_dk_t=%s, tickets_dk_ml=%s, cash_dk=%s, cash_dk_t=%s, cash_dk_ml=%s, dk_id=%s where date::date=%s::date and rot=%s"
x = 0
for sport in all_sports:
    #sport_id = sport.get('id')
    #print "sport_id", sport_id
    sport_id = "dk-cbase"
    if sport_id in ["dk-wc","dk-ufc","dk-ten","dk-cbase"]:
        msg = ""
        for games in sport.find_all('tr'):
            data = games.find_all('td')
            if len(data) > 0:
                #x = x + 2
                try:
                    #x = data[0]['data-sort']
                    links = data[0].find_all('a',href=True)
                    url = links[0]['href']
                    print url
                    gameid = parse_dkid(url)
                    #x = int(re.sub(r'^[a-zA-Z0-9]*', '', gameid))
                    print "gameid: ", gameid, "found url", url, 
                    # filename2 = "selenium/dk-" + gameid + ".html.gz"
                    # #url = "https://stats.vsinstats.com/pageviewer/" + url
                    # if not os.path.isfile(filename2) or print_all:
                    #     print "downloading..",
                    #     call(["python", "test_dk_gz.py", url, filename2])
                    
                    # with gzip.open(filename2) as fp2:
                    #     soup = BeautifulSoup(fp2, "html.parser")
                    # data_table = soup.find(id='dksplits')
                    # g = data_table.find_all('tr')
                    # d = g[1].find('td')
                    # x = d['data-sort']
                    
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
                    # spread_rl_ = re.split(r"[+-]", data[1].text)
                    # print spread_rl_, " ", data[1].txt
                    # spread_rl = spread_rl_[0] 
                    spread_rl = data[1].text

                except:
                    print "no spread column data"
                    spread_rl = "na"

                try:
                    spread_total_ = data[4].text.split()
                    spread_total = spread_total_[0]

                except:
                    print "no total column data"
                    spread_total = "na"

                try:
                    spread_ml_ = data[7].text.split()
                    spread_ml = spread_ml_[0]


                except:
                    print "no ml column data"
                    spread_ml = "na"

                try:
                    tickets_rl = parse_perc(data[3].text)
                    handle_rl = parse_perc(data[2].text)
                    dk_gap = tickets_rl - handle_rl

                except:
                    print "no 1st column data"
                    tickets_rl = 0
                    handle_rl = 0
                    dk_gap = 0

                try: 
                    tickets_total = parse_perc(data[6].text)
                    handle_total = parse_perc(data[5].text)
                    dk_gap_t = handle_total - tickets_total

                except:
                    print "no 2nd column data"
                    tickets_total = 0
                    handle_total = 0
                    dk_gap_t = 0

                try:
                    tickets_ml = parse_perc(data[9].text)
                    handle_ml = parse_perc(data[8].text)
                    dk_gap_ml = tickets_ml - handle_ml

                except:
                    print "no 3rd column data"
                    tickets_ml = 0
                    handle_ml = 0
                    dk_gap_ml = 0

                teams_ = data[0].text.split()
                teams = []
                if ('dk-ufc' in sport_id):
                    print teams_
                    slack_channel = "ufc"
                    try:
                        teams.append(teams_[0] + " " + teams_[1])
                        teams.append(teams_[2] + " " + teams_[3])
                        spread_ml = spread_rl
                        spread_rl = "na"
                        dk_gap_ml = dk_gap
                        dk_gap = 0
                    except Exception as e: 
                        print e
                        teams = teams_
                if ('dk-wc' in sport_id):
                    slack_channel = "world-cup"
                    teams = teams_
                if ('dk-ten' in sport_id):
                    slack_channel = "tennis"
                    teams = teams_
                if ('dk-cbase' in sport_id):
                    slack_channel = "cbase"
                    teams = teams_
                

                print "road team:", teams[0], "home team:", teams[1], "rot: ", x, "tickets total: ", tickets_total, " handle total: ", handle_total,
                print  "tickets spread: ", tickets_rl, " handle: ", handle_rl,
                print "tickets ml: ", tickets_ml, " handle ml: ", handle_ml, "spread rl: ", spread_rl, " spread total:", spread_total, " spread ml:", spread_ml
                print "game id: ", gameid

                cur.execute(query, (date, 30, teams[0], teams[1], str(sport_id), tickets_rl, tickets_total, tickets_ml, handle_rl, handle_total, handle_ml, gameid,
                    teams[0], teams[1], str(sport_id), tickets_rl, tickets_total, tickets_ml, handle_rl, handle_total, handle_ml, gameid))
                
                try:
                    game_date = date.strftime("%Y-%m-%d")
                except Exception as e: 
                    print e
                    print "setting date to today"
                    game_date = strdate

                pick_me = False
                if game_date == strdate:
                    print "date is today! "
                    pick_me = True
                

                if ('dk-ten' in sport_id) and pick_me:
                    if abs(dk_gap)>=20 or abs(dk_gap_ml)>=20:
                        if (dk_gap) < 0:
                            take_team = teams[0]
                            vs_team = teams[1]
                            # try: 
                            #     spread_ml = -int(spread_ml)
                            # except:
                            #     spread_ml = spread_ml
                            # try:
                            #     spread_rl = -float(spread_rl)
                            # except:
                            #     spread_rl = spread_rl

                        else:
                            take_team = teams[1]
                            vs_team = teams[0]

                        instructions =  "Take " + take_team + " against " + vs_team 

                        gap_text = ""

                        if ('dk-ten' in sport_id):
                            if abs(dk_gap)>=20:
                                gap_text = " spread: " + str(spread_rl) + " *" + str(dk_gap) + "% dk_gap*, "
                            else:
                                gap_text = " spread: " + str(spread_rl) + str(dk_gap) + "% dk_gap, "

                        if abs(dk_gap_ml)>=20:
                            gap_text = gap_text + " moneyline: " + str(spread_ml) + " *" + str(dk_gap_ml) + "% dk_gap_ml*, "
                        else:
                            gap_text = gap_text + " moneyline: " + str(spread_ml) + " " + str(dk_gap_ml) + "% dk_gap_ml, "

                        msg = msg + instructions + " " + gap_text + "\n"


                    if abs(dk_gap_t)>=20:
                        if (dk_gap_t) < 0:
                            instructions = "Take UNDER " + spread_total + " " + teams[0] + " against " + teams[1]
                        else:
                            instructions = "Take OVER "  + spread_total + " " + teams[0] + " against " + teams[1]
                        
                        gap_text = "*" + str(dk_gap_t) + "% dk_gap*, "
                        msg = msg + instructions + " " + gap_text + "\n"


            else:
                try:
                    data = games.find_all('th').find_all('span')
                    date_ = data[0].text.encode("ascii", "ignore")   
                    date = dt.datetime.strptime(date_ + " 2025","%A,%b %d %Y")
                    print date_, " converted: ", date
                except:
                    date = strdate

        if (msg != ""):
            print "sending alert: "
            if print_all:
                print msg
            call(["python", "slack.py", ":moneybag: " + msg, slack_channel])
