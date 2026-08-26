#!/usr/bin/env python3
"""
Importer for NFL Health Grades into PostgreSQL sports.health_grades.

Creates the table sports.health_grades with linkage to sports.data(id).
Matches (season, week, team) against NFL games in sports.data by date window and team name.
"""

import argparse
import csv
import datetime
import os
import re
import sys
import psycopg2
from dotenv import load_dotenv

load_dotenv()

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

TEAM_CODE_TO_NAMES = {
    'ARI': ['arizona cardinals', 'az cardinals', 'cardinals'],
    'ATL': ['atlanta falcons', 'atl falcons', 'falcons'],
    'BAL': ['baltimore ravens', 'bal ravens', 'ravens'],
    'BUF': ['buffalo bills', 'buf bills', 'bills'],
    'CAR': ['carolina panthers', 'car panthers', 'panthers'],
    'CHI': ['chicago bears', 'chi bears', 'bears'],
    'CIN': ['cincinnati bengals', 'cin bengals', 'bengals'],
    'CLE': ['cleveland browns', 'cle browns', 'browns'],
    'DAL': ['dallas cowboys', 'dal cowboys', 'cowboys'],
    'DEN': ['denver broncos', 'den broncos', 'broncos'],
    'DET': ['detroit lions', 'det lions', 'lions'],
    'GB':  ['green bay packers', 'gb packers', 'packers'],
    'HOU': ['houston texans', 'hou texans', 'texans'],
    'IND': ['indianapolis colts', 'ind colts', 'colts'],
    'JAX': ['jacksonville jaguars', 'jax jaguars', 'jaguars'],
    'KC':  ['kansas city chiefs', 'kc chiefs', 'chiefs'],
    'LAC': ['los angeles chargers', 'la chargers', 'lac chargers', 'chargers'],
    'LAR': ['los angeles rams', 'la rams', 'lar rams', 'rams'],
    'LV':  ['las vegas raiders', 'lv raiders', 'oakland raiders', 'raiders'],
    'MIA': ['miami dolphins', 'mia dolphins', 'dolphins'],
    'MIN': ['minnesota vikings', 'min vikings', 'vikings'],
    'NE':  ['new england patriots', 'ne patriots', 'patriots'],
    'NO':  ['new orleans saints', 'no saints', 'saints'],
    'NYG': ['new york giants', 'ny giants', 'nyg giants', 'giants'],
    'NYJ': ['new york jets', 'ny jets', 'nyj jets', 'jets'],
    'PHI': ['philadelphia eagles', 'phi eagles', 'eagles'],
    'PIT': ['pittsburgh steelers', 'pit steelers', 'steelers'],
    'SEA': ['seattle seahawks', 'sea seahawks', 'seahawks'],
    'SF':  ['san francisco 49ers', 'sf 49ers', '49ers', 'niners', 'forty niners'],
    'TB':  ['tampa bay buccaneers', 'tb buccaneers', 'bucs', 'buccaneers'],
    'TEN': ['tennessee titans', 'ten titans', 'titans'],
    'WAS': ['washington commanders', 'wash commanders', 'washington football', 'commanders', 'redskins']
}

NON_NFL_EXCLUDE = [
    'unc', 'wilmington', 'fgcu', 'gulf coast', 'st.', 'st louis', 'san jose st', 'fresno st',
    'diamondbacks', 'red sox', 'white sox', 'blue jays', 'astros', 'mariners', 'guardians',
    'twins', 'phillies', 'cubs', 'dodgers', 'pirates', 'royals', 'braves', 'marlins', 'athletics',
    'padres', 'brewers', 'rockies', 'nationals', 'rangers', 'orioles', 'yankees'
]

# Season Kickoff Tuesdays (Tuesday before Week 1 Thursday kickoff)
SEASON_KICKOFF_TUESDAYS = {
    2021: datetime.date(2021, 9, 7),
    2022: datetime.date(2022, 9, 6),
    2023: datetime.date(2023, 9, 5),
    2024: datetime.date(2024, 9, 3),
    2025: datetime.date(2025, 9, 2),
    2026: datetime.date(2026, 9, 8),
}


