#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
import re
import datetime as dt
import psycopg2
import sys


def to_int(val, default=0):
    if val is None:
        return default
    try:
        return int(val)
    except:
        return default


def to_float(val, default=0.0):
    if val is None:
        return default
    try:
        return float(val)
    except:
        return default


try:
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
except Exception as e:
   print(("I am unable to connect to the database: " , e))
   exit(1)
conn.autocommit = True
cur = conn.cursor()

cli_args = sys.argv[1:]
print_all = "print" in cli_args
use_slack_alert = "--alert" in cli_args

from subprocess import call


def post_slack(message, channel):
    args = [sys.executable, "./post_slack.py", message, channel]
    if use_slack_alert:
        args.append("--alert")
    call(args)


#f = open("pregame_totals.html", "w")
if print_all: 
    slack_channel = "betsy-bb"
    call([sys.executable, "./test5.py", "https://pregame.com/game-center/?t=2&a=2", "selenium/pregame_totals.html"])
else:
    slack_channel = "alerts"
#f.close()

with open("selenium/pregame_totals.html") as fp:
        soup = BeautifulSoup(fp, "html.parser")

sql_file = open("select_knn_total.sql")
sql_as_string = sql_file.read()

sql_file2 = open("select_knn_total_list.sql")
sql_as_string2 = sql_file2.read()

def within_x_min(datetime_str,x_):
    datetime_ = dt.datetime.strptime(datetime_str, "%m/%d/%y %I:%M %p")
    return abs(dt.datetime.now() - datetime_) < dt.timedelta(minutes=x_) and datetime_ > dt.datetime.now()

all_sports = soup.find_all(class_='pggc-games-box')

total_msg = ""
total_msg_30 = ""
text_msg = ""
sum_msg = ""
sum_pmsg = ""
'''
query = "INSERT into nba.rawdata as rd (date, rot, sport, cash, tickets, cover, cash_t, tickets_t, cover_t, total, total_cash, open, close, open_t, close_t, picks, picks_t)" \
" VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (date,rot)" \
" DO UPDATE SET cash=%s, tickets=%s, cover=%s, cash_t=%s, tickets_t=%s, cover_t=%s, total=%s, total_cash=%s, open=%s, close=%s, open_t=%s, close_t=%s, picks=%s, picks_t=%s, sport=%s" \
" where rd.rot=%s and rd.date=%s"
'''
#print query

query = "SELECT gap_a FROM temp.rd where rot=%s and type=2"


