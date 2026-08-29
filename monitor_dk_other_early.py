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
from dk_splits_db import parse_vsin_section_date

#--- Configuration & DB Connection ---
try:
    conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
    conn.autocommit = True
    cur = conn.cursor()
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
    'SMU': 'Southern Methodist', 'BYU': 'Brigham Young', 'Albany NY': 'Albany', 'Ole Miss': 'Mississippi'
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

def parse_dkid(row):
    btn = row.find('button', class_='sp-act-history')
    if btn and btn.has_attr('data-gamecode'):
        return btn['data-gamecode']
    return "n/a"

def slack_channel_for_sport(sport_id):
    sport_upper = (sport_id or "").upper()
    if sport_upper in ("TEN", "TENNIS"):
        return "tennis"
    elif sport_upper in ("CFB", "NCAAF", "NCAAFB"):
        return "cfb"
    elif sport_upper in ("MLB", "BASEBALL"):
        return "mlb"
    elif sport_upper in ("NHL", "HOCKEY"):
        return "hockey"
    elif sport_upper in ("NFL", "FOOTBALL", "XFB", "UFL", "XFL") or sport_upper.startswith("XFB"):
        return "nfl"
    elif sport_upper in ("NBA", "BASKETBALL"):
        return "nba"
    elif sport_upper in ("WNBA", "WNB"):
        return "wnba"
    elif sport_upper in ("CBB", "NCAAB"):
        return "cbb"
    elif sport_upper in ("UFC", "MMA"):
        return "ufc"
    elif sport_upper in ("CBASE", "CBA"):
        return "cbase"
    elif sport_upper in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP"):
        return "world-cup"
    elif sport_upper in ("OLY", "OLYMPICS"):
        return "olympics"
    else:
        return "general"

# --- Main Logic ---

today_ = dt.datetime.now()
strdate = today_.strftime("%Y-%m-%d")   

# 1. Download and open the "picker" page
picker_filename = f"selenium/dk-{strdate}.other"
if print_all:
    call(["./test_dk_gz_cookie.py", "https://data.vsin.com/betting-splits/?source=DK&view=all", picker_filename])
else:
    yesterday_ = dt.datetime.now() - dt.timedelta(days=1)
    strdate = yesterday_.strftime("%Y-%m-%d")  
    picker_filename = f"selenium/dk-{strdate}.other"

if not os.path.exists(picker_filename + ".html.gz"):
    print("Picker file not found. Exiting.")
    sys.exit(1)

with gzip.open(picker_filename, "rb") as fp:
    picker_soup = BeautifulSoup(fp, "html.parser")

# 2. Extract links for Other Leagues and Tennis
leagues_to_process = []
labels = picker_soup.find_all(class_='sp-league-section-label')
for label_tag in labels:
    label_text = label_tag.get_text(strip=True)
    if label_text in ["Other Leagues", "Tennis"]:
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
query = "INSERT INTO sports.data (tickets_dk, tickets_dk_t, tickets_dk_ml, cash_dk, cash_dk_t, cash_dk_ml, dk_id, sport, date, away_team, home_team) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (date, away_team, home_team) DO UPDATE SET tickets_dk=EXCLUDED.tickets_dk, tickets_dk_t=EXCLUDED.tickets_dk_t, tickets_dk_ml=EXCLUDED.tickets_dk_ml, cash_dk=EXCLUDED.cash_dk, cash_dk_t=EXCLUDED.cash_dk_t, cash_dk_ml=EXCLUDED.cash_dk_ml, sport=EXCLUDED.sport RETURNING id"

