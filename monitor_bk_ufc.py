# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
from subprocess import call
import re
import datetime as dt
import psycopg2
import sys
import os.path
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


#today = sys.argv[1]
today_ = dt.datetime.now()
strdate = today_.strftime("%Y-%m-%d")
# full_time = today_.strftime("%Y-%m-%d %I:%M %p %Z")
# print "full time:", full_time
from subprocess import call

try: 
    online = bool(sys.argv[2] == "online")
except:
    online = False

filename = "selenium/betkarma.ufc.html.gz"

if print_all:
    call(["python", "test_bk_gz_custom.py", filename, "UFC"])
        
if online:
    slack_channel = "betsy-bb"
else:
    slack_channel = "ufc"
    call(["python", "test_bk_gz_custom.py", filename, "UFC"])

with gzip.open(filename) as fp:
    soup = BeautifulSoup(fp, "html.parser")

def within_x_min(datetime_str,x_):
    datetime_ = dt.datetime.strptime(datetime_str, "%Y-%m-%d %I:%M %p %Z")
    return abs(dt.datetime.now() - datetime_) < dt.timedelta(minutes=x_) and datetime_ > dt.datetime.now()

    
def parse_perc(text):
    match = re.match('^(\d+)%',text)
    try:
        d = int(match.group(1))
    except:
        d = -1
    return d


all_sports = soup.find_all(class_='oddsTrend-table')

total_msg = ""
total_msg_30 = ""
text_msg = ""
sum_msg = ""



#print query

# sql_file = open("select_above_threshold_ml.sql")
# sql_as_string = sql_file.read()

# sql_file2 = open("select_knn_thresh_ml_flip_list.sql")
# sql_as_string2 = sql_file2.read()

query = "UPDATE sports.data SET cash_bk=%s, cash_bk_t=%s, tickets_bk=%s, tickets_bk_t=%s" \
        " WHERE date::date=%s and (away_team like %s or home_team like %s) and sport=%s " \
        " RETURNING cash_dk, cash_dk_t, tickets_dk, tickets_dk_t, dk_id, id"