for sports in all_sports:
    sport = sports.find(class_='pggc-games-bar-subtitle').contents[0].replace("MAJ", "MLB: MAJ").replace('COLLEGE BASKETBALL', 'CBB').replace('COLLEGE FOOTBALL', 'CFB')
    print(("doing ", sport))
    all_tables = sports.find_all(class_='pggc-game')
    for table in all_tables:
        cash_percent = table.find_all(class_='pggc-col--cash')
        ticket_percent = table.find_all(class_='pggc-col--ticket')
        picks_percent = table.find_all(class_='pggc-col--pick')
        game_info = table.find_all(class_='pggc-col--game-number')
        team_names = table.find_all(class_='pggc-col--team')
        game_date = table.find(class_='pggc-col-data--date')
        game_time = table.find(class_='pggc-col-data--time')
        scores = table.find_all(class_='pggc-data--game-score')
        open_odds =  table.find_all(class_='pggc-col--open')
        odds = table.find_all(class_='pggc-col--current')
        total_cash = table.find(class_='pggc-col--cash-action')
        total_tickets = table.find(class_='pggc-col--ticket-action')


        try:
            print((table['data-eventid']))
            pg_game_id = int(table['data-eventid'])
        except:
            print("no event id found")
            pg_game_id = 0

        cash_t = 0
        tickets_t = 0
        picks_t = 0
        pg_gap = 0
        open_t = 0.0
        close_t = 0.0
        cover_t = 0.0
        game_id = 0
        tickets_dk_t = 0
        cash_dk_t = 0
        dk_gap_t = 0
        tickets_circa_t = 0
        cash_circa_t = 0
        circa_gap_t = 0
        total_wagered = 0
        raw_tix_sum = 0
        avg_bet = 0
        ratio_text = ""
        total_tix = 0
        try:
            t= total_tickets.find('a')
            total_tix = t.contents[0]
        except Exception as e:
            print((" total tix not found ", e))
        
        cash = 0
        c = total_cash.find('a')
        cash_abv = ""
        if c:
            try:
                match = re.match(r'(\d*[.]?\d*)([KM]?)',c.contents[0].replace("$", ""))
                if match:
                    multiplier = 1
                    cash_abv = match.group(1) + match.group(2)
                    if match.group(2) == "K":
                        multiplier = 1000
                    elif match.group(2) == "M":
                        multiplier = 1000000
                    cash = float(match.group(1)) * multiplier
                else:
                    print("bad regex")
            except:
                print("no cash found")


        print(("cash", cash))
        modifier =0
        open_spreads_array = []
        for data in open_odds:
            o = data.find_all('a', class_='pggc-col-data')
            for o_ in o:
                try:
                    #print o_.contents[0]
                    match = re.match(r'(\d*[.]?\d*)([\+-]?.*)',o_.contents[0].replace("½",".5").replace("o","").replace("u",""))
                    if match:
                        if match.group(1):
                            if match.group(2):
                                if match.group(2) == "+ev":
                                    modifier = -0.1 
                                else:
                                    modifier = -(float(match.group(2).replace('1','',1)) / 100)
                            try: 
                                open_spreads_array.append(float(match.group(1)) + modifier)
                            except:
                                print("cant find a spread")
                                open_spreads_array.append(0)
                        else: 
                            open_spreads_array.append(0)
                    else:
                        print("bad regex for open spreads")
                except:
                    print("no odds found")
                    open_spreads_array = [0,0]
                
                    
        modifier=0
        spreads_array = []
        for data in odds:
            o = data.find_all('a', class_='pggc-col-data')
            for o_ in o:
                try:
                    match = re.match(r'(\d*[.]?\d*)([\+-]?.*)',o_.contents[0].replace("½",".5").replace("o","").replace("u",""))
                    if match:
                        if match.group(1):
                            if match.group(2):
                                if match.group(2) == "+ev":
                                    modifier = -0.1 
                                else:
                                    modifier = -(float(match.group(2).replace('1', '',1)) / 100)
                            
                            try: 
                                spreads_array.append(float(match.group(1)) + modifier)
                            except:
                                    print("cant find a spread")
                                    spreads_array.append(0)
                        else:  
                            spreads_array.append(0)
                    else:
                        print("bad regex")
                except Exception as e:
                    print(("no odds found exception: ", e))
                    #print "no odds found"
                    spreads_array = [0,0]

        game_spread = spreads_array[1]
        total_spread = spreads_array[0]
        open_gs =  open_spreads_array[1]
        total_open = open_spreads_array[0]
        if total_spread < 0:
            open_gs = -open_spreads_array[0]
            total_open = open_spreads_array[1]
            game_spread = -total_spread
            total_spread = spreads_array[1]
        if abs(game_spread)>100:
            if game_spread < 0:
                new = abs(100 / game_spread)
            else:
                new = game_spread / 100
        print(("open game spread", open_gs, " game close spread ",game_spread))
        print(("total open spread", total_open, " total close spread ", total_spread))



        cover = 0
        cover_t = 0
        scores_array = []
        try:
            for score in scores:
                scores_array.append(int(score.contents[0]))
            if scores:
                cover = scores_array[1] - scores_array[0] + game_spread
                cover_t = scores_array[1] + scores_array[0] - total_spread
        except Exception as e:
            print("scores not found")
            scores_array = [0,0]
            cover = 0
            cover_t = 0
        
        print(("team a covered team b by ", cover))
        print(("team a/b coeverd total by ", cover_t))
        w_five=False
        w_15=False
        w_20=False
        w_30=False
        w_25=False
        gametime=""
        # if game_date:
        #     print game_date.contents[0]
        # else:
        #     game_date = str(dt.datetime.now())

        # if game_time:
        #     print game_time.contents[0]
        # else:
        #     game_time = "1:00 PM"

        if game_date and game_time:
            gamets = str(game_date.contents[0]) + " " + str(game_time.contents[0])
            print(gamets)
            gametime = game_time.contents[0]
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
        else:
            gamets=str(dt.datetime.now())

        matchup = ""
        teams = []
        for names in team_names:
            for n in names.find_all('p'):
                try:
                    matchup = " ".join([matchup, re.sub(r'<[^<]+?>', '', str(n.contents[0]))])
                    teams.append(n.contents[0])
                except:
                    print("no matchup info")
        x=0
        for num in game_info:
            x = num.find('p').contents[0].replace("…","999")
        p1=-1
        p2=-1
        g1=-1
        g2=-1
        picks = -1
        picks_t = -1
        over_last=0
        cash2 = 0
        cash2_abv = ""
        for data in cash_percent:
            percent = data.find_all('a', class_='pggc-col-data')

            # if cash>15000 and (w_30 or print_all):
            #     try:
            #         carchive = percent[0]['href']
            #         detail_file = x + "-total-carchive.html"
            #         #if not os.path.isfile(detail_file) or not os.path.isfile(detail_file + "2"):
            #         print "getting url: ", carchive
            #         call(["./get_carchive_total.py", "https://pregame.com" + carchive, detail_file])
            #         call(["./monitor_big_bets_total.py", detail_file, x,gamets])
            #     except:
            #         print "get carchive failed"
 
            for percentage in percent:
                    #print(percentage.prettify())
                    names = percentage.contents[0]
                    #print(names)
                    match= re.match(r'([ou])(\d+)%',names)
                    match_game = re.match(r'^(\d+)%',names)
                    if match:
                        over_last=1
                        p1 = int(match.group(2))
                        if match.group(1)=='u':
                            p1 = 100-p1
                        #if match.group
                        #print "percentage: ", match.group(2)
                    else:
                        match = re.match(r'-',names)
                        over_last=1
                    
                    if match_game:
                        over_last=0
                        g1 = int(match_game.group(1))

                            #print " game percentage", g1
        if over_last==0:
            g1 = 100 - g1
        for data in ticket_percent:
            percent = data.find_all('a', class_='pggc-col-data')
            for percentage in percent:
                    #print(percentage.prettify())
                    names = percentage.contents[0]
                    #print(names)
                    match= re.match(r'([ou])(\d+)%',names)
                    match_game = re.match(r'^(\d+)%',names)
                    if match:
                        over_last=1
                        p2 = int(match.group(2))
                        if match.group(1)=='u':
                            p2 = 100-p2
                        #if match.group
                        #print "percentage: ", match.group(2)
                    else:
                        match = re.match(r'-',names)
                        over_last=1
                    
                    if match_game:
                        over_last=0
                        g2 = int(match_game.group(1))
                        #print " game percentage", g2
        if over_last==0:
            g2 = 100 - g2

        for data in picks_percent:
            percent = data.find_all('a', class_='pggc-col-data')
            for percentage in percent:
                    #print(percentage.prettify())
                    names = percentage.contents[0]
                    #print(names)
                    match= re.match(r'([ou])(\d+)%',names)
                    match_game = re.match(r'^(\d+)%',names)
                    if match:
                        over_last=1
                        picks_t = int(match.group(2))
                        if match.group(1)=='u':
                            picks_t = 100-picks_t
                        #if match.group
                        #print "percentage: ", match.group(2)
                    if match_game:
                        over_last=0
                        picks = int(match_game.group(1))
                        #print " game percentage", g2
        
        if over_last==0:
            picks = 100 - picks

        #print((g1, g2, g1-g2, (50-g1)*(50-g2), ((g2-g1)*(open_gs-game_spread))))
        #print matchup, sport, x, g1, g2, cover, p1, p2, cover_t, total_tix,  picks, picks_t

