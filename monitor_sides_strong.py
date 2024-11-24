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

slack_channel = "alerts"

if not print_all:
    call(["python", "test5.py", "https://pregame.com/game-center/?t=2&a=1", "selenium/pregame_sides.html"])

with open("selenium/pregame_sides.html") as fp:
        soup = BeautifulSoup(fp, "html.parser")

sql_file = open("select_knn.sql")
sql_as_string = sql_file.read()

sql_file2 = open("select_knn_list.sql")
sql_as_string2 = sql_file2.read()
        
today_ = dt.datetime.now()
strdate = today_.strftime("%Y-%m-%d")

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


        try:
            print table['data-eventid']
            pg_game_id = int(table['data-eventid'])
        except:
            print "no event id found"
            pg_game_id = 0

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
        try: 
            for score in scores:
                scores_array.append(int(score.contents[0]))
            if scores:
                cover = scores_array[1] - scores_array[0] + game_spread
                cover_t = scores_array[1] + scores_array[0] - total_spread
            else:
                print "scores not found"
        except Exception as e:
            print "scores not found exception: ", e
            scores_array = [0,0]
            cover = 0
            cover_t = 0
        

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
            gamets=strdate
            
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
            x = num.find('p').contents[0].replace(u"…","308")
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

        #print g1, g2, g1-g2, (50-g1)*(50-g2), ((g2-g1)*(open_gs-game_spread))
        try:
            print matchup, sport, x, g1, g2, cover, p1, p2, cover_t, total_tix,  picks, picks_t
        except Exception as e:
            print "Failed to print vars:", e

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
        query = "UPDATE sports.data as rd SET cash=%s, tickets=%s, cover=%s, total=%s, raw_tix_sum=%s, wager_sum=%s,open=%s, close=%s, picks=%s, sport=%s, away_team=%s, home_team=%s" \
        " where rd.pg_game_id=%s RETURNING id,big_bet, tickets_dk, cash_dk, tickets_dk_ml, cash_dk_ml, tickets_pg_ml, cash_pg_ml, wager_sum_ml, big_bet_ml," \
        " tickets_circa, cash_circa, tickets_circa_ml, cash_circa_ml;"
        row = ["0"]


        cur.execute(query, (g1, g2, cover, cover_t, total_tix, cash, open_gs, game_spread,
            picks, sport, teams[0], teams[1], pg_game_id))
        row = cur.fetchone()
        if cur.rowcount > 0:
            big_bet = 0
            try: 
                big_bet=row[1]
            except:
                big_bet=0
            try: 
                ratio = big_bet / float(cash)
                tickets_dk = int(row[2])
                cash_dk = int(row[3])
                dk_gap = tickets_dk - cash_dk

            except Exception as e:
                print "first block fail"
                print e
                ratio = 0
                tickets_dk = 0
                cash_dk = 0
                dk_gap = 0

            try: 
                tickets_dk_ml = int(row[4])
                cash_dk_ml = int(row[5])
                dk_gap_ml = tickets_dk_ml - cash_dk_ml
                tickets_pg_ml = int(row[6])
                cash_pg_ml = int(row[7])
                pg_gap_ml = tickets_pg_ml - cash_pg_ml
                tickets_circa_ml = int(row[12])
                cash_circa_ml = int(row[13])
                circa_gap_ml = tickets_circa_ml - cash_circa_ml
                tickets_circa = int(row[10])
                cash_circa = int(row[11])
                circa_gap = tickets_circa - cash_circa
            except Exception as e:
                print "second block fail"
                print e
                tickets_dk_ml = 0
                cash_dk_ml = 0
                dk_gap_ml = 0
                tickets_pg_ml = 0
                cash_pg_ml = 0
                pg_gap_ml = 0
                circa_gap_ml = 0
                cash_circa_ml = 0
                tickets_circa_ml = 0
                tickets_circa = 0
                cash_circa = 0
                circa_gap = 0
            
            try:
                wager_sum_ml = int(row[8])
                big_bet_ml = int(row[9])
            except Exception as e:
                print "cant get wager sum"
                print e
                wager_sum_ml = 0
                big_bet_ml = 0
        else:
            print "no record inserted, continuing"

        pmsg = ""
        msg = ""
       
        pick_me = False
        
        #print str(new), str(cash), "{}".format(float(float(g2)-float(g1))/float(100))
        # diffpct = (float(float(g2)-float(g1))/float(100))
        # big_gap = new * cash * diffpct
        
        combined_gap = dk_gap + (g2-g1) + pg_gap_ml + dk_gap_ml
        combined_gap2 = dk_gap + (g2-g1) + pg_gap_ml + dk_gap_ml + circa_gap_ml + circa_gap
        if (('MLB' in sport) or ('NHL' in sport)):
            dk_gap_ml = dk_gap
            dk_gap = tickets_dk_ml - cash_dk_ml
            circa_gap = circa_gap_ml   
            circa_gap_ml = tickets_circa - cash_circa

        if abs(dk_gap + (g2-g1))>=40 and (cash>=30000) and abs(dk_gap)>=15 and abs(g2-g1)>=15:
            pick_me = True

        print combined_gap, " ", wager_sum_ml, " ", open_gs, " ", game_spread, " ", pg_gap_ml, " ", dk_gap
        if abs(combined_gap)>=60 and (wager_sum_ml>=5000) and (abs(game_spread)>=6 or abs(open_gs)>=6) and (pg_gap_ml*dk_gap>=0):
            msg = msg + ":hammer: :hammer: :hammer:"
            print "hammer (big spreaad)"
            pick_me = True
        
        if abs(combined_gap)>=80 and (wager_sum_ml>=5000) and (abs(game_spread)<=6 or abs(open_gs)<=6) and ((pg_gap_ml*dk_gap)>=0):
            msg = msg + ":hammer_and_pick: :hammer_and_pick: :hammer_and_pick:"
            print "hammer (small spread)!"
            pick_me = True

        if abs(combined_gap2)>=80 and (wager_sum_ml>=5000) and ((pg_gap_ml*dk_gap>=0) and (dk_gap*circa_gap)>=0 and circa_gap_ml*dk_gap_ml>=0):
            msg = msg + ":bomb: :bomb: :bomb:"
            print "hammer (small spread)!"
            pick_me = True


        if pick_me and (w_30 or print_all):
            if (dk_gap) < 0:
                take_team = teams[0]
                vs_team = teams[1]
            else:
                take_team = teams[1]
                vs_team = teams[0]
            
            if (abs(ratio)>0.25):
                ratio_text = " *ratio: {:.2f}*".format(ratio)
            else:
                ratio_text = " ratio: {:.2f}".format(ratio) 
                
            try:
                if (abs(big_bet)>=15000):
                    ratio_text = ratio_text + " max bet: *" + str(big_bet) + "*"
                else:
                    ratio_text = ratio_text + " max bet: " + str(big_bet)
                if (abs(big_bet_ml)>=15000):
                    ratio_text = ratio_text + " max bet ML: *" + str(big_bet_ml) + "*"
                else:
                    ratio_text = ratio_text + " max bet ML: " + str(big_bet_ml)
            except Exception as e:
                print e

            instructions =  "Take " + take_team + " against " + vs_team

            if abs(g2-g1)>=20:
                gap_text = " *" + str(g2-g1) + "%* pg_gap, "
            else:
                gap_text = " " + str(g2-g1) + "% pg_gap, "
            #     gap_text = " %: " + str(g1) + " <https://pregame.com/game-center/" + pg_game_id + "/consensus-archive" + "|" + \
            #       str(g2-g1) + "%> pg_gap, "
           
            if abs(dk_gap)>=20:
                gap_text = gap_text +  "*" + str(dk_gap) + "% dk_gap*, "
            else:
                gap_text = gap_text + str(dk_gap) + "% dk_gap, "

            if abs(circa_gap)>=20:
                gap_text = gap_text +  "*" + str(circa_gap) + "% circa_gap*, "
            else:
                gap_text = gap_text + str(circa_gap) + "% circa_gap, "

            # msg = msg + str(gametime) + " " + str(sport)[0:3] + p_score_text + ratio_text + \
            #     " cover margin: " + str(cover_margin) + \
            #     " rank: " + str(rank) + " cash: " + str(cash_abv) \
            #     + " rot:" + str(x) + " " + instructions  + gap_text + \
            #     "open: " + str(open_gs) + " close: " + str(game_spread) 

            if abs(dk_gap_ml)>=20:
                gap_text = gap_text +  "*" + str(dk_gap_ml) + "% dk_gap_ml*, "
            else:
                gap_text = gap_text + str(dk_gap_ml) + "% dk_gap_ml, "

            if abs(circa_gap_ml)>=20:
                gap_text = gap_text +  "*" + str(circa_gap_ml) + "% circa_gap_ml*, "
            else:
                gap_text = gap_text + str(circa_gap_ml) + "% circa_gap_ml, "

            if abs(pg_gap_ml)>=20:
                gap_text = gap_text +  "*" + str(pg_gap_ml) + "% pg_gap_ml*, "
            else:
                gap_text = gap_text + str(pg_gap_ml) + "% pg_gap_ml, "

            if abs(cash)>=100000:
                cash_text = " spread cash: *" + str(cash_abv) + "*"
            else:
                cash_text = " spread cash: " + str(cash_abv) 

            try:
                if abs(wager_sum_ml)>=5000:
                    cash_text = cash_text + " moneyline cash: *" + str(wager_sum_ml) + "*"
                else:
                    cash_text = cash_text + " moneyline cash: " + str(wager_sum_ml)   
            except Exception as e:
                print e
        

            msg = msg + str(gametime) + " " + str(sport)[0:3] + " " + instructions + ratio_text + \
                str(cash_text) + " rotation number: " + str(x) + " " + gap_text + \
                "open: " + str(open_gs) + " close: " + str(game_spread) 
            
            if w_20 and not w_five:
                total_msg = "\n".join([total_msg, msg])
            if w_30 and not w_20:
                total_msg_30 = "\n".join([total_msg_30, msg])
            if w_five:
                text_msg = "\n".join([text_msg, msg])
            sum_msg = "\n".join([sum_msg, msg])
            #print msg

 
    #end table loop
