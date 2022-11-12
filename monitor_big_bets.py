# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
from subprocess import call
import re
import datetime as dt
import psycopg2
import sys
import gzip

# def within_x_min(d1_,d2_,x):
#     d1 = dt.datetime.strptime(d1_, "%I:%M %p")
#     d2 = dt.datetime.strptime(d2_, "%I:%M %p")
#     #dt.timedelta(minutes=x)
#     return abs(d2 - d1) <= dt.timedelta(minutes=x)

try:
   conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
except Exception as e:
   print "I am unable to connect to the database: " , e
   exit(1)
conn.autocommit = True
cur = conn.cursor()

date = sys.argv[2]
rot = sys.argv[3]

dir = "pregame_side/detail/"
with gzip.open(dir + sys.argv[1] + ".html.gz") as fp:
        soup = BeautifulSoup(fp, "html.parser")

with gzip.open(dir + sys.argv[1] + ".html2.gz") as fp:
        soup2 = BeautifulSoup(fp, "html.parser")

all_moves_road = soup.find_all(class_='pg-move-list')
all_moves_home = soup2.find_all(class_='pg-move-list')

query = "INSERT into sports.data as rd (date, rot, big_bet) VALUES (%s, %s, %s) ON CONFLICT (date,rot)" \
        " DO UPDATE SET big_bet=%s where rd.date::date=%s and rd.rot=%s" 

max_bet=0
side = 0
for move in all_moves_road:

    total_cash = move.find_all('td', class_='pg-col--cash-action')
    cash_percent = move.find_all(class_='pg-col--cash-percent')
    ticket_num = move.find_all(class_='pg-col--ticket-action')
    ticket_percent = move.find_all(class_='pg-col--ticket-percent')
    times = move.find_all(class_='pg-col--time')
    
    #print total_cash
    j=0
    p_n = 0
    p_cash=0
    for t_cash in total_cash:
        s = 0

        cash = 0
        
        c = t_cash.find('p', class_='pg-col-data')
        cash_abv = ""
        if c:
            #print c.contents
            try:
                match = re.match('(\d*[\,]?\d*)([KM]?)',c.contents[0].replace("$", "").replace(",", ""))
                if match:
                    multiplier = 1
                    #cash_abv = match.group(1) + match.group(2)
                    if match.group(2) == "K":
                        multiplier = 1000
                    elif match.group(2) == "M":
                        multiplier = 1000000
                    cash = float(match.group(1)) * multiplier
                else:
                    print "bad regex"
            except:
                print "no cash found"


        #print "cash", cash,

        # print "percent ", 
        p = cash_percent[j].find('p', class_='pg-col-data').contents[0].replace("%", "")
        tp = ticket_percent[j].find('p', class_='pg-col-data').contents[0].replace("%", "")
        if float(p) > 0 and float(tp)>0:
            n = int(ticket_num[j].find('p', class_='pg-col-data').contents[0])
            d_cash = p_cash - cash
            d_n = p_n - n
            #print "d_cash: ", d_cash, " d_n:", d_n
            if d_cash > max_bet and d_n == 1:

                max_bet=d_cash
                side = -1
                # cur.execute(query, ((d_cash), d_n, d_ts, date, rot))
                # break
     
        j= j+1
        p_n = n
        p_cash = cash

for move in all_moves_home:

    total_cash = move.find_all('td', class_='pg-col--cash-action')
    cash_percent = move.find_all(class_='pg-col--cash-percent')
    ticket_num = move.find_all(class_='pg-col--ticket-action')
    ticket_percent = move.find_all(class_='pg-col--ticket-percent')
    times = move.find_all(class_='pg-col--time')
    
    j=0
    p_n=0
    p_cash=0

    for t_cash in total_cash:

        cash = 0
        
        c = t_cash.find('p', class_='pg-col-data')
        cash_abv = ""
        if c:
            #print c.contents
            try:
                match = re.match('(\d*[\,]?\d*)([KM]?)',c.contents[0].replace("$", "").replace(",", ""))
                if match:
                    multiplier = 1
                    #cash_abv = match.group(1) + match.group(2)
                    if match.group(2) == "K":
                        multiplier = 1000
                    elif match.group(2) == "M":
                        multiplier = 1000000
                    cash = float(match.group(1)) * multiplier
                else:
                    print "bad regex"
            except:
                print "no cash found"


        #print "cash", cash,

        # print "percent ", 
        p = cash_percent[j].find('p', class_='pg-col-data').contents[0].replace("%", "")
        tp = ticket_percent[j].find('p', class_='pg-col-data').contents[0].replace("%", "")
        if float(p) > 0 and float(tp)>0:
            n = int(ticket_num[j].find('p', class_='pg-col-data').contents[0])
            d_cash = p_cash - cash
            d_n = p_n - n
            
            if d_n==1:
                if d_cash == max_bet and side == -1:
                    side = 0 
                
                #print "d_cash: ", d_cash, " d_n:", d_n
                if d_cash > max_bet:

                    max_bet=d_cash
                    side = 1

            
                
                # break
        else:
            n=0
        j= j+1
        p_n=n
        p_cash=cash

if max_bet > 0:
    cur.execute(query, (date, rot, (max_bet*side), (max_bet*side), date, rot))
    print "date: ",date, "rot: ",rot, "max bet side:", max_bet*side

