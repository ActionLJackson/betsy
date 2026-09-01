#!/usr/bin/env python3
"""
importers/match_cfb_missing_splits.py

Fast Second-Pass Matcher:
Finds matching DK and Circa splits from local selenium/ and ~/tmp/selenium.tar.gz
for all CFB games in sports.data that currently lack DK or Circa data.
"""

import datetime as dt
import gzip
import os
import re
import sys
import tarfile
from pathlib import Path
import psycopg2
from bs4 import BeautifulSoup
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))

from cfb_team_map import CFB_CUSTOM_MAP
from importers.import_cfb_selenium_tar import (
    cfb_teams_match, normalize_cfb_team_text, parse_cfb_dk_content, parse_cfb_circa_content
)

load_dotenv()
DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"


def run_cfb_second_pass_matcher():
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    # Find games missing DK or Circa
    cur.execute("""
        SELECT id, date, home_team, away_team, dk_id, tickets_dk, tickets_circa, pk_id
        FROM sports.data
        WHERE sport = 'CFB' AND date >= '2023-08-01'
        ORDER BY date ASC;
    """)
    all_games = cur.fetchall()

    missing_dk = [g for g in all_games if g[5] is None]
    missing_circa = [g for g in all_games if g[6] is None]

    print(f"📊 CFB Games in DB: {len(all_games)} | Missing DK: {len(missing_dk)} | Missing Circa: {len(missing_circa)}")

    # 1. Scan local selenium/ files
    selenium_dir = REPO_DIR / "selenium"
    local_files = [f for f in os.listdir(selenium_dir) if (f.endswith('.html.gz') or f.endswith('.html')) and not f.startswith('.')]

    dk_found = 0
    circa_found = 0

    print(f"📂 Scanning {len(local_files)} files in local selenium/ directory...")
    for f in local_files:
        fp = selenium_dir / f
        try:
            with open(fp, 'rb') as fp_obj:
                content = fp_obj.read()
        except Exception:
            continue

        m_date = re.search(r'(\d{4}-\d{2}-\d{2})', f) or re.search(r'(\d{8})', f)
        file_date = None
        if m_date:
            try:
                d_str = m_date.group(1)
                file_date = dt.datetime.strptime(d_str, "%Y-%m-%d" if '-' in d_str else "%Y%m%d")
            except Exception:
                pass

        # Check DK
        if 'circa' not in f.lower() and ('cfb' in f.lower() or 'ncaaf' in f.lower() or '.all.' in f.lower() or '.picks.' in f.lower() or 'CFB' in f):
            for rec in parse_cfb_dk_content(content, file_date=file_date):
                gdate = rec.get('game_date')
                away = rec.get('away_team')
                home = rec.get('home_team')
                if not gdate or not away or not home:
                    continue

                for gid, db_date, db_home, db_away, db_dk, db_tdk, db_tcirca, db_pk in missing_dk:
                    if db_date and abs((db_date.date() - gdate.date()).days) <= 1:
                        if cfb_teams_match(db_home, home) and cfb_teams_match(db_away, away):
                            cur.execute("""
                                UPDATE sports.data
                                SET tickets_dk = COALESCE(tickets_dk, %(tickets_spread)s),
                                    cash_dk = COALESCE(cash_dk, %(cash_spread)s),
                                    tickets_dk_t = COALESCE(tickets_dk_t, %(tickets_total)s),
                                    cash_dk_t = COALESCE(cash_dk_t, %(cash_total)s),
                                    tickets_dk_ml = COALESCE(tickets_dk_ml, %(tickets_moneyline)s),
                                    cash_dk_ml = COALESCE(cash_dk_ml, %(cash_moneyline)s),
                                    line_spread_dk = COALESCE(line_spread_dk, %(line_spread)s),
                                    line_total_dk = COALESCE(line_total_dk, %(line_total)s),
                                    line_moneyline_dk = COALESCE(line_moneyline_dk, %(line_moneyline)s),
                                    dk_id = COALESCE(dk_id, %(dk_id)s)
                                WHERE id = %(gid)s;
                            """, {**rec, 'gid': gid})
                            dk_found += 1
                            break

        # Check Circa
        if 'circa' in f.lower() or 'circa' in f:
            for rec in parse_cfb_circa_content(content, file_date=file_date):
                gdate = rec.get('game_date')
                away = rec.get('away_team')
                home = rec.get('home_team')
                if not gdate or not away or not home:
                    continue

                for gid, db_date, db_home, db_away, db_dk, db_tdk, db_tcirca, db_pk in missing_circa:
                    if db_date and abs((db_date.date() - gdate.date()).days) <= 1:
                        if cfb_teams_match(db_home, home) and cfb_teams_match(db_away, away):
                            cur.execute("""
                                UPDATE sports.data
                                SET tickets_circa = COALESCE(tickets_circa, %(tickets_spread)s),
                                    cash_circa = COALESCE(cash_circa, %(cash_spread)s),
                                    tickets_circa_t = COALESCE(tickets_circa_t, %(tickets_total)s),
                                    cash_circa_t = COALESCE(cash_circa_t, %(cash_total)s),
                                    tickets_circa_ml = COALESCE(tickets_circa_ml, %(tickets_moneyline)s),
                                    cash_circa_ml = COALESCE(cash_circa_ml, %(cash_moneyline)s),
                                    dk_id = COALESCE(dk_id, %(dk_id)s)
                                WHERE id = %(gid)s;
                            """, {**rec, 'gid': gid})
                            circa_found += 1
                            break

    print(f"✅ Local selenium scan matched: {dk_found} missing DK splits, {circa_found} missing Circa splits.")


if __name__ == "__main__":
    run_cfb_second_pass_matcher()
