# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
import re
import datetime as dt
import psycopg2
import sys
import os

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

call(["python", "test5.py", "https://pregame.com/game-center/?t=2&a=1", "pregame_sides.html"])

with open("pregame_sides.html") as fp:
        soup = BeautifulSoup(fp, "html.parser")

sql_file = open("select_knn.sql")
sql_as_string = sql_file.read()

sql_file2 = open("select_knn_list.sql")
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

query = "SELECT gap_a, sharp, bigmoney, prosystems, model, experts, big_bet FROM temp.rd where rot=%s and type=1"

for sports in all_sports:
    sport = sports.find(class_='pggc-games-bar-subtitle').contents[0].replace("MAJ", "MLB: MAJ").replace('COLLEGE BASKETBALL', 'CBB').replace('COLLEGE FOOTBALL', 'CFB')
    # if (str(sport).find("COLLEGE BASKET"):
    #     sport = "CBB"
    print "doing ", sport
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

        total_tix= 0
        t= total_tickets.find('a')
        if t:
            try:
                total_tix = t.contents[0]
            except:
                print " total tix not found"
        

        cash = 0
        c = total_cash.find('a')
        cash_abv = ""
        if c:
            try:
                match = re.match('(\d*[.]?\d*)([KM]?)',c.contents[0].replace("$", ""))
                if match:
                    multiplier = 1
                    cash_abv = match.group(1) + match.group(2)
                    if match.group(2) == "K":
                        multiplier = 1000
                    elif match.group(2) == "M":
                        multiplier = 1000000
                    cash = float(match.group(1)) * multiplier
                else:
                    print "bad regex"
            except:
                print "no cash found"


        print "cash", cash
        
        open_spreads_array = []
        for data in open_odds:
            o = data.find_all('a', class_='pggc-col-data')
            for o_ in o:
                try:
                    match = re.match('([+-]?\d*[.]?\d*)',o_.contents[0].replace(u"½",".5"))
                    if match:
                        if match.group(1):
                            try: 
                                open_spreads_array.append(float(match.group(1)))
                            except:
                                print "cant find a spread"
                                open_spreads_array.append(0)
                        else: 
                            open_spreads_array.append(0)
                    else:
                        print "bad regex for open spreads"
                except Exception as e:
                    print "no odds found exception: ", e
                    open_spreads_array = [0,0]
                
                    

        spreads_array = []
        for data in odds:
            o = data.find_all('a', class_='pggc-col-data')
            for o_ in o:
                try:
                    match = re.match('([+-]?\d*[.]?\d*)',o_.contents[0].replace(u"½",".5"))
                    if match:
                        if match.group(1):
                            try: 
                                spreads_array.append(float(match.group(1)))
                            except:
                                    print "cant find a spread"
                                    spreads_array.append(0)
                        else:  
                            spreads_array.append(0)
                    else:
                        print "bad regex"
                except:
                    print "no odds found"
                    spreads_array = [0,0]

        game_spread = spreads_array[1]
        total_spread = spreads_array[0]
        open_gs =  open_spreads_array[1]
        total_open = open_spreads_array[0]

        if abs(game_spread)>100:
            if game_spread < 0:
                new = abs(100 / game_spread)
            else:
                new = game_spread / 100
        else:
            new = 1
        print "open game spread", open_gs, " game close spread ",game_spread
        print "total open spread", total_open, " total close spread ", total_spread



        cover = 0
        cover_t = 0
        scores_array = []
        for score in scores:
            scores_array.append(int(score.contents[0]))
        if scores:
            cover = scores_array[1] - scores_array[0] + game_spread
            cover_t = scores_array[1] + scores_array[0] - total_spread
        else:
            print "scores not found"
        print "team a covered team b by ", cover
        print "team a/b coeverd total by ", cover_t
        w_five=False
        w_15=False
        w_20=False
        w_30=False
        w_25=False
        gametime=""
        # if game_time:
        #     print game_time.contents[0]
        # else:
        #     game_time = "1:00 PM"

        if game_date and game_time:
            gamets = str(game_date.contents[0]) + " " + str(game_time.contents[0])
            print gamets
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
            gamets=""
            
        matchup = ""
        teams = []
        for names in team_names:
            for n in names.find_all('p'):
                try:
                    matchup = " ".join([matchup, re.sub('<[^<]+?>', '', str(n.contents[0]))])
                    teams.append(re.sub('<[^<]+?>', '', str(n.contents[0])))
                except:
                    teams.append("")
                    print "no matchup info"
        x=0
        for num in game_info:
            x = num.find('p').contents[0].replace(u"…","")
        p1=-1
        p2=-1
        g1=-1
        g2=-1
        picks = -1
        picks_t = -1
        over_last=0
        cash2 = 0
        cash2_abv = ""
        big_bet= 0
        for data in cash_percent:
            percent = data.find_all('a', class_='pggc-col-data')

            if cash>15000 and (w_30 or print_all):
                try:
                    carchive = percent[0]['href']
                    datetime_ = dt.datetime.strptime(gamets, "%m/%d/%y %I:%M %p")
                    strdate = datetime_.strftime("%Y-%m-%d")
                    detail_file =  x + "-" + strdate
                    print "getting url: ", carchive
                    call(["python", "get_carchive_all.py", "https://pregame.com" + carchive, detail_file])
                    call(["python", "monitor_big_bets.py", detail_file, gamets, x])
                    call(["python", "monitor_big_bets_total.py", detail_file, gamets, x])
                except Exception as e:
                    print "get carchive failed: ", e 

            for percentage in percent:
                    #print(percentage.prettify())
                    names = percentage.contents[0]
                    #print(names)
                    match= re.match('([ou])(\d+)%',names)
                    match_game = re.match('^(\d+)%',names)
                    if match:
                        over_last=1
                        p1 = int(match.group(2))
                        if match.group(1)=='u':
                            p1 = 100-p1
                        #if match.group
                        #print "percentage: ", match.group(2)
                    else:
                        match = re.match('-',names)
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
                    match= re.match('([ou])(\d+)%',names)
                    match_game = re.match('^(\d+)%',names)
                    if match:
                        over_last=1
                        p2 = int(match.group(2))
                        if match.group(1)=='u':
                            p2 = 100-p2
                        #if match.group
                        #print "percentage: ", match.group(2)
                    else:
                        match = re.match('-',names)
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
                    match= re.match('([ou])(\d+)%',names)
                    match_game = re.match('^(\d+)%',names)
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

        print g1, g2, g1-g2, (50-g1)*(50-g2), ((g2-g1)*(open_gs-game_spread))
        #print matchup, sport, x, g1, g2, cover, p1, p2, cover_t, total_tix,  picks, picks_t

        rot = int(x)
        # cur.execute(query, (x,))
        # action = cur.fetchone()
        # if cur.rowcount > 0:
        #     crt=int(action[1])
        #     stm=int(action[2]) 
        #     rlm=int(action[3])
        #     mny=int(action[4])
        #     experts=int(action[5])
        #     indic = crt + stm + rlm + mny + experts
        #     gap_a_text = str(action[0]) +  "% gap_a " + str(indic) + " indic "
        #     gap_a_num = int(action[0])
        #     big_bet = action[6]
        #     try:
        #         big_bet=int(big_bet)
        #     except:
        #         big_bet=0
        #     print "max bet found: ", big_bet
        # else:
        #     gap_a_text  = ""
        #     gap_a_num = 0
        #     crt=0
        #     stm=0
        #     rlm=0
        #     mny=0
        #     big_bet=0
        gap_a_text  = ""
        big_bet=0

        # adj_wager_sum = cash
        # if raw_tix_sum > 0:
        #     adj_wager_sum = adj_wager_sum * (cash / total_tix)
        #     print "adjust cash: "
        query = "INSERT into sports.data as rd (date, rot, sport, cash, tickets, cover, total, raw_tix_sum , wager_sum, open, close, picks, away_team, home_team)" \
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (date,rot)" \
        " DO UPDATE SET cash=%s, tickets=%s, cover=%s, total=%s, raw_tix_sum=%s, wager_sum=%s,open=%s, close=%s, picks=%s, sport=%s, away_team=%s, home_team=%s" \
        " where rd.rot=%s and rd.date=%s RETURNING id,big_bet;"
        row = ["0"]
        if gamets != "":
            cur.execute(query, (gamets, x, sport, g1, g2, cover, cover_t, total_tix, cash, open_gs, game_spread,
                picks, teams[0], teams[1], g1, g2, cover, cover_t, total_tix, cash, open_gs, game_spread,
                picks, sport, teams[0], teams[1], x, gamets))
            row = cur.fetchone()

        try: 
            big_bet=row[1]
            ratio = big_bet / cash
        except:
            big_bet=0
            ratio = 0

        cur.execute(sql_as_string, (row[0],))
        knn = cur.fetchone()
        try:
            p_score=float(knn[0])
            cover_margin=float(knn[1])
            rank="{:.2f}".format(float(knn[2]))
        except:
            p_score=-1
            cover_margin=0
            rank=0
        pmsg = ""
       
        pick_me = False

        #print "MATCHED MATCHED MATCHED MATCHED MATCHED MATCHED MATCHED MATCHED MATCHED Action Network is ", gap_a_text
        if abs(0.5-p_score)>=0.3 and abs(game_spread)<100 and p_score>=0:
            pick_me = True
        
        print str(new), str(cash), "{}".format(float(float(g2)-float(g1))/float(100))
        diffpct = (float(float(g2)-float(g1))/float(100))
        big_gap = new * cash * diffpct
        if (abs(big_gap)>25000 and abs(g1-g2)>=11):
            pick_me = True
            if big_gap < 0:
                take_team = teams[0]
                vs_team = teams[1]
            else:
                take_team = teams[1]
                vs_team = teams[0]
            
            instructions =  "Take " + take_team + " against " + vs_team
            msg = str(gametime) + " LARGE GAP ALERT: " + str(round(big_gap)) + " %: " + str(g1) + " cash:  " + str(cash_abv) + " " + str(x) + " " + instructions + " " + str(g2-g1) + "% gap, " + gap_a_text +  "open: " + str(open_gs) + " close: " + str(game_spread)
            print msg
            if w_20 and not w_five:
                total_msg = "\n".join([total_msg, msg])
            if w_30 and not w_20:
                total_msg_30 = "\n".join([total_msg_30, msg])
            if w_five:
                text_msg = "\n".join([text_msg, msg])
            sum_msg = "\n".join([sum_msg, msg])


        if ((abs(big_bet)>25000 and ('MLB' in sport)) or (abs(ratio)>=0.25 and ('MLB' not in sport))):
            pick_me = True
            if big_bet < 0:
                take_team = teams[0]
                vs_team = teams[1]
            else:
                take_team = teams[1]
                vs_team = teams[0]
            
            instructions =  "Take " + take_team + " against " + vs_team
            msg = str(gametime) + " *BIG BET RATIO ALERT*: " + str(big_bet) + " %:  " + str(g1) + " cash:  " + str(cash_abv) + " " + str(x) + " " + instructions + " " + str(g2-g1) + "% gap, " + gap_a_text +  "open: " + str(open_gs) + " close: " + str(game_spread)
            print msg
            if w_20 and not w_five:
                total_msg = "\n".join([total_msg, msg])
            if w_30 and not w_20:
                total_msg_30 = "\n".join([total_msg_30, msg])
            if w_five:
                text_msg = "\n".join([text_msg, msg])
            sum_msg = "\n".join([sum_msg, msg])

        # if (abs(g1-g2)>=11 and abs(gap_a_num)>=11 and cash>=37000):
        #     pick_me = True
        #     if g2-g1 < 0:
        #         take_team = teams[0]
        #         vs_team = teams[1]
        #     else:
        #         take_team = teams[1]
        #         vs_team = teams[0]
            
        #     instructions =  "Take " + take_team + " against " + vs_team
        #     msg = str(gametime) + " MAGNITUDE ALERT cash:  " + str(cash_abv) + " %:  " + str(g1) + " " + str(x) + " " + instructions + " " + str(g2-g1) + "% gap, " + gap_a_text +  "open: " + str(open_gs) + " close: " + str(game_spread) + " max bet:" + str(big_bet) 
        #     print msg
        #     if w_20 and not w_five:
        #         total_msg = "\n".join([total_msg, msg])
        #     if w_30 and not w_20:
        #         total_msg_30 = "\n".join([total_msg_30, msg])
        #     if w_five:
        #         text_msg = "\n".join([text_msg, msg])
        #     sum_msg = "\n".join([sum_msg, msg])

        if (abs(g1-g2)>=14 and abs(50-g2)>=19 and ('CFB' in sport) and cash>=37000):
            pick_me = True
            if g2-g1 > 0:
                take_team = teams[0]
                vs_team = teams[1]
            else:
                take_team = teams[1]
                vs_team = teams[0]
            
            instructions =  "Take " + take_team + " against " + vs_team
            msg = str(gametime) + " CFB FADE ALERT cash:  " + str(cash_abv) + " %:  " + str(g1) + " " + str(x) + " " + instructions + " " + str(g2-g1) + "% gap, " + gap_a_text +  "open: " + str(open_gs) + " close: " + str(game_spread) + " max bet:" + str(big_bet) 
            print msg
            if w_20 and not w_five:
                total_msg = "\n".join([total_msg, msg])
            if w_30 and not w_20:
                total_msg_30 = "\n".join([total_msg_30, msg])
            if w_five:
                text_msg = "\n".join([text_msg, msg])
            sum_msg = "\n".join([sum_msg, msg])
      
        if (abs(g1-g2)>=9 and ((50-g1)*(50-g2))>0 and ((g2-g1)*(open_gs-game_spread))>0 and (abs(50-g2)<19 or 'CFB' not in sport) and cash>=50000):
            pick_me = True
            if g2-g1 < 0:
                take_team = teams[0]
                vs_team = teams[1]
            else:
                take_team = teams[1]
                vs_team = teams[0]
               
            instructions =  "Take " + take_team + " against " + vs_team
            msg = str(gametime) + " cash:  " + str(cash_abv) + " %:  " + str(g1) + " " + str(x) + " " + instructions + " " + str(g2-g1) + "% gap, " + gap_a_text +  " open: " + str(open_gs) + " close: " + str(game_spread) + " max bet:" + str(big_bet) 
            print msg
            if w_20 and not w_five:
                total_msg = "\n".join([total_msg, msg])
            if w_30 and not w_20:
                total_msg_30 = "\n".join([total_msg_30, msg])
            if w_five:
                text_msg = "\n".join([text_msg, msg])
            sum_msg = "\n".join([sum_msg, msg])
        if ((open_gs+game_spread)/2 * (50-g2)) > 0 and  ((g2-g1)*(open_gs-game_spread))>=0 and abs(g1-g2)>=4 and cash>=40000:
            pick_me = True
            print "UNLOAD UNLOAD UNLOAD UNLOAD UNLOAD UNLOAD UNLOAD UNLOAD UNLOAD UNLOAD UNLOAD UNLOAD"
            if g2-g1 < 0:
                take_team = teams[0]
                vs_team = teams[1]
            else:
                take_team = teams[1]
                vs_team = teams[0]
               
            instructions =  "Take " + take_team + " against " + vs_team
            msg =  "UNLOAD ALERT, tickets on underdog!  " + str(gametime) + " cash: " + str(cash_abv) + " %:  " + str(g1) + " " + str(x) + " " + instructions + " " + str(g2-g1) + "% gap,  " + gap_a_text +  " open: " + str(open_gs) + " close: " + str(game_spread) + " max bet:" + str(big_bet) 
            if w_20 and not w_five:
                total_msg = "\n".join([total_msg, msg])
            if w_30 and not w_20:
                total_msg_30 = "\n".join([total_msg_30, msg])
            if w_five:
                text_msg = "\n".join([text_msg, msg])
            sum_msg = "\n".join([sum_msg, msg])

        if pick_me and (w_30 or print_all):
            if (0.5-p_score) > 0:
                take_team = teams[0]
                vs_team = teams[1]
            else:
                take_team = teams[1]
                vs_team = teams[0]

            if (abs(0.5-p_score))>=0.3:
                p_score_text = " *P-SCORE " + str(p_score) + "*"
            else:
                p_score_text = " P-SCORE " + str(p_score)
            
            instructions =  "Take " + take_team + " against " + vs_team
            
            cur.execute(sql_as_string2, (row[0],))
            knn = cur.fetchall()
            pmsg = instructions + p_score_text + " cover margin: " + str(cover_margin) + " rank: " + str(rank) + "\n```"
            for k in knn:
                pmsg = pmsg + str(k) + "\n"
            pmsg = pmsg + "```"

            
            msg = str(gametime) + " " + str(sport) + p_score_text + " cover margin: " + str(cover_margin) + " rank: " + str(rank) + " cash:  " + str(cash_abv) + " " + str(x) + " " + instructions + " " + str(g2-g1) + "% gap, " + gap_a_text +  "open: " + str(open_gs) + " close: " + str(game_spread)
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
            #print msg

 
    #end table loop
