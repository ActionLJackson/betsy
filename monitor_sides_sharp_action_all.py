# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
import psycopg2
import sys
import re

try:
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost'")
except Exception as e:
    print "I am unable to connect to the database ", e
conn.autocommit = True
cur = conn.cursor()

#sport = sys.argv[1]

with open("selenium/action_side.html") as fp:
        soup = BeautifulSoup(fp, "html.parser")

all_games = soup.find("table")


query = "INSERT into temp.rd as rd (rot, gap_a, sharp, bigmoney, prosystems, model, experts, type) VALUES(%s, %s, %s, %s, %s, %s, %s, 1)"

for row in all_games.findAll('tr')[1:]:
    #matchup_link = row.find('a',class_='game-matchup-link')
    try:
        matchup_rot = row.select_one('span.new-game-info__rot-number').get_text().strip()
    except Exception as e:
        print "Unable to find rotation number because: ", e
        continue
    #print matchup_rot
    p = []
    crt = 0
    stm = 0
    rlm = 0
    mny = 0
    
    # if crt > "1":
    #     print "match!"
    #third_column = row.findAll('td')[7].findAll('div')[0]['style']
    #print first_column, third_column
    data = row.findAll('div', class_='sharp-report__percents-container')

    for d in data:
        gaps = d.find('span')
        # d1 = gaps.select('div.d-block.mt-1')[0].get_text()
        # d2 = gaps.select('div.d-block.mt-1')[1].get_text()
        # for g in gaps:
        #     print g
            # print d1, " ", d2
        #data = gaps.find('span', class_='d-block')
        # for d in data:
        #     print d.get_text()
        try:
            gap1 = gaps.get_text().replace("%","")
            p.append(gap1)
            #print gap1
        except Exception as e:
            print "Unable to find gaps b/c: ", e
            p.append(0)
        # gap1 = row.find('div', class_='text-success').select_one('span.d-block').get_text().replace("+","").replace("%","")
        # gap2 = row.find('div', class_='text-success').select_one('span.d-block.mt-2').get_text().replace("+","").replace("%","")

    # if gap1 == "":
    #     gap1 = 0
    # if gap2 == "":
    #     gap2 = 0
    #gap = (-int(gap1), int(gap2)) [gap1 < gap2]
    gap = 0
    try: 
        gap = int(p[0]) - int(p[1])
    except Exception as e:
        print "Unable to find gaps b/c: ", e
        gap = 0
           
    print "rotation: ", matchup_rot, "gap: ", gap

    buttons = row.findAll('button', class_='sharp-report__signal-button')
    # print len(buttons)
    # print buttons[2]["class"]
    btz = []
    for i in range(len(buttons)): 
        if u'css-1etta45' in (buttons[i]["class"]):
            btz.append(1)
        else:
            btz.append(0)

    #crt1 = re.findall('opacity:(.*);', row.findAll('td')[6].findAll('div')[0]['style'])
    # crt2 = re.findall('opacity:(.*);', row.findAll('td')[6].findAll('div')[1]['style'])
    # print crt1, crt2
    # crt = -float(crt1[0]) + float(crt2[0])
    # print "crt:", round(crt),
    # stm1 = re.findall('opacity:(.*);', row.findAll('td')[7].findAll('div')[0]['style'])
    # stm2 = re.findall('opacity:(.*);', row.findAll('td')[7].findAll('div')[1]['style'])
    # stm = -float(stm1[0]) + float(stm2[0])
    # print "stm:", round(stm),
    # rlm1 = re.findall('opacity:(.*);', row.findAll('td')[8].findAll('div')[0]['style'])
    # rlm2 = re.findall('opacity:(.*);', row.findAll('td')[8].findAll('div')[1]['style'])
    # rlm = -float(rlm1[0]) + float(rlm2[0])
    # print "rlm:", round(rlm),
    # mny1 = re.findall('opacity:(.*);', row.findAll('td')[9].findAll('div')[0]['style'])
    # mny2 = re.findall('opacity:(.*);', row.findAll('td')[9].findAll('div')[1]['style'])
    # mny = -float(mny1[0]) + float(mny2[0])
    # print "mny:", round(mny)
    cur.execute(query, (matchup_rot, gap, btz[1] - btz[0], btz[3] - btz[2], btz[5]-btz[4], btz[7] - btz[6], btz[9] - btz[8]))
