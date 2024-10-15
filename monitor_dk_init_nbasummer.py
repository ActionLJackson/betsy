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
filename = "selenium/dk-" + strdate + ".nbasummer.html.gz"
if print_all:
    call(["python", "test_dk_gz_cookie.py", "https://data.vsin.com/draftkings/betting-splits/?view=snba", filename])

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
    match = re.match('.+gameid=(.+)',text)
    try:
        d = match.group(1)
    except:
        d = "n/a"
    return d

msg = ""

all_sports = soup.find_all(class_='freezetable')

query = "UPDATE sports.data SET tickets_dk=%s, tickets_dk_t=%s, tickets_dk_ml=%s, cash_dk=%s, cash_dk_t=%s, cash_dk_ml=%s, dk_id=%s where left(sport, 3)=%s and (date::date=%s::date and (position(away_team in %s)>0 or position(home_team in %s)>0)) or dk_id=%s returning id"

x = 0
for sport in all_sports:
    #sport_id = sport.get('id')
    #print "sport_id", sport_id
    sport_id = "dk-nba"
    if sport_id in ["dk-wc","dk-ufc","dk-nba"]:
        msg = ""
        for games in sport.find_all('tr'):
            data = games.find_all('td')
            if len(data) > 0:
                #x = x + 2
                try:
                    #x = data[0]['data-sort']
                    links = data[0].find_all('a',href=True)
                    url = links[0]['href']
                    url = "https://stats.vsinstats.com/pageviewer/" + url
                    gameid = parse_dkid(url)
                    x = int(re.sub(r'^[a-zA-Z]*', '', gameid))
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

                teams = data[0].text.split()
                print "num teams: ", len(teams)

                print "game:", teams[1].encode("ascii", "ignore"), teams[3].encode("ascii", "ignore"),  "rot: ", x, "tickets: ", tickets_total, " handle: ", handle_total,
                print "tickets ml: ", tickets_ml, " handle ml: ", handle_ml

                cur.execute(query, (tickets_rl, tickets_total, tickets_ml, handle_rl, handle_total, handle_ml, gameid, "NBA", date, teams[1], teams[3], gameid))
                row = cur.fetchone()
                try:
                    id = row[0]
                    print "id match: ", id
                except Exception as e:
                    print e
                
            else:
                try:
                    data = games.find_all('th').find_all('span')
                    date_ = data[0].text.encode("ascii", "ignore")   
                    date = dt.datetime.strptime(date_ + " 2024", "%A, %B %d %Y")
                    print date_, " converted: ", date
                except:
                    date = strdate