#end sports loop
text_msg= text_msg.lstrip()
total_msg = total_msg.lstrip()
total_msg_30 = total_msg_30.lstrip()
sum_pmsg = sum_pmsg.lstrip()
#sum_pmsg = sum_pmsg + "```"
print total_msg
print text_msg
print sum_pmsg

if (text_msg != ""):
    print "within 5.. texting!"
    call(["python", "slack.py", text_msg])
    if (sum_pmsg != ""):
        print "sending knn data"
        call(["python", "slack.py", sum_pmsg, "betsy-knn"])

if (total_msg != ""):
    print "within 20.. texting!"
    call(["python", "slack.py", "20 MIN WARNING: " + total_msg]) 
    if (sum_pmsg != ""):
        print "sending knn data"
        call(["python", "slack.py", sum_pmsg, "betsy-knn"])  

if (total_msg_30 != ""):
    print "within 30.. texting!"
    call(["python", "slack.py", "30 MIN WARNING: " + total_msg_30])   
    if (sum_pmsg != ""):
        print "sending knn data"
        call(["python", "slack.py", sum_pmsg, "betsy-knn"])

# if (sum_pmsg != ""):
#     print "sending knn data"
#     call(["python", "slack.py", sum_pmsg, "betsy-knn"])

print "review\n"

if print_all:
    print sum_msg
    # call(["python", "slack.py", sum_msg])
    # if (sum_pmsg != ""):
    #     print "sending knn data"
    #     call(["python", "slack.py", sum_pmsg, "betsy-knn"])
#print(soup.prettify())
