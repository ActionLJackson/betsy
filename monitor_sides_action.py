# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
import re
import datetime as dt
import psycopg2
import sys

try:
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost'")
except Exception as e:
    print "I am unable to connect to the database ",
conn.autocommit = True
cur = conn.cursor()

#gamets = sys.argv[1]

from subprocess import call
call(["python", "get_action.py", "https://www.actionnetwork.com/mlb/public-betting"])


with open("selenium/action_ml.html") as fp:
        soup = BeautifulSoup(fp, "html.parser")
        

def within_x_min(datetime_str,x_):
    datetime_ = dt.datetime.strptime(datetime_str, "%m/%d/%y %I:%M %p")
    return abs(dt.datetime.now() - datetime_) < dt.timedelta(minutes=x_) and datetime_ > dt.datetime.now()

all_games = soup.find("table", {"class" : "view__table"})


total_msg = ""
total_msg_30 = ""
text_msg = ""
sum_msg = ""
'''
query = "INSERT into nba.rawdata as rd (date, rot, sport, cash, tickets, cover, cash_t, tickets_t, cover_t, total, total_cash, open, close, open_t, close_t, picks, picks_t)" \
" VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (date,rot)" \
" DO UPDATE SET cash=%s, tickets=%s, cover=%s, cash_t=%s, tickets_t=%s, cover_t=%s, total=%s, total_cash=%s, open=%s, close=%s, open_t=%s, close_t=%s, picks=%s, picks_t=%s, sport=%s" \
" where rd.rot=%s and rd.date=%s"
'''
#print query

query = "INSERT into temp.rd as rd (rot, gap_a) VALUES(%s, %s) ON CONFLICT (rot) DO UPDATE SET gap_a=%s where rd.rot=%s"

for row in all_games.findAll('tr')[1:]:
    matchup_link = row.find('a',class_='game-matchup-link')
    matchup_rot = matchup_link.find('span', class_ = 'text-muted').get_text()

    
    gap1 = row.find('div', class_='text-success').select_one('span.d-block').get_text().replace("+","").replace("%","")
    gap2 = row.find('div', class_='text-success').select_one('span.d-block.mt-2').get_text().replace("+","").replace("%","")

    if gap1 == "":
        gap1 = 0
    if gap2 == "":
        gap2 = 0
    gap = (-int(gap1), int(gap2)) [gap1 < gap2]

    print "rotation: ", matchup_rot, "gap: ", gap
    cur.execute(query, (matchup_rot, gap, gap, matchup_rot))

#     all_tables = sports.find_all(class_='pggc-game')
#     for table in all_tables:
#         cash_percent = table.find_all(class_='pggc-col--cash')
#         ticket_percent = table.find_all(class_='pggc-col--ticket')
#         picks_percent = table.find_all(class_='pggc-col--pick')
#         game_info = table.find_all(class_='pggc-col--game-number')
#         team_names = table.find_all(class_='pggc-col--team')
#         game_date = table.find(class_='pggc-col-data--date')
#         game_time = table.find(class_='pggc-col-data--time')
#         scores = table.find_all(class_='pggc-data--game-score')
#         open_odds =  table.find_all(class_='pggc-col--open')
#         odds = table.find_all(class_='pggc-col--current')
#         total_cash = table.find(class_='pggc-col--cash-action')
#         total_tickets = table.find(class_='pggc-col--ticket-action')

#         total_tix= 0
#         t= total_tickets.find('a')
#         if t:
#             try:
#                 total_tix = t.contents[0]
#             except:
#                 print " total tix not found"
        

#         cash = 0
#         c = total_cash.find('a')
#         cash_abv = ""
#         if c:
#             try:
#                 match = re.match('(\d*[.]?\d*)([KM]?)',c.contents[0].replace("$", ""))
#                 if match:
#                     multiplier = 1
#                     cash_abv = match.group(1) + match.group(2)
#                     if match.group(2) == "K":
#                         multiplier = 1000
#                     elif match.group(2) == "M":
#                         multiplier = 1000000
#                     cash = float(match.group(1)) * multiplier
#                 else:
#                     print "bad regex"
#             except:
#                 print "no cash found"


