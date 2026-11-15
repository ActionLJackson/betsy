#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import re
import gzip
import sys
import datetime as dt
import psycopg2
from bs4 import BeautifulSoup
from subprocess import call

from dk_splits_db import ensure_dk_line_columns, parse_vsin_section_date, upsert_dk_game

#--- Configuration & DB Connection ---
try:
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
    conn.autocommit = True
    cur = conn.cursor()
    ensure_dk_line_columns(cur)
except Exception as e:
    print(f"I am unable to connect to the database: {e}")
    sys.exit(1)

try:
    print_all = bool(len(sys.argv) > 1 and sys.argv[1] == "print")
except:
    print_all = False

# --- Helper Data & Functions ---

TEAM_NAME_MAPPING = {
    'Ball ST': 'Ball State', 'Ohio ST': 'Ohio State', 'Mississippi ST': 'Mississippi State',
    'Kent ST': 'Kent State', 'Penn ST': 'Penn State', 'Florida ST': 'Florida State',
    'Iowa ST': 'Iowa State', 'Illinois ST': 'Illinois State', 'SE Missouri ST': 'Southeast Missouri State',
    'Arkansas ST': 'Arkansas State', 'Kansas ST': 'Kansas State', 'Morgan ST': 'Morgan State',
    'Nicholls ST': 'Nicholls State', 'Utah ST': 'Utah State', 'Missouri ST': 'Missouri State',
    'Georgia ST': 'Georgia State', 'Texas ST': 'Texas State', 'Fresno ST': 'Fresno State',
    'Oregon ST': 'Oregon State', 'Colorado ST': 'Colorado State', 'Washington ST': 'Washington State',
    'Arizona ST': 'Arizona State', 'Portland ST': 'Portland State', 'New Mexico ST': 'New Mexico State',
    'Weber ST': 'Weber State', 'Montana ST': 'Montana State', 'C Conn ST': 'Central Connecticut State',
    'Southern Miss': 'Southern Mississippi', 'UConn': 'Connecticut', 'UMass': 'Massachusetts',
    'UTSA': 'UT San Antonio', 'LIU': 'Long Island University', 'SE Louisiana': 'Southeastern Louisiana',
    'UTEP': 'UT El Paso', 'LSU': 'Louisiana State', 'USC': 'Southern California',
    'SMU': 'Southern Methodist', 'BYU': 'Brigham Young', 'Albany NY': 'Albany', 'Ole Miss': 'Mississippi',
    'BIA MESQUITA': 'Beatriz Mesquita', 'ALATENGHEILI': 'Heili Alateng', 'CHARLES RADTKE': 'Charlie Radtke'
}

def translate_team_name(name, mapping):
    return mapping.get(name, name)

def translate_team_name_to_code(team_name):
    teams = {
        "Atlanta Braves": "ATL", "Arizona Diamondbacks": "ARI", "Chicago Cubs": "CHC",
        "Cincinnati Reds": "CIN", "San Francisco Giants": "SFO", "Houston Astros": "HOU",
        "St Louis Cardinals": "STL", "Colorado Rockies": "COL", "Kansas City Royals": "KAN",
        "Los Angeles Angels": "LAA", "Los Angeles Dodgers": "LAD", "Miami Marlins": "MIA",
        "Detroit Tigers": "DET", "New York Yankees": "NYY", "Athletics": "OAK",
        "Tampa Bay Rays": "TAM", "Pittsburgh Pirates": "PIT", "Minnesota Twins": "MIN",
        "Toronto Blue Jays": "TOR", "Philadelphia Phillies": "PHI", "Washington Nationals": "WAS",
        "Chicago White Sox": "CWS", "Cleveland Guardians": "CLE", "San Diego Padres": "SDG",
        "Texas Rangers": "TEX", "Boston Red Sox": "BOS", "New York Mets": "NYM",
        "Milwaukee Brewers": "MIL", "Baltimore Orioles": "BAL", "Seattle Mariners": "SEA"
    }
    for team, team_code in list(teams.items()):
        if team_name.lower() in team.lower():
            return team_code
    print(f"no conversion found for {team_name}")
    return team_name

def parse_perc(text):
    text = re.sub(r'[▲▼]', '', text).strip()
    match = re.search(r'(\d+)%', text)
    try:
        return int(match.group(1))
    except:
        return -1


