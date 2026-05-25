import csv
import psycopg2
import argparse
import os
from thefuzz import fuzz

TEAM_MAPPINGS = {
    "MLB": {
        "BAL": ["baltimore", "orioles", "bal"],
        "TAM": ["tampa", "rays", "tb", "tam"],
        "PIT": ["pittsburgh", "pirates", "pit"],
        "SFO": ["san francisco", "giants", "sf", "sfo"],
        "WAS": ["washington", "nationals", "was"],
        "ATL": ["atlanta", "braves", "atl"],
        "PHI": ["philadelphia", "phillies", "phi"],
        "KAN": ["kansas", "royals", "kc", "kan"],
        "DET": ["detroit", "tigers", "det"],
        "BOS": ["boston", "red sox", "bos"],
        "MIL": ["milwaukee", "brewers", "mil"],
        "MIA": ["miami", "marlins", "mia"],
        "CIN": ["cincinnati", "reds", "cin"],
        "MIN": ["minnesota", "twins", "min"],
        "STL": ["st. louis", "st louis", "cardinals", "stl"],
        "HOU": ["houston", "astros", "hou"],
        "LAD": ["los angeles dodgers", "dodgers", "la dodgers", "lad"],
        "COL": ["colorado", "rockies", "col"],
        "CUB": ["chicago cubs", "cubs", "cub", "chc"],
        "NYM": ["new york mets", "mets", "nym"],
        "NYY": ["new york yankees", "yankees", "nyy", "ny yankees"],
        "TOR": ["toronto", "blue jays", "tor"],
        "ARI": ["arizona", "diamondbacks", "ari"],
        "CWS": ["chicago white sox", "white sox", "cws", "chw"],
        "OAK": ["oakland", "athletics", "oak", "as"],
        "SDG": ["san diego", "padres", "sdg", "sd"],
        "LAA": ["los angeles angels", "angels", "la angels", "laa"],
        "TEX": ["texas", "rangers", "tex"],
        "SEA": ["seattle", "mariners", "sea"],
        "CLE": ["cleveland", "guardians", "cle"]
    },
    "NBA": {
        "NYK": ["new york knicks", "knicks", "ny knicks", "nyk"],
        "CLE": ["cleveland", "cavaliers", "cavs", "cle"],
        "BOS": ["boston", "celtics", "bos"],
        "PHI": ["philadelphia", "76ers", "sixers", "phi"],
        "MIA": ["miami", "heat", "mia"],
        "MIL": ["milwaukee", "bucks", "mil"],
        "LAL": ["los angeles lakers", "lakers", "la lakers", "lal"],
        "LAC": ["los angeles clippers", "clippers", "la clippers", "lac"],
        "GSW": ["golden state", "warriors", "gsw", "gs"],
        "PHX": ["phoenix", "suns", "phx"],
        "SAC": ["sacramento", "kings", "sac"],
        "DEN": ["denver", "nuggets", "den"],
        "MIN": ["minnesota", "timberwolves", "t-wolves", "min"],
        "OKC": ["oklahoma", "thunder", "okc"],
        "POR": ["portland", "trail blazers", "blazers", "por"],
        "UTA": ["utah", "jazz", "uta"],
        "DAL": ["dallas", "mavericks", "mavs", "dal"],
        "MEM": ["memphis", "grizzlies", "mem"],
        "NOP": ["new orleans", "pelicans", "nop"],
        "HOU": ["houston", "rockets", "hou"],
        "SAS": ["san antonio", "spurs", "sas"],
        "CHI": ["chicago", "bulls", "chi"],
        "DET": ["detroit", "pistons", "det"],
        "IND": ["indiana", "pacers", "ind"],
        "TOR": ["toronto", "raptors", "tor"],
        "ATL": ["atlanta", "hawks", "atl"],
        "CHA": ["charlotte", "hornets", "cha"],
        "ORL": ["orlando", "magic", "orl"],
        "WAS": ["wizards", "washington", "was"],
        "BKN": ["brooklyn", "nets", "bkn"]
    },
    "NHL": {
        "BOS": ["boston", "bruins", "bos"],
        "BUF": ["buffalo", "sabres", "buf"],
        "DET": ["detroit", "red wings", "redwings", "det"],
        "FLA": ["florida", "panthers", "fla"],
        "MTL": ["montreal", "canadiens", "habs", "mtl"],
        "OTT": ["ottawa", "senators", "sens", "ott"],
        "TAM": ["tampa", "lightning", "tb", "tam"],
        "TOR": ["toronto", "maple leafs", "leafs", "tor"],
        "CAR": ["carolina", "hurricanes", "canes", "car"],
        "CBJ": ["columbus", "blue jackets", "jackets", "cbj"],
        "NJD": ["new jersey", "devils", "njd", "nj"],
        "NYI": ["new york islanders", "islanders", "nyi"],
        "NYR": ["new york rangers", "rangers", "nyr"],
        "PHI": ["philadelphia", "flyers", "phi"],
        "PIT": ["pittsburgh", "penguins", "pens", "pit"],
        "WAS": ["washington", "capitals", "caps", "was"],
        "CHI": ["chicago", "blackhawks", "hawks", "chi"],
        "COL": ["colorado", "avalanche", "avs", "col"],
        "DAL": ["dallas", "stars", "dal"],
        "MIN": ["minnesota", "wild", "min"],
        "NSH": ["nashville", "predators", "preds", "nsh"],
        "STL": ["st. louis", "st louis", "blues", "stl"],
        "WPG": ["winnipeg", "jets", "wpg"],
        "ANA": ["anaheim", "ducks", "ana"],
        "CGY": ["calgary", "flames", "cgy"],
        "EDM": ["edmonton", "oilers", "edm"],
        "LAK": ["los angeles kings", "kings", "la kings", "lak", "la"],
        "SJS": ["san jose", "sharks", "sjs"],
        "SEA": ["seattle", "kraken", "sea"],
        "VAN": ["vancouver", "canucks", "van"],
        "VEG": ["vegas", "golden knights", "knights", "veg", "vgk"],
        "ARI": ["arizona", "coyotes", "ari"]
    },
    "NFL": {
        "ARI": ["arizona", "cardinals", "ari"],
        "ATL": ["atlanta", "falcons", "atl"],
        "BAL": ["baltimore", "ravens", "bal"],
        "BUF": ["buffalo", "bills", "buf"],
        "CAR": ["carolina", "panthers", "car"],
        "CHI": ["chicago", "bears", "chi"],
        "CIN": ["cincinnati", "bengals", "cin"],
        "CLE": ["cleveland", "browns", "cle"],
        "DAL": ["dallas", "cowboys", "dal"],
        "DEN": ["denver", "broncos", "den"],
        "DET": ["detroit", "lions", "det"],
        "GB": ["green bay", "packers", "gb"],
        "HOU": ["houston", "texans", "hou"],
        "IND": ["indiana", "colts", "ind"],
        "JAC": ["jacksonville", "jaguars", "jax", "jac"],
        "KC": ["kansas", "chiefs", "kc"],
        "LV": ["vegas", "raiders", "lv"],
        "LAC": ["chargers", "lac"],
        "LAR": ["rams", "lar", "la"],
        "MIA": ["miami", "dolphins", "mia"],
        "MIN": ["minnesota", "vikings", "min"],
        "NE": ["england", "patriots", "ne"],
        "NO": ["orleans", "saints", "no"],
        "NYG": ["giants", "nyg"],
        "NYJ": ["jets", "nyj"],
        "PHI": ["philadelphia", "eagles", "phi"],
        "PIT": ["pittsburgh", "steelers", "pit"],
        "SF": ["francisco", "49ers", "sf"],
        "SEA": ["seattle", "seahawks", "sea"],
        "TB": ["tampa", "buccaneers", "tb"],
        "TEN": ["tennessee", "titans", "ten"],
        "WAS": ["washington", "commanders", "was"]
    }
}