#         print "cash", cash
#         modifier =0
#         open_spreads_array = []
#         for data in open_odds:
#             o = data.find_all('a', class_='pggc-col-data')
#             for o_ in o:
#                 try:
#                     print o_.contents[0]
#                     match = re.match('(\d*[.]?\d*)([\+-]?.*)',o_.contents[0].replace(u"½",".5"))
#                     if match:
#                         if match.group(1):
#                             if match.group(2):
#                                 if match.group(2) == "+ev":
#                                     modifier = -0.1 
#                                 else:
#                                     modifier = -(float(match.group(2).replace('1','',1)) / 100)
#                             try: 
#                                 open_spreads_array.append(float(match.group(1)) + modifier)
#                             except:
#                                 print "cant find a spread"
#                                 open_spreads_array.append(0)
#                         else: 
#                             open_spreads_array.append(0)
#                     else:
#                         print "bad regex for open spreads"
#                 except:
#                     print "no odds found"
#                     open_spreads_array = [0,0]
                
                    
#         modifier=0
#         spreads_array = []
#         for data in odds:
#             o = data.find_all('a', class_='pggc-col-data')
#             for o_ in o:
#                 try:
#                     match = re.match('(\d*[.]?\d*)([\+-]?.*)',o_.contents[0].replace(u"½",".5"))
#                     if match:
#                         if match.group(1):
#                             if match.group(2):
#                                 if match.group(2) == "+ev":
#                                     modifier = -0.1 
#                                 else:
#                                     modifier = -(float(match.group(2).replace('1', '',1)) / 100)
                            
#                             try: 
#                                 spreads_array.append(float(match.group(1)) + modifier)
#                             except:
#                                     print "cant find a spread"
#                                     spreads_array.append(0)
#                         else:  
#                             spreads_array.append(0)
#                     else:
#                         print "bad regex"
#                 except:
#                     print "no odds found"
#                     spreads_array = [0,0]

#         game_spread = spreads_array[1]
#         total_spread = spreads_array[0]
#         open_gs =  open_spreads_array[1]
#         total_open = open_spreads_array[0]
#         if total_spread < 0:
#             open_gs = -open_spreads_array[0]
#             total_open = open_spreads_array[1]
#             game_spread = -total_spread
#             total_spread = spreads_array[1]
#         if abs(game_spread)>100:
#             if game_spread < 0:
#                 new = abs(100 / game_spread)
#             else:
#                 new = game_spread / 100
#         print "open game spread", open_gs, " game close spread ",game_spread
#         print "total open spread", total_open, " total close spread ", total_spread



#         cover = 0
#         cover_t = 0
#         scores_array = []
#         for score in scores:
#             scores_array.append(int(score.contents[0]))
#         if scores:
#             cover = scores_array[1] - scores_array[0] + game_spread
#             cover_t = scores_array[1] + scores_array[0] - total_spread
#         else:
#             print "scores not found"
#         print "team a covered team b by ", cover
#         print "team a/b coeverd total by ", cover_t
#         w_five=False
#         w_15=False
#         w_20=False
#         w_30=False
#         w_25=False
#         gametime=""
#         if game_date and game_time:
#             gamets = str(game_date.contents[0]) + " " + str(game_time.contents[0])
#             print gamets
#             gametime = game_time.contents[0]
#             if within_x_min(gamets,15):
#                 w_15=True
#             if within_x_min(gamets,10):
#                 w_five=True
#             if within_x_min(gamets,20):
#                 w_20=True
#             if within_x_min(gamets,30):
#                 w_30=True
#             if within_x_min(gamets,25):
#                 w_25=True
#         matchup = ""
#         teams = []
#         for names in team_names:
#             for n in names.find_all('p'):
#                 try:
#                     matchup = " ".join([matchup, re.sub('<[^<]+?>', '', str(n.contents[0]))])
#                     teams.append(n.contents[0])
#                 except:
#                     print "no matchup info"
#         x=0
#         for num in game_info:
#             for n in num.find_all('p'):
#                 x = n.contents[0]
#         p1=-1
#         p2=-1
#         g1=-1
#         g2=-1
#         picks = -1
#         picks_t = -1
#         over_last=0
#         cash2 = 0
#         cash2_abv = ""
#         for data in cash_percent:
#             percent = data.find_all('a', class_='pggc-col-data')
 
#             for percentage in percent:
#                     #print(percentage.prettify())
#                     names = percentage.contents[0]
#                     #print(names)
#                     match= re.match('([ou])(\d+)%',names)
#                     match_game = re.match('^(\d+)%',names)
#                     if match:
#                         over_last=1
#                         p1 = int(match.group(2))
#                         if match.group(1)=='u':
#                             p1 = 100-p1
#                         #if match.group
#                         #print "percentage: ", match.group(2)
#                     else:
#                         match = re.match('-',names)
#                         over_last=1
                    
#                     if match_game:
#                         over_last=0
#                         g1 = int(match_game.group(1))