for league_info in leagues_to_process:
    sport_name = league_info['sport']
    league_id = league_info['league']
    target_url = league_info['url']
    games = league_info['games']
    
    filename = f"selenium/dk-{strdate}.{sport_name}.{league_id} "
    print(f"\n--- Processing {sport_name} (ID: {league_id}) games: {games} ---\n")
    if print_all:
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
                    sport_id = header_th.text.split("-")[0].strip()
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
                        away_link = away_row.find('td', class_='sp-cell-team')
                        home_link = home_row.find('td', class_='sp-cell-team')
                        if not away_link or not home_link: continue
                            
                        away_team = away_link.text.strip()
                        home_team = home_link.text.strip()
                        
                        # Standardize team names
                        away_team = translate_team_name(away_team, TEAM_NAME_MAPPING)
                        home_team = translate_team_name(home_team, TEAM_NAME_MAPPING)

                        # Extraction
                        rl_badge = away_data[2].find('span', class_='sp-badge sp-badge-line')
                        spread_rl = rl_badge.text.strip() if rl_badge else "n/a"
                        tot_badge = away_data[5].find('span', class_='sp-badge sp-badge-line')
                        spread_t = tot_badge.text.strip() if tot_badge else "n/a"
                        ml_badge = away_data[8].find('span', class_='sp-badge sp-badge-line')
                        spread_ml = ml_badge.text.strip() if ml_badge else "n/a"
                        h_rl, t_rl = parse_perc(away_data[3].text), parse_perc(away_data[4].text)
                        h_tot, t_tot = parse_perc(away_data[6].text), parse_perc(away_data[7].text)
                        h_ml, t_ml = parse_perc(away_data[9].text), parse_perc(away_data[10].text)
                        dk_gap = t_rl - h_rl
                        dk_gap_t = t_tot - h_tot
                        dk_gap_ml = t_ml - h_ml

                        if print_all:
                            print(f"Game: {away_team} @ {home_team} | Date: {date_val.date()}")

                        try:
                            cur.execute(query, (t_rl, t_tot, t_ml, h_rl, h_tot, h_ml, gameid, sport_id[:3], date_val, away_team, home_team))
                        except Exception as e:
                            print(f"Error executing query: {e}")
                            continue

                        if cur.rowcount > 0:
                            print(f"DB Update Success: {gameid}")

                            pick_me = False
                            if date_val.strftime("%Y-%m-%d") == strdate:
                                print("date is today! ")
                                pick_me = True
                                msg = ""
                            

                            if (sport_id in ['TEN', 'UFC', 'CBASE']) and pick_me:
                                if abs(dk_gap)>=20 or abs(dk_gap_ml)>=20:
                                    if (dk_gap) <= 0 and dk_gap_ml <= 0:
                                        take_team = away_team
                                        vs_team = home_team
                                        try: 
                                            ival = int(float(spread_ml))
                                            spread_ml = f"{-ival:+d}" if ival != 0 else "0"
                                        except Exception:
                                            pass
                                        try:
                                            fval = float(spread_rl)
                                            spread_rl = f"{-fval:+g}" if fval != 0 else "0"
                                        except Exception:
                                            pass

                                    elif (dk_gap) >= 0 and dk_gap_ml >= 0:
                                        take_team = home_team
                                        vs_team = away_team

                                    instructions =  "Take " + take_team + " against " + vs_team 

                                    gap_text = ""
                                    combined = abs(dk_gap)+abs(dk_gap_ml)
                                    if combined>=40:    
                                        if abs(dk_gap)>=20:
                                            gap_text = " spread: " + str(spread_rl) + " *" + str(dk_gap) + "% dk_gap*, "
                                        elif(dk_gap>0):
                                            gap_text = " spread: " + str(spread_rl) + str(dk_gap) + "% dk_gap, "

                                        msg = msg + instructions + " " + gap_text + "\n"
                                            
                                        if abs(dk_gap_ml)>=20:
                                            gap_text = gap_text + " moneyline: " + str(spread_ml) + " *" + str(dk_gap_ml) + "% dk_gap_ml*, "
                                        else:
                                            gap_text = gap_text + " moneyline: " + str(spread_ml) + " " + str(dk_gap_ml) + "% dk_gap_ml, "

                                        msg = msg + instructions + " " + gap_text + "\n"
                                        
                                    if abs(dk_gap_t)>=30:
                                        if (dk_gap_t) < 0:
                                            instructions = "Take UNDER " + spread_t + " " + away_team + " against " + home_team
                                        else:
                                            instructions = "Take OVER "  + spread_t + " " + away_team + " against " + home_team
                                        
                                        gap_text = "*" + str(dk_gap_t) + "% dk_gap_t*"
                                        msg = msg + instructions + " " + gap_text + "\n"

                                    if (msg != ""):
                                        print("sending alert: ")
                                        if print_all:
                                            print(msg)
                                            call(["./post_slack.py", ":moneybag: " + msg, slack_channel_for_sport(sport_id)])
                        else:
                            print("No matching DB record.")

                    except Exception as e:
                        print(f"Error processing row pair: {e}")
                        continue