for sports in all_sports:
    #sport = sports.find(class_='pggc-games-bar-subtitle').contents[0].replace(u"…","").replace("MAJ", "MLB: MAJ").replace('COLLEGE BASKETBALL', 'CBB').replace('COLLEGE FOOTBALL', 'CFB')
    sport = "UFC"
    print "doing ", sport, " ", strdate
    msg = ""
    all_games = sports.find_all('tr')
    for game in all_games:
        gamets = game.find_all('span',class_='date-text')
        if len(gamets) > 0:
            #print gamets[0].text
            gamets = gamets[0].text
        else:
            gamets = 0 
        data = game.find_all('td')
        if len(data) > 0:
            teams=[]
            gm = data[0].find('div').find('div').find_all('div')
            teams.append(gm[1].text)
            teams.append(gm[3].text)
            try:
                tickets_rl = parse_perc(data[4].text)
                handle_rl = parse_perc(data[5].text)
                spread_rl = data[2].find_all('div')
                gap_bk = tickets_rl - handle_rl
            except:
                print "no spread column data"
                tickets_rl = 0
                handle_rl = 0
                spread_rl = 0
                gap_bk = 0

            try: 
                tickets_total = parse_perc(data[10].text)
                handle_total = parse_perc(data[11].text)
                spread_total = data[8].find_all('div')
                gap_bk_t = handle_total - tickets_total

            except:
                print "no total column data"
                tickets_total = 0
                handle_total = 0
                gap_bk_t = 0
                spread_total = "na"


            w_five=False
            w_15=False
            w_20=False
            w_30=False
            w_25=False
            #gametime=""
            
            print "game time:", gamets
            gametime = gamets
            gamets = strdate + " " + gamets
            if within_x_min(gamets,15):
                w_15=True
            if within_x_min(gamets,10):
                w_five=True
            if within_x_min(gamets,20):
                w_20=True
            if within_x_min(gamets,30):
                w_30=True
            if within_x_min(gamets,25):
                w_25=True

            x=0
            # for num in game_info:
            #     x = num.find('p').contents[0].replace(u"…","999")
            p1=-1
            p2=-1
            g1=-1
            g2=-1
            picks = -1
            picks_t = -1
            over_last=0
            cash2 = 0
            cash2_abv = ""
            
            try:
                rot = int(x)
            except:
                print "rotation number invalid"
                
            # cur.execute(query, (x,))
            
            gap_a_text = ""
            gap_a_num = 0
            
            print "road:", teams[0], " home:", teams[1], "tickets o/u: ", tickets_total, " handle o/u: ", handle_total,
            print "tickets spread: ", tickets_rl, " handle spread: ", handle_rl

            #print gamets, x, sport, g1, g2, cover, cover_t, total_tix, cash, open_gs, game_spread, picks
            # print gamets, x
            # query = "UPDATE sports.data as rd SET cash_pg_ml=%s, tickets_pg_ml=%s, raw_tix_sum_ml=%s, wager_sum_ml=%s, open_ml=%s, close_ml=%s, picks_ml=%s, sport=%s, away_team=%s, home_team=%s" \
            # " where rd.rot=%s and rd.date::date=%s::date RETURNING id,big_bet_ml;"
            away_team = teams[0].split()
            home_team = teams[1].split()
            
            a = away_team[0] #re.sub(r'^.{3}', '', away_team)
            b = home_team[0] #re.sub(r'^.{3}', '', home_team)
            try: 
                c = away_team[1]
                d = home_team[1]
            except Exception as e:
                print e
                c = a
                d = b
            print tickets_rl, tickets_total, handle_rl, handle_total, strdate, c, d, spread_rl, spread_total 
            cur.execute(query, (tickets_rl, tickets_total, handle_rl, handle_total, strdate, "%" + c, "%" + d, "dk-ufc"))
            
            row = cur.fetchone()
            try: 
                cash_dk=int(row[0])
                cash_dk_t=int(row[1])
                tickets_dk=int(row[2])
                tickets_dk_t=int(row[3])
                id = row[4]
                dk_id = row[5]
                gap_dk = tickets_dk - cash_dk
                gap_dk_t = cash_dk_t - tickets_dk_t
                print "DK: tickets o/u: ", tickets_dk_t, " handle o/u: ", cash_dk_t,
                print "tickets spread: ", tickets_dk, " handle spread: ", cash_dk,
                print "DK id", dk_id,  " sql_id", id


            except Exception as e:
                print "trying names flipped"
                cur.execute(query, (-tickets_rl, tickets_total, -handle_rl, handle_total, strdate, "%" + d, "%" + c, "dk-ufc"))
                row = cur.fetchone()
                try:
                    cash_dk=50-int(row[0])
                    cash_dk_t=int(row[1])
                    tickets_dk=50-int(row[2])
                    tickets_dk_t=int(row[3])
                    id = row[4]
                    dk_id = row[5]
                    gap_dk = tickets_dk - cash_dk
                    gap_dk_t = cash_dk_t - tickets_dk_t
                    print "DK: tickets o/u: ", tickets_dk_t, " handle o/u: ", cash_dk_t,
                    print "tickets spread: ", tickets_dk, " handle spread: ", cash_dk,
                    print "DK id", dk_id,  " sql_id", id
                except Exception as e2:
                    print e2
                    cash_dk=0
                    cash_dk_t=0
                    tickets_dk=0
                    tickets_dk_t=0


            gap_dk = tickets_dk - cash_dk
            gap_dk_t = cash_dk_t - tickets_dk_t
        
            pick_me = False

            if abs(gap_dk)>=20 or abs(gap_bk)>=20:
                pick_me=True
                print teams[0] + " vs " + teams[1] + " spread gaps: " + str(gap_dk) +  " bk: " +  str(gap_bk)

            if abs(gap_dk_t)>=20 or abs(gap_bk_t)>=20:
                pick_me=True
                print teams[0] + " vs " + teams[1] + " total gaps: " + str(gap_dk_t) +  " bk: " +  str(gap_bk_t)
 
            if pick_me and (print_all or w_30):
                gap_text = "" 
                instructions = ""
                n = 0
                if abs(gap_dk+gap_bk)>=50:
                    if (gap_dk) < 0:
                        take_team = teams[0]
                        vs_team = teams[1] 
                    else:
                        take_team = teams[1]
                        vs_team = teams[0]
                        n = 1

                    try:
                        spread_rl = spread_rl[n].text
                        if float(spread_rl) > 0:
                            spread_rl = "+" + str(spread_rl)
                    except:
                        spread_rl = "na"

                    instructions = gametime + " Take " + take_team + " against " + vs_team 

                    if abs(gap_dk)>=20:
                        gap_text = " spread: " + spread_rl + " *" + str(gap_dk) + "% gap_dk*, "
                    else:
                        gap_text = " spread: " + spread_rl + " " + str(gap_dk) + "% gap_dk, "

                    gap_text = gap_text + "*" + str(gap_bk) + "% gap_bk*, " 

                    msg = msg + instructions + " " + gap_text + "\n"


                if abs(gap_dk_t + gap_bk_t)>= 50:
                    instructions = ""
                    try:
                        spread_total = spread_total[0].text
                    except:
                        spread_total = "na"
                    if (gap_dk_t) < 0:
                        instructions = gametime + " Take UNDER " + spread_total + " " + teams[0] + " against " + teams[1]
                    else: 
                        instructions = gametime + " Take OVER "  + spread_total + " " + teams[0] + " against " + teams[1]
                    
                    gap_text = " *" + str(gap_dk_t) + "% gap_dk*, " 
                    gap_text = gap_text + "*" + str(gap_bk_t) + "% gap_bk* " 

                    msg = msg + instructions + gap_text + "\n"

if (msg != ""):
    print "sending alert: "
    if print_all:
        print msg
    call(["python3", "post_discord.py", ":moneybag: " + msg, slack_channel])

