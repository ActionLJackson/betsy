# -*- coding: utf-8 -*-
from bs4 import BeautifulSoup
import psycopg2
import sys

try:
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost'")
except Exception as e:
    print(("I am unable to connect to the database ", e))
conn.autocommit = True
cur = conn.cursor()

sport = sys.argv[1]

with open("selenium/action_side_" + sport + ".html") as fp:
        soup = BeautifulSoup(fp, "html.parser")

all_games = soup.find("table", {"class" : "table-layout__table"})


query = "INSERT into temp.rd as rd (rot, gap_a, type) VALUES(%s, %s, 1)"

for row in all_games.findAll('tr')[1:]:
    #matchup_link = row.find('a',class_='game-matchup-link')
    matchup_rot = row.select_one('span.pr-1.text-muted.fz-1').get_text()
    
    gaps = row.find('div', class_='text-success').select('span.d-block')
    try:
        gap1 = gaps[0].get_text().replace("+","").replace("%","")
        gap2 = gaps[1].get_text().replace("+","").replace("%","")
    except Exception as e:
        print(("Unable to find gaps b/c: ", e))
        
    # gap1 = row.find('div', class_='text-success').select_one('span.d-block').get_text().replace("+","").replace("%","")
    # gap2 = row.find('div', class_='text-success').select_one('span.d-block.mt-2').get_text().replace("+","").replace("%","")

    if gap1 == "":
        gap1 = 0
    if gap2 == "":
        gap2 = 0
    gap = (-int(gap1), int(gap2)) [gap1 < gap2]

    print(("rotation: ", matchup_rot, "gap: ", gap))
    cur.execute(query, (matchup_rot, gap))