def ensure_health_grades_table(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sports.health_grades (
            id SERIAL PRIMARY KEY,
            sports_data_id INTEGER REFERENCES sports.data(id) ON DELETE SET NULL,
            season INTEGER NOT NULL,
            week INTEGER NOT NULL,
            team VARCHAR(10) NOT NULL,
            team_overall NUMERIC(5,2),
            offense NUMERIC(5,2),
            defense NUMERIC(5,2),
            run_offense NUMERIC(5,2),
            pass_catchers NUMERIC(5,2),
            pass_offense NUMERIC(5,2),
            oline_run NUMERIC(5,2),
            oline_pass NUMERIC(5,2),
            pass_defense NUMERIC(5,2),
            run_defense NUMERIC(5,2),
            dline_run NUMERIC(5,2),
            dline_pass NUMERIC(5,2),
            linebackers_run NUMERIC(5,2),
            linebackers_pass NUMERIC(5,2),
            secondary_pass NUMERIC(5,2),
            cornerbacks NUMERIC(5,2),
            created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
            modified_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
            CONSTRAINT uq_health_grades_season_week_team UNIQUE (season, week, team)
        );

        CREATE INDEX IF NOT EXISTS idx_health_grades_sports_data_id ON sports.health_grades (sports_data_id);
        CREATE INDEX IF NOT EXISTS idx_health_grades_season_week ON sports.health_grades (season, week);
        CREATE INDEX IF NOT EXISTS idx_health_grades_team ON sports.health_grades (team);
    """)


def get_week_date_window(season, week):
    kickoff_tue = SEASON_KICKOFF_TUESDAYS.get(season)
    if not kickoff_tue:
        kickoff_tue = datetime.date(season, 9, 1)
        while kickoff_tue.weekday() != 1:  # 1 = Tuesday
            kickoff_tue += datetime.timedelta(days=1)

    w_start = kickoff_tue + datetime.timedelta(days=(week - 1) * 7)
    w_end = w_start + datetime.timedelta(days=7)
    return w_start, w_end


def clean_team_name(s):
    if not s: return ''
    s = re.sub(r'^\s*\(\d+\)\s*', '', s)
    s = re.sub(r'\d+\s+vsin\s+picks.*', '', s, flags=re.IGNORECASE)
    s = re.sub(r'vsin\s+picks.*', '', s, flags=re.IGNORECASE)
    return s.strip().lower()


def team_matches(team_code, raw_name):
    if not raw_name:
        return False
    raw_clean = clean_team_name(raw_name)
    if any(ex in raw_clean for ex in NON_NFL_EXCLUDE):
        return False
    patterns = TEAM_CODE_TO_NAMES.get(team_code, [team_code.lower()])
    for p in patterns:
        if re.search(r'\b' + re.escape(p) + r'\b', raw_clean):
            return True
    return False


def find_matching_game(cur, season, week, team_code):
    w_start, w_end = get_week_date_window(season, week)
    
    cur.execute("""
        SELECT id, date, home_team, away_team
        FROM sports.data
        WHERE UPPER(sport) = 'NFL'
          AND date::date >= %s AND date::date < %s
        ORDER BY date ASC;
    """, (w_start, w_end))
    games = cur.fetchall()

    for gid, gdate, home, away in games:
        if team_matches(team_code, home) or team_matches(team_code, away):
            return gid

    return None


def to_float_or_none(val):
    if val is None or str(val).strip() == '':
        return None
    try:
        return float(val)
    except ValueError:
        return None


def import_csv_file(cur, filepath, dry_run=False):
    print(f"📖 Reading health grades from: {filepath}...")
    with open(filepath, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    print(f"   Found {len(rows)} records in file.")

    matched_cnt = 0
    unmatched_cnt = 0
    inserted_cnt = 0

    for idx, row in enumerate(rows, 1):
        season = int(row['season'])
        week = int(row['week'])
        team = row['team'].strip().upper()

        team_overall = to_float_or_none(row.get('team_overall'))
        offense = to_float_or_none(row.get('offense'))
        defense = to_float_or_none(row.get('defense'))
        run_offense = to_float_or_none(row.get('run_offense'))
        pass_catchers = to_float_or_none(row.get('pass_catchers'))
        pass_offense = to_float_or_none(row.get('pass_offense'))
        oline_run = to_float_or_none(row.get('oline_run'))
        oline_pass = to_float_or_none(row.get('oline_pass'))
        pass_defense = to_float_or_none(row.get('pass_defense'))
        run_defense = to_float_or_none(row.get('run_defense'))
        dline_run = to_float_or_none(row.get('dline_run'))
        dline_pass = to_float_or_none(row.get('dline_pass'))
        linebackers_run = to_float_or_none(row.get('linebackers_run'))
        linebackers_pass = to_float_or_none(row.get('linebackers_pass'))
        secondary_pass = to_float_or_none(row.get('secondary_pass'))
        cornerbacks = to_float_or_none(row.get('cornerbacks'))

        sports_data_id = find_matching_game(cur, season, week, team)
        if sports_data_id:
            matched_cnt += 1
        else:
            unmatched_cnt += 1

        if not dry_run:
            cur.execute("""
                INSERT INTO sports.health_grades (
                    sports_data_id, season, week, team,
                    team_overall, offense, defense,
                    run_offense, pass_catchers, pass_offense, oline_run, oline_pass,
                    pass_defense, run_defense, dline_run, dline_pass,
                    linebackers_run, linebackers_pass, secondary_pass, cornerbacks,
                    modified_at
                ) VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    NOW()
                )
                ON CONFLICT (season, week, team) DO UPDATE SET
                    sports_data_id = COALESCE(EXCLUDED.sports_data_id, sports.health_grades.sports_data_id),
                    team_overall = EXCLUDED.team_overall,
                    offense = EXCLUDED.offense,
                    defense = EXCLUDED.defense,
                    run_offense = EXCLUDED.run_offense,
                    pass_catchers = EXCLUDED.pass_catchers,
                    pass_offense = EXCLUDED.pass_offense,
                    oline_run = EXCLUDED.oline_run,
                    oline_pass = EXCLUDED.oline_pass,
                    pass_defense = EXCLUDED.pass_defense,
                    run_defense = EXCLUDED.run_defense,
                    dline_run = EXCLUDED.dline_run,
                    dline_pass = EXCLUDED.dline_pass,
                    linebackers_run = EXCLUDED.linebackers_run,
                    linebackers_pass = EXCLUDED.linebackers_pass,
                    secondary_pass = EXCLUDED.secondary_pass,
                    cornerbacks = EXCLUDED.cornerbacks,
                    modified_at = NOW();
            """, (
                sports_data_id, season, week, team,
                team_overall, offense, defense,
                run_offense, pass_catchers, pass_offense, oline_run, oline_pass,
                pass_defense, run_defense, dline_run, dline_pass,
                linebackers_run, linebackers_pass, secondary_pass, cornerbacks
            ))
            inserted_cnt += 1

    print(f"✅ Ingestion complete: Processed {len(rows)} records | Linked to sports.data: {matched_cnt} | Bye/Unmatched: {unmatched_cnt}")


def main():
    parser = argparse.ArgumentParser(description="Import NFL Health Grades into PostgreSQL.")
    parser.add_argument("csv_files", nargs="+", help="Path to one or more CSV files")
    parser.add_argument("--dry-run", action="store_true", help="Preview mode without committing DB changes")
    args = parser.parse_args()

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = False
    cur = conn.cursor()

    try:
        ensure_health_grades_table(cur)
        if not args.dry_run:
            conn.commit()

        for csv_p in args.csv_files:
            if os.path.exists(csv_p):
                import_csv_file(cur, csv_p, dry_run=args.dry_run)
            else:
                print(f"❌ File not found: {csv_p}")

        if not args.dry_run:
            conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"❌ Database error: {e}")
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
