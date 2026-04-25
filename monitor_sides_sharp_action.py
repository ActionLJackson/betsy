# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
import psycopg2
import sys
import re

try:
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost'")
except Exception as e:
    print(("I am unable to connect to the database ", e))
conn.autocommit = True
cur = conn.cursor()

sport = sys.argv[1]

with open("selenium/action_side_" + sport + ".html") as fp:
        soup = BeautifulSoup(fp, "html.parser")

all_games = soup.find("table")


query = "INSERT into temp.rd as rd (rot, gap_a, sharp, bigmoney, prosystems, model, experts, type) VALUES(%s, %s, %s, %s, %s, %s, %s, 1)"

for row in all_games.findAll('tr')[1:]:

    try:
        matchup_rot = row.select_one('span.game-info__rot-number').get_text().strip()
    except Exception as e:
        print(("Unable to find rotation number because: ", e))
        continue
    #print matchup_rot
    p = []
    crt = 0
    stm = 0
    rlm = 0
    mny = 0
    

    data = row.findAll('div', class_='sharp-report__percents-container')

    for d in data:
        gaps = d.find('span')

        try:
            gap1 = gaps.get_text().replace("%","")
            p.append(gap1)
            #print gap1
        except Exception as e:
            print(("Unable to find gaps b/c: ", e))
            p.append(0)
       
    gap = 0
    try: 
        gap = int(p[0]) - int(p[1])
    except Exception as e:
        print(("Unable to find gaps b/c: ", e))
        gap = 0

    
    print(("rotation: ", matchup_rot, "gap: ", gap))

    buttons = row.findAll('button', class_='sharp-report__signal-button')
    # print len(buttons)
    # print buttons[2]["class"]
    btz = []
    for i in range(len(buttons)): 
        if 'css-1etta45' in (buttons[i]["class"]):
            btz.append(1)
        else:
            btz.append(0)

    cur.execute(query, (matchup_rot, gap, btz[1] - btz[0], btz[3] - btz[2], btz[5]-btz[4], btz[7] - btz[6], btz[9] - btz[8]))