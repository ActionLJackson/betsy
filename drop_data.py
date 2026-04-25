#!/usr/bin/env python3
import psycopg2
import sys

try:
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost'")
except Exception as e:
    print(("I am unable to connect to the database ", e))
conn.autocommit = True
cur = conn.cursor()

drop_query = "DELETE from temp.rd where 1=1"
cur.execute(drop_query)