def parse_line(text):
    cleaned = text.replace('\u2212', '-').replace(',', '').strip().upper()
    if cleaned in {'', '-', 'N/A'}:
        return None
    if cleaned in {'PK', 'PICK', 'PICKEM', "PICK'EM", 'EVEN'}:
        return 0.0
    match = re.search(r'[+-]?\d+(?:\.\d+)?', cleaned)
    return float(match.group(0)) if match else None

def parse_dkid(row):
    btn = row.find('button', class_='sp-act-history')
    if btn and btn.has_attr('data-gamecode'):
        return btn['data-gamecode']
    return "n/a"

# --- Main Logic ---

today_ = dt.datetime.now()
strdate = today_.strftime("%Y-%m-%d")   

# 1. Download and open the "picker" page
picker_filename = f"selenium/circa-{strdate}.other"
if print_all:
    call(["./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=CIRCA&view=all", picker_filename])

if not os.path.exists(picker_filename + ".html.gz"):
    print("Picker file not found. Exiting.")
    sys.exit(1)

with gzip.open(picker_filename + ".html.gz", "rb") as fp:
    picker_soup = BeautifulSoup(fp, "html.parser")

# 2. Extract links for Other Leagues and Tennis
leagues_to_process = []
labels = picker_soup.find_all(class_='sp-league-section-label')
for label_tag in labels:
    label_text = label_tag.get_text(strip=True)
    if label_text in ["Other Leagues", "Soccer", "Tennis"]:
        picker_div = label_tag.find_next_sibling(class_='sp-league-picker')
        if picker_div:
            for card in picker_div.find_all('a', class_='sp-league-card'):
                href = card.get('href', '')
                sport_match = re.search(r'sport=([^&]+)', href)
                league_match = re.search(r'league=([^&]+)', href)
                if sport_match and league_match:
                    count_div = card.find(class_='sp-league-count')
                    games = 0
                    if count_div:
                        try:
                            games = int(re.sub(r'[^\d+]', '', count_div.get_text(strip=True)))
                        except Exception:
                            pass

                    leagues_to_process.append({
                        'sport': sport_match.group(1),
                        'league': league_match.group(1),
                        'url': "https://data.vsin.com/betting-splits/" + href,
                        'games': games
                    })

leagues_to_process.sort(key=lambda x: x['games'], reverse=True)