#                             #print " game percentage", g1
#         if over_last==0:
#             g1 = 100 - g1
#         for data in ticket_percent:
#             percent = data.find_all('a', class_='pggc-col-data')
#             for percentage in percent:
#                     #print(percentage.prettify())
#                     names = percentage.contents[0]
#                     #print(names)
#                     match= re.match('([ou])(\d+)%',names)
#                     match_game = re.match('^(\d+)%',names)
#                     if match:
#                         over_last=1
#                         p2 = int(match.group(2))
#                         if match.group(1)=='u':
#                             p2 = 100-p2
#                         #if match.group
#                         #print "percentage: ", match.group(2)
#                     else:
#                         match = re.match('-',names)
#                         over_last=1
                    
#                     if match_game:
#                         over_last=0
#                         g2 = int(match_game.group(1))
#                         #print " game percentage", g2
#         if over_last==0:
#             g2 = 100 - g2

#         for data in picks_percent:
#             percent = data.find_all('a', class_='pggc-col-data')
#             for percentage in percent:
#                     #print(percentage.prettify())
#                     names = percentage.contents[0]
#                     #print(names)
#                     match= re.match('([ou])(\d+)%',names)
#                     match_game = re.match('^(\d+)%',names)
#                     if match:
#                         over_last=1
#                         picks_t = int(match.group(2))
#                         if match.group(1)=='u':
#                             picks_t = 100-picks_t
#                         #if match.group
#                         #print "percentage: ", match.group(2)
#                     if match_game:
#                         over_last=0
#                         picks = int(match_game.group(1))
#                         #print " game percentage", g2
        
#         if over_last==0:
#             picks = 100 - picks

#         print g1, g2, g1-g2, (50-g1)*(50-g2), ((g2-g1)*(open_gs-game_spread))
#         print matchup, sport, x, g1, g2, cover, p1, p2, cover_t, total_tix,  picks, picks_t

#         if (abs(p1-p2)>=29 and (p1-p2)*(total_spread-total_open)>=0 and p2>67 and cash>=10000):
#             msg = str(gametime) + " UNDER ALERT cash:  " + str(cash-cash2) + " " + str(x) + " " + matchup + " " + str(p1-p2) + "% gap, open: " + str(total_open) + " close: " + str(total_spread)
#             print msg
#             if w_20 and not w_five:
#                 total_msg = "\n".join([total_msg, msg])
#             if w_five:
#                 text_msg = "\n".join([text_msg, msg])
#             if w_30 and not w_20:
#                 total_msg_30 = "\n".join([total_msg_30, msg])
#             sum_msg = "\n".join([sum_msg, msg])
#         if ((p1-p2)>=20 and (p1-p2)*(total_spread-total_open)>=0 and p2<60 and cash>=10000):
#             msg = str(gametime) + " OVER ALERT cash:  " + str(cash-cash2) + " " + str(x) + " " + matchup + " " + str(p1-p2) + "% gap, open: " + str(total_open) + " close: " + str(total_spread)
#             print msg
#             if w_20 and not w_five:
#                 total_msg = "\n".join([total_msg, msg])
#             if w_five:
#                 text_msg = "\n".join([text_msg, msg])
#             if w_30 and not w_20:
#                 total_msg_30 = "\n".join([total_msg_30, msg])
#             sum_msg = "\n".join([sum_msg, msg])
#         if (abs(p1-p2)>=15  and ('NFL' in sport)):
#             msg = str(gametime) + " NFL TOTAL ALERT cash:  " + str(cash-cash2) + " " + str(x) + " " + matchup + " " + str(p1-p2) + "% gap, open: " + str(total_open) + " close: " + str(total_spread)
#             print msg
#             if w_20 and not w_five:
#                 total_msg = "\n".join([total_msg, msg])
#             if w_five:
#                 text_msg = "\n".join([text_msg, msg])
#             if w_30 and not w_20:
#                 total_msg_30 = "\n".join([total_msg_30, msg])
#             sum_msg = "\n".join([sum_msg, msg])
#     #end table loop
# #end sports loop
# text_msg= text_msg.lstrip()
# total_msg = total_msg.lstrip()
# print total_msg
# print text_msg
# #sum_msg = sum_msg + " testing"

# if (text_msg != ""):
#     print "within 5.. texting!"
#     call(["python", "twillio.py", text_msg])

# if (total_msg != ""):
#     print "within 20.. texting!"
#     call(["python", "twillio.py", "20 MIN WARNING: " + total_msg])

# if (total_msg_30 != ""):
#     print "within 30.. texting!"
#     call(["python", "twillio.py", "30 MIN WARNING: " + total_msg_30])

# print "review\n"
# print sum_msg
# #print(soup.prettify())
