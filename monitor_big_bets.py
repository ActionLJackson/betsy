# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
from subprocess import call
import re
import datetime as dt
import psycopg2
import sys

try:
   conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
except Exception as e:
   print "I am unable to connect to the database: " , e
   exit(1)
conn.autocommit = True
cur = conn.cursor()

#date = sys.argv[2]
rot = sys.argv[2]

with open(sys.argv[1]) as fp:
        soup = BeautifulSoup(fp, "html.parser")
        

all_moves = soup.find_all(class_='pg-move-list')

total_msg = ""
total_msg_30 = ""
text_msg = ""
sum_msg = ""

query = "UPDATE temp.rd SET big_bet=%s where rot=%s"

for move in all_moves:

    total_cash = move.find_all('td', class_='pg-col--cash-action')
    ticket_percent = move.find_all(class_='pg-col--cash-percent')
    ticket_num = move.find_all(class_='pg-col--ticket-action')
    
    #print total_cash
    j=0
    p_sum = 0
    p_n = 0
    p_cash = 0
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


        print "cash", cash,

        print "percent ", 
        p = ticket_percent[j].find('p', class_='pg-col-data').contents[0].replace("%", "")
        if float(p) > 0:
            n = int(ticket_num[j].find('p', class_='pg-col-data').contents[0])

            print float(p),
            s = cash / (float(p) / 100)
            print "sum: ", s, " n:", n,
            d_sum = p_sum - s
            d_n = p_n - n
            d_cash = p_cash - cash
            
            if d_sum > 10000 and d_n <= 2: 
                if abs(d_cash - d_sum)<1000:
                    side = -1
                else:
                    side = 1
                print "DIFF DIFF: ", (d_sum*side), " increase in num of tix:", d_n, 
                
                cur.execute(query, ((d_sum*side), rot))
        print " done:", j        
        j= j+1
        p_sum = s
        p_n = n
        p_cash = cash
        