<<<<<<< Updated upstream
        set_clauses = ["open_t=%s", "close_t=%s", "cover_t=%s"]
        params = [total_open, total_spread, cover_t]
        if p1 >= 0:
            set_clauses.append("cash_t=%s")
            params.append(p1)
        if p2 >= 0:
            set_clauses.append("tickets_t=%s")
            params.append(p2)
        if picks_t >= 0:
            set_clauses.append("picks_t=%s")
            params.append(picks_t)
        if cash > 0:
            set_clauses.append("ou_cash=%s")
            params.append(cash)
        
        params.append(pg_game_id)
        
        query = f"UPDATE sports.data as sd SET {', '.join(set_clauses)} " \
            " WHERE sd.pg_game_id=%s RETURNING cash_t, tickets_t, picks_t, ou_cash, open_t, close_t, cover_t, id, tickets_dk_t, cash_dk_t, tickets_circa_t, cash_circa_t, ou_cash, raw_tix_sum_t;"
        row = None
=======
        query = "SELECT cash_t, tickets_t, picks_t, ou_cash, open_t, close_t, cover_t, id, " \
            "tickets_dk_t, cash_dk_t, tickets_circa_t, cash_circa_t, wager_sum, raw_tix_sum " \
            "FROM sports.data WHERE date::date=now()::date - INTERVAL '1' DAY and tickets_t is not null and tickets_dk_t is not null and tickets_circa_t is not null"
        #cur.execute(query, (g1, g2, cover, p1, p2, cover_t, total_tix, cash, ou_cash, open_gs, game_spread, total_open, total_spread, picks, picks_t, str(sport), int(x), gamets))
        row = ["0"]