# 3. Iterate through leagues
for league_info in leagues_to_process:
    sport_name = league_info['sport']
    league_id = league_info['league']
    if (sport_name or '').upper() in ('BOX', 'BOXING', 'CBASE') or (league_id or '').upper() in ('BOX', 'BOXING', 'CBASE'):
        print(f"Skipping excluded sport: {sport_name} (ID: {league_id})")
        continue

    target_url = league_info['url']
    games = league_info['games']
    if games == 0:
        continue
    
    filename = f"selenium/dk-{strdate}.{sport_name}.{league_id}"
    
    if print_all:
        print(f"\n--- Processing {sport_name} (ID: {league_id}) (Games: {games} --\n")
        call(["./test_dk_gz_cookie.py", target_url, filename])
        
    if not os.path.exists(filename + ".html.gz"):
        print(("cant find file", filename + ".html.gz"))
        continue

    with gzip.open(filename + ".html.gz", "rb") as fp:
        soup = BeautifulSoup(fp, "html.parser")

    for container in soup.find_all(class_='sp-table-wrap'):
        table = container.find('table', class_='sp-table')
        if not table: continue
            
        for thead in table.find_all('thead'):
            tbody = thead.find_next_sibling('tbody')
            if not tbody: continue
            header_th = thead.find('th')
            if not header_th: continue
            
            try:
                sport_id = sport_name
                date_val = parse_vsin_section_date(header_th)
            except Exception as e:
                print(f"Date parsing error: {e}")
                date_val = dt.datetime.now()

            all_rows = tbody.find_all('tr', class_='sp-row')
            for i in range(0, len(all_rows), 2):
                try:
                    away_row = all_rows[i]
                    home_row = all_rows[i+1]
                    away_data = away_row.find_all('td')
                    if len(away_data) < 11: continue

                    gameid = parse_dkid(away_row)
                    if gameid == "n/a":
                        gameid = None
                    away_link = away_row.find('td', class_='sp-cell-team')
                    home_link = home_row.find('td', class_='sp-cell-team')
                    if not away_link or not home_link: continue
                        
                    away_team = away_link.text.strip()
                    home_team = home_link.text.strip()
                    
                    away_team = translate_team_name(away_team, TEAM_NAME_MAPPING)
                    home_team = translate_team_name(home_team, TEAM_NAME_MAPPING)

                    # Extraction
                    h_rl, t_rl = parse_perc(away_data[3].text), parse_perc(away_data[4].text)
                    h_tot, t_tot = parse_perc(away_data[6].text), parse_perc(away_data[7].text)
                    h_ml, t_ml = parse_perc(away_data[9].text), parse_perc(away_data[10].text)
                    line_spread = parse_line(away_data[2].text)
                    line_total = parse_line(away_data[5].text)
                    line_moneyline = parse_line(away_data[8].text)

                    if print_all:
                        print(f"Game: {away_team} @ {home_team} | Date: {date_val.date()}")

                    is_mma = (sport_id or sport_name or "").upper() in ("MMA", "UFC")
                    if is_mma:
                        query = """
                        UPDATE sports.data
                        SET tickets_circa = %s,
                            tickets_circa_t = %s,
                            tickets_circa_ml = %s,
                            cash_circa = %s,
                            cash_circa_t = %s,
                            cash_circa_ml = %s
                        WHERE id = (
                            SELECT id
                            FROM sports.data
                            WHERE date::date = %s::date
                              AND sport IN ('UFC', 'MMA')
                              AND LOWER(TRIM(away_team)) = LOWER(TRIM(%s))
                              AND LOWER(TRIM(home_team)) = LOWER(TRIM(%s))
                            ORDER BY
                              CASE WHEN sport = 'UFC' THEN 0 ELSE 1 END,
                              CASE WHEN dk_id IS NOT NULL AND dk_id LIKE 'UFC%%' THEN 0 ELSE 1 END,
                              id ASC
                            LIMIT 1
                        )
                        RETURNING id;
                        """
                        cur.execute(query, (t_rl, t_tot, t_ml, h_rl, h_tot, h_ml, date_val.date(), away_team, home_team))
                        res = cur.fetchone()
                        if not res:
                            # Try reversed matchup (home/away inverted)
                            rev_t_ml = (100 - t_ml) if 0 <= t_ml <= 100 else t_ml
                            rev_h_ml = (100 - h_ml) if 0 <= h_ml <= 100 else h_ml
                            rev_t_rl = (100 - t_rl) if 0 <= t_rl <= 100 else t_rl
                            rev_h_rl = (100 - h_rl) if 0 <= h_rl <= 100 else h_rl
                            cur.execute(query, (rev_t_rl, t_tot, rev_t_ml, rev_h_rl, h_tot, rev_h_ml, date_val.date(), home_team, away_team))
                            res = cur.fetchone()
                    else:
                        query = """
                        UPDATE sports.data
                        SET tickets_circa = %s,
                            tickets_circa_t = %s,
                            tickets_circa_ml = %s,
                            cash_circa = %s,
                            cash_circa_t = %s,
                            cash_circa_ml = %s
                        WHERE id = (
                            SELECT id
                            FROM sports.data
                            WHERE (
                                (%s IS NOT NULL AND dk_id = %s)
                                OR (
                                    date::date = %s::date
                                    AND LEFT(sport, 3) = LEFT(%s, 3)
                                    AND LOWER(TRIM(away_team)) = LOWER(TRIM(%s))
                                    AND LOWER(TRIM(home_team)) = LOWER(TRIM(%s))
                                )
                            )
                            ORDER BY
                              CASE WHEN %s IS NOT NULL AND dk_id = %s THEN 0 ELSE 1 END,
                              id ASC
                            LIMIT 1
                        )
                        RETURNING id;
                        """
                        cur.execute(query, (
                            t_rl, t_tot, t_ml, h_rl, h_tot, h_ml,
                            gameid, gameid,
                            date_val.date(), sport_id, away_team, home_team,
                            gameid, gameid
                        ))
                        res = cur.fetchone()

                    if res:
                        print(f"DB update success: {away_team} @ {home_team} (row {res[0]})")
                    elif print_all:
                        print(f"DB update not found: {away_team} @ {home_team} | Date: {date_val.date()}")

                except Exception as e:
                    print(f"Error processing row pair: {e}")
                    continue