#end sports loop
text_msg= text_msg.lstrip()
total_msg = total_msg.lstrip()
total_msg_30 = total_msg_30.lstrip()
#sum_pmsg = sum_pmsg + "```"
print total_msg
print text_msg
#print sum_pmsg

if print_all:
    slack_channel = "betsy-bb"

if (text_msg != ""):
    print "within 5.. texting!"
    call(["python", "slack.py", ":moneybag: " + text_msg, slack_channel])
  
if (total_msg != ""):
    print "within 20.. texting!"
    call(["python", "slack.py", "20 MIN WARNING: " + total_msg, slack_channel]) 
  
if (total_msg_30 != ""):
    print "within 30.. texting!"
    call(["python", "slack.py", "30 MIN WARNING: " + total_msg_30, slack_channel])   

# if (text_msg != ""):
#     print "within 5.. texting!"
#     call(["python", "slack.py", ":moneybag: " + text_msg, slack_channel])
  
# if (total_msg != ""):
#     print "within 20.. texting!"
#     call(["python", "slack.py", "20 MIN WARNING: " + total_msg, slack_channel]) 
  
# if (total_msg_30 != ""):
#     print "within 30.. texting!"
#     call(["python", "slack.py", "30 MIN WARNING: " + total_msg_30, slack_channel])   

print "review\n"

if print_all:
    print sum_msg
    call(["python", "slack.py", sum_msg, slack_channel])
    # if (sum_pmsg != ""):
    #     print "sending knn data"
    #     call(["python", "slack.py", sum_pmsg, "betsy-knn"])
#print(soup.prettify())