>>>>>>> Stashed changes
        if gamets != "":
            try:
                cur.execute(query, params)
                row = cur.fetchone()
            except Exception as e:
                print("Failed to execute query:", e)
        if row is not None:
            try:
                cash_t = to_int(row[0])
                tickets_t = to_int(row[1])
                picks_t = to_int(row[2])
                pg_gap = tickets_t - cash_t
<<<<<<< Updated upstream
                open_t = to_float(row[4])
                close_t = to_float(row[5])
                cover_t = to_float(row[6])
                game_id = to_int(row[7])
                tickets_dk_t = to_int(row[8])
                cash_dk_t = to_int(row[9])
                dk_gap_t = tickets_dk_t - cash_dk_t
                tickets_circa_t = to_int(row[10])
                cash_circa_t = to_int(row[11])
                circa_gap_t = tickets_circa_t - cash_circa_t
                total_wagered = to_int(row[12])
                raw_tix_sum = to_int(row[13])
=======
                open_t = float(row[4])
                close_t = float(row[5])
                cover_t = float(row[6])
                game_id = int(row[7])
                tickets_dk = int(row[8])
                cash_dk = int(row[9])
                dk_gap = tickets_dk - cash_dk
                tickets_circa = int(row[10])
                cash_circa = int(row[11])
                circa_gap = tickets_circa - cash_circa
                total_wagered = int(row[12])
                raw_tix_sum = int(row[13])
>>>>>>> Stashed changes
                avg_bet = total_wagered / raw_tix_sum if raw_tix_sum > 0 else 0
                ratio_text = ""
                p_score=0
                cover_margin=0
                rank=0
            except Exception as e:
                print("Failed to unpack total row details:", e)
                p_score=-1
                cover_margin=0
                ratio_text = ""
                rank=0
        else:
            p_score=-1
            cover_margin=0
            rank=0
            ratio_text = ""

        pmsg = ""
        gap_a_text = ""
        # cur.execute(query, (x,))
        # gap_a = cur.fetchone()
        # gap_t = 0
        # if cur.rowcount > 0:
        #     gap_t = int(gap_a[0])
        #     gap_a_text = str(gap_a[0]) +  "% gap_a"
        # else:
        #     gap_a_text  = ""

        pick_me = False

<<<<<<< Updated upstream
        if (abs((cash_dk_t-tickets_dk_t) + (cash_t-tickets_t))>=40 and (total_wagered>=30000) and ((cash_dk_t-tickets_dk_t)>=10 or (cash_dk_t-tickets_dk_t)<=-15) and (pg_gap>=10 or pg_gap<=-15)):
            pick_me = True

        if (abs((cash_dk_t-tickets_dk_t) + (cash_t-tickets_t)))>=30 and (total_wagered>=30000) and ((cash_dk_t-tickets_dk_t)>=10) and (pg_gap>=10):
            pick_me = True

        if (abs((cash_dk_t-tickets_dk_t) + (cash_t-tickets_t) + (cash_circa_t-tickets_circa_t)))>=40 and (total_wagered>=30000) and ((cash_dk_t-tickets_dk_t)>=10) and ((cash_circa_t-tickets_circa_t)>=10 or ((cash_circa_t-tickets_circa_t)<=-15) and (pg_gap>=10 or pg_gap<=-15)):
=======
        if (abs((cash_dk-tickets_dk) + (cash - tickets))>=40 and (cash>=30000) and ((cash_dk-tickets_dk)>=10 or (cash_dk-tickets_dk)<=-15) and (pg_gap>=10 or pg_gap<=-15)):
            pick_me = True

        if (abs((cash_dk-tickets_dk) + (cash - tickets)))>=30 and (cash>=30000) and ((cash_dk-tickets_dk)>=10) and (pg_gap>=10):
            pick_me = True

        if (abs((cash_dk-tickets_dk) + (cash - tickets) + (cash_circa-tickets_circa)))>=40 and (cash>=30000) and ((cash_dk-tickets_dk)>=10) and ((cash_circa-tickets_circa)>=10 or (cash_circa-tickets_circa)<=-15) and (pg_gap>=10 or pg_gap<=-15)):
>>>>>>> Stashed changes
            pick_me = True


        if pick_me and (w_30 or print_all):
            if (cash_dk_t-tickets_dk_t) < 0:
                instructions = "Take UNDER " + str(total_spread) 
            else:
                instructions = "Take OVER " + str(total_spread)

            # if (abs(big_bet)>5000):
            #     ratio_text = " max bet: *" + str(big_bet) + "*"
            # else:
            #     ratio_text = " max bet: " + str(big_bet)


            if abs(cash_t)>=100000:
                cash_text = " cash: *" + str(cash_t) + "*"
            else:
                cash_text = " cash: " + str(cash_t) 
           

            if abs(pg_gap)>=20:
<<<<<<< Updated upstream
                gap_text = " pg%: " + str(p2) + " *" + str(pg_gap) + "% gap*, "
=======
                gap_text = " pg%: " + str(p2) + " *" + strpg_gap + "% gap*, "
>>>>>>> Stashed changes
            else:
                gap_text = " pg%: " + str(p2) + " " + str(pg_gap) + "% gap, "

            if abs(cash_dk_t-tickets_dk_t)>=20:
                gap_text = gap_text + " dk%: " + str(tickets_dk_t) + \
                    " *" + str(cash_dk_t-tickets_dk_t) + "% dk_gap*, "
            else:
                gap_text = gap_text + " dk%: " + str(tickets_dk_t) + " " + str(cash_dk_t-tickets_dk_t) + "% dk_gap, "
        
            if abs(cash_circa_t-tickets_circa_t)>=20:
                gap_text = gap_text + " *circa_t%: " + str(tickets_circa_t) + " " + str(cash_circa_t-tickets_circa_t) + "% circa_gap_t*, "
            else:
                gap_text = gap_text + "circa_t%: " + str(tickets_circa_t) + " " + str(cash_circa_t-tickets_circa_t) + "% circa_gap_t, "


            msg = str(gametime) + " " + str(sport)[0:3] + " " + instructions + " " + str(x) + " " + \
                matchup + ratio_text + cash_text + " " + gap_text + \
                "open: " + str(total_open) + " close: " + str(total_spread)  
            
            if w_20 and not w_five:
                total_msg = "\n".join([total_msg, msg])
                sum_pmsg = "\n".join([sum_pmsg, pmsg])
            if w_30 and not w_20:
                total_msg_30 = "\n".join([total_msg_30, msg])
                sum_pmsg = "\n".join([sum_pmsg, pmsg])
            if w_five:
                text_msg = "\n".join([text_msg, msg])
                sum_pmsg = "\n".join([sum_pmsg, pmsg])
            sum_msg = "\n".join([sum_msg, msg])
            #sum_pmsg = "\n".join([sum_pmsg, pmsg])
    #end table loop
#end sports loop
text_msg= text_msg.lstrip()
total_msg = total_msg.lstrip()
print(total_msg)
print(text_msg)
print(sum_pmsg)
#sum_msg = sum_msg + " testing"
 

if (text_msg != ""):
    print("within 5.. texting!")
    post_slack(":moneybag: " + text_msg, slack_channel)

if (total_msg != ""):
    print("within 20.. texting!")
    post_slack("20 MIN WARNING: " + total_msg, slack_channel) 

if (total_msg_30 != ""):
    print("within 30.. texting!")
    post_slack("30 MIN WARNING: " + total_msg_30, slack_channel)   

print("review\n")

if print_all:
    print(sum_msg)
    print(sum_pmsg)
   # sum_msg = "MORNING REPORT: " + sum_msg
<<<<<<< Updated upstream
    post_slack(sum_msg, slack_channel)
=======
    call(["./post_slack.py", sum_msg, slack_channel])
>>>>>>> Stashed changes
    # if (sum_pmsg != ""):
    #     print "sending knn data"
    #     call(["./post_slack.py", sum_pmsg, "betsy-knn"])
#print(soup.prettify())