def match_team(raw_name, candidate_teams, sport):
    if not raw_name or not candidate_teams:
        return raw_name
        
    raw_name_lower = raw_name.lower().strip()
    
    # 1. If the sport is defined in TEAM_MAPPINGS, match using aliases
    sport_mapping = TEAM_MAPPINGS.get(sport.upper())
    if sport_mapping:
        best_code = None
        best_score = -1
        for code in candidate_teams:
            aliases = sport_mapping.get(code.upper(), [code.lower()])
            for alias in aliases:
                score = fuzz.token_set_ratio(raw_name_lower, alias)
                if score > best_score:
                    best_score = score
                    best_code = code
        if best_score >= 70:
            return best_code

    # 2. General direct fuzzy matching fallback (for tennis, player names, or undefined sports)
    best_cand = None
    best_score = -1
    for cand in candidate_teams:
        score = fuzz.token_set_ratio(raw_name_lower, cand.lower().strip())
        if score > best_score:
            best_score = score
            best_cand = cand
    if best_score >= 70:
        return best_cand

    return raw_name

def parse_perc(val, factor=1):
    try:
        return int(round(float(val) * factor))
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

    # Select the freshest CSV file
    csv_file1 = f"pikkit_{args.sport.lower()}.csv"
    csv_file2 = f"{args.sport.lower()}.csv"
    
    if os.path.exists(csv_file1) and os.path.exists(csv_file2):
        csv_file = csv_file1 if os.path.getmtime(csv_file1) > os.path.getmtime(csv_file2) else csv_file2
    elif os.path.exists(csv_file1):
        csv_file = csv_file1
    else:
        csv_file = csv_file2
    
    processed = 0
    updated = 0

    try:
        with open(csv_file, 'r') as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if not header:
                print("Empty CSV file")
                return
            
            offset = 1 if header[0] == 'event_id' else 0
            
            # Detect percentage factor (float vs integer) from the first data row
            factor = 1
            first_row = next(reader, None)
            if first_row:
                for idx in [offset+13, offset+14, offset+17, offset+18, offset+21, offset+22]:
                    try:
                        pct_val = float(first_row[idx])
                        if 0.0 < pct_val < 1.0:
                            factor = 100
                            break
                    except:
                        pass
                rows = [first_row] + list(reader)
            else:
                rows = []
            
            for row in rows:
                if not row or len(row) < (23 if offset == 0 else 24):
                    continue
                
                event_id = row[0] if offset == 1 else None
                date = row[offset]
                home_team_raw = row[offset+2]
                away_team_raw = row[offset+3]
                
                try:
                    close_spread_pk = float(row[offset+6])
                except ValueError:
                    close_spread_pk = 0.0
                    
                try:
                    close_total_pk = float(row[offset+7])
                except ValueError:
                    close_total_pk = 0.0

                try:
                    close_ml_pk = float(row[offset+8]) if row[offset+8] else None
                except (ValueError, IndexError):
                    close_ml_pk = None
                
                # Extract % fields (multiplying by 100 to store as int, matching DK style)
                tickets_pk_ml = parse_perc(row[offset+13], factor) # home_bet_pct
                cash_pk_ml = parse_perc(row[offset+14], factor)    # home_handle_pct
                
                tickets_pk = parse_perc(row[offset+17], factor)    # home_spread_bet_pct
                cash_pk = parse_perc(row[offset+18], factor)       # home_spread_handle_pct
                
                tickets_pk_t = parse_perc(row[offset+21], factor)  # over_total_bet_pct
                cash_pk_t = parse_perc(row[offset+22], factor)     # over_total_handle_pct
                
                try:
                    total_wagered_pk = float(row[offset+9])
                except ValueError:
                    total_wagered_pk = 0.0

                try:
                    num_bets_pk = int(row[offset+10])
                except ValueError:
                    num_bets_pk = 0

                try:
                    lm_total_change_pk = parse_perc(row[offset+23], factor)
                except (ValueError, IndexError):
                    lm_total_change_pk = 0.0

                try:
                    lm_spread_change_pk = parse_perc(row[offset+24], factor)
                except (ValueError, IndexError):
                    lm_spread_change_pk = 0.0

                try:
                    lm_ml_change_pk = parse_perc(row[offset+25], factor)
                except (ValueError, IndexError):
                    lm_ml_change_pk = 0.0
                
                # Fetch all active candidate games from DB on this calendar date for this sport
                sport_key = args.sport.upper()[:3]
                cur.execute("""
                    SELECT DISTINCT home_team, away_team, date 
                    FROM sports.data 
                    WHERE date::date = %s::date AND (sport = %s OR sport = %s)
                """, (date, sport_key, args.sport.upper()))
                db_games = cur.fetchall()
                
                candidate_teams = list(set([g[0] for g in db_games] + [g[1] for g in db_games]))
                
                # Fuzzy match names against candidate teams
                home_match = match_team(home_team_raw, candidate_teams, args.sport)
                away_match = match_team(away_team_raw, candidate_teams, args.sport)
                
                # Find matching game in candidates
                matched_game = None
                for db_home, db_away, db_date in db_games:
                    if db_home == home_match and db_away == away_match:
                        matched_game = (db_home, db_away, db_date)
                        break
                    elif db_home == away_match and db_away == home_match:
                        matched_game = (db_home, db_away, db_date)
                        break
                
                processed += 1

                if matched_game:
                    db_home, db_away, db_date = matched_game
                    
                    query = """
                        UPDATE sports.data SET
                            tickets_pk = %s, tickets_pk_t = %s, tickets_pk_ml = %s,
                            cash_pk = %s, cash_pk_t = %s, cash_pk_ml = %s, pk_id = %s,
                            total_wagered_pk = %s, num_bets_pk = %s,
                            lm_total_change_pk = %s, lm_spread_change_pk = %s, lm_ml_change_pk = %s,
                            close_spread_pk = %s, close_total_pk = %s, close_ml_pk = %s,
                            tickets = COALESCE(NULLIF(sports.data.tickets, -1), %s),
                            tickets_t = COALESCE(NULLIF(sports.data.tickets_t, -1), %s),
                            tickets_pg_ml = COALESCE(NULLIF(sports.data.tickets_pg_ml, -1), %s),
                            cash = COALESCE(NULLIF(sports.data.cash, -1), %s),
                            cash_t = COALESCE(NULLIF(sports.data.cash_t, -1), %s),
                            cash_pg_ml = COALESCE(NULLIF(sports.data.cash_pg_ml, -1), %s),
                            close = COALESCE(NULLIF(sports.data.close, -1), %s),
                            total = COALESCE(NULLIF(sports.data.total, -1), %s),
                            close_ml = COALESCE(NULLIF(sports.data.close_ml, -1), %s),
                            wager_sum = COALESCE(NULLIF(sports.data.wager_sum, -1), %s),
                            raw_tix_sum = COALESCE(NULLIF(sports.data.raw_tix_sum, -1), %s)
                        WHERE home_team = %s AND away_team = %s AND date = %s
                    """
                    
                    cur.execute(query, (
                        tickets_pk, tickets_pk_t, tickets_pk_ml,
                        cash_pk, cash_pk_t, cash_pk_ml, event_id,
                        total_wagered_pk, num_bets_pk,
                        lm_total_change_pk, lm_spread_change_pk, lm_ml_change_pk,
                        close_spread_pk, close_total_pk, close_ml_pk,
                        tickets_pk, tickets_pk_t, tickets_pk_ml,
                        cash_pk, cash_pk_t, cash_pk_ml,
                        close_spread_pk, close_total_pk, close_ml_pk,
                        total_wagered_pk, num_bets_pk,
                        db_home, db_away, db_date
                    ))
                    if cur.rowcount > 0:
                        print(f"Successfully updated splits in DB for {db_away} @ {db_home} on {db_date}")
                        updated += 1
                else:
                    print(f"Skipping game (not in DB): {away_team_raw} ({away_match}) @ {home_team_raw} ({home_match}) on {date}")
                    
    except FileNotFoundError:
        print(f"CSV file not found at {csv_file}")
        
    print(f"\nFinished processing. Updated {updated} out of {processed} rows.")

if __name__ == "__main__":
    main()