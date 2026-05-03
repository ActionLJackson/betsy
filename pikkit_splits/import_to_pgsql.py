import csv
import psycopg2
import argparse

def translate_team_name_to_code(team_name):
    teams = {
        "New York Yankees": "NYY",
        "Tampa Bay Rays": "TAM",
        "Pittsburgh Pirates": "PIT",
        "San Francisco Giants": "SFO",
        "Washington Nationals": "WAS",
        "Atlanta Braves": "ATL",
        "Philadelphia Phillies": "PHI",
        "Kansas City Royals": "KAN",
        "Detroit Tigers": "DET",
        "Boston Red Sox": "BOS",
        "Milwaukee Brewers": "MIL",
        "Miami Marlins": "MIA",
        "Cincinnati Reds": "CIN",
        "Minnesota Twins": "MIN",
        "St. Louis Cardinals": "STL",
        "Houston Astros": "HOU",
        "Los Angeles Dodgers": "LAD",
        "Colorado Rockies": "COL",
        "Chicago Cubs": "CUB",
        "New York Mets": "NYM",
        "Baltimore Orioles": "BAL",
        "Toronto Blue Jays": "TOR",
        "Arizona Diamondbacks": "ARI",
        "Chicago White Sox": "CWS",
        "Athletics": "OAK",
        "San Diego Padres": "SDG",
        "Los Angeles Angels": "LAA",
        "Texas Rangers": "TEX",
        "Seattle Mariners": "SEA",
        "Cleveland Guardians": "CLE"
    }
    matching_teams = [team_code for team, team_code in list(teams.items()) if team_name.lower() in team.lower()]
    if matching_teams:
        return matching_teams[0]
    else:
        print("no conversion found")
        return team_name

def parse_perc(val):
    try:
        return int(round(float(val) * 100))
    except:
        return 0

def main():
    parser = argparse.ArgumentParser(description="Import Pikkit CSV to PostgreSQL")
    parser.add_argument("--sport", required=True, help="Sport abbreviation (e.g. mlb, nba, nhl)")
    args = parser.parse_args()
    try:
        conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
        conn.autocommit = True
        cur = conn.cursor()
    except Exception as e:
        print("I am unable to connect to the database:", e)
        return

    # Update this path if running from a different directory
    csv_file = f"pikkit_{args.sport.lower()}.csv"
    
    query = """
        UPDATE sports.data 
        SET tickets_pk=%s, tickets_pk_t=%s, tickets_pk_ml=%s, 
            cash_pk=%s, cash_pk_t=%s, cash_pk_ml=%s, pk_id=%s,
            total_wagered_pk=%s, num_bets_pk=%s,
            lm_total_change_pk=%s, lm_spread_change_pk=%s, lm_ml_change_pk=%s,
            close_spread_pk=%s, close_total_pk=%s, close_ml_pk=%s
        WHERE left(sport,3)=%s 
          AND date::date = %s::date 
          AND (away_team = %s OR home_team = %s) 
        RETURNING id
    """

    processed = 0
    updated = 0

    try:
        with open(csv_file, 'r') as f:
            reader = csv.reader(f)
            for row in reader:
                if not row or len(row) < 23:
                    continue
                
                # Skip header if present
                if row[0] == 'event_id':
                    continue
                
                # Based on the latest CSV format from pikkit_decrypt.py
                event_id = row[0]
                date = row[1]
                # row[2] is sport/league_name
                home_team_raw = row[3]
                away_team_raw = row[4]
                
                home_team = translate_team_name_to_code(home_team_raw)
                away_team = translate_team_name_to_code(away_team_raw)
                
                try:
                    close_spread_pk = float(row[7])
                except ValueError:
                    close_spread_pk = 0.0
                    
                try:
                    close_total_pk = float(row[8])
                except ValueError:
                    close_total_pk = 0.0

                try:
                    close_ml_pk = float(row[9]) if row[9] else None
                except (ValueError, IndexError):
                    close_ml_pk = None
                
                # Extract % fields (multiplying by 100 to store as int, matching DK style)
                tickets_pk_ml = parse_perc(row[13]) # home_bet_pct
                cash_pk_ml = parse_perc(row[14])    # home_handle_pct
                
                tickets_pk = parse_perc(row[17])    # home_spread_bet_pct
                cash_pk = parse_perc(row[18])       # home_spread_handle_pct
                
                tickets_pk_t = parse_perc(row[21])  # over_total_bet_pct
                cash_pk_t = parse_perc(row[22])     # over_total_handle_pct
                
                try:
                    total_wagered_pk = float(row[9])
                except ValueError:
                    total_wagered_pk = 0.0

                try:
                    num_bets_pk = int(row[10])
                except ValueError:
                    num_bets_pk = 0

                try:
                    lm_total_change_pk = parse_perc(row[23])
                except ValueError:
                    lm_total_change_pk = 0.0

                try:
                    lm_spread_change_pk = parse_perc(row[24])
                except ValueError:
                    lm_spread_change_pk = 0.0

                try:
                    lm_ml_change_pk = parse_perc(row[25])
                except ValueError:
                    lm_ml_change_pk = 0.0

               
                processed += 1

                try:
                    cur.execute(query, (
                        tickets_pk, tickets_pk_t, tickets_pk_ml,
                        cash_pk, cash_pk_t, cash_pk_ml, event_id,
                        total_wagered_pk, num_bets_pk, 
                        lm_total_change_pk, lm_spread_change_pk, lm_ml_change_pk,
                        close_spread_pk, close_total_pk, close_ml_pk,
                        args.sport.upper()[:3],
                        date, away_team, home_team
                    ))
                    if cur.rowcount > 0:
                        res = cur.fetchone()
                        print(f"Updated DB ID {res[0]} for {away_team} @ {home_team} on {date}")
                        updated += 1
                    else:
                        print(f"No match for {away_team} @ {home_team} on {date}")
                except Exception as e:
                    print(f"Error updating {away_team} @ {home_team}: {e}")
    except FileNotFoundError:
        print(f"CSV file not found at {csv_file}")
        
    print(f"\\nFinished processing. Updated {updated} out of {processed} rows.")

if __name__ == "__main__":
    main()