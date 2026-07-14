import psycopg2
import os
import re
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

def get_team_aliases(team_name, sport_prefix):
    aliases = [team_name.lower()]
    sport_mappings = TEAM_MAPPINGS.get(sport_prefix.upper())
    if sport_mappings:
        if team_name.upper() in sport_mappings:
            aliases.extend(sport_mappings[team_name.upper()])
        else:
            for key, val_list in sport_mappings.items():
                if team_name.lower() in [v.lower() for v in val_list]:
                    aliases.extend(val_list)
                    aliases.append(key.lower())
    return list(set(aliases))

def count_non_nulls(row):
    return sum(1 for val in row if val is not None)

def find_game_in_db(c, gameid, date_str, sport_code, pick_text):
    query_cols = """
        id, date, sport, home_team, away_team,
        tickets_dk, cash_dk, tickets_dk_ml, cash_dk_ml, tickets_dk_t, cash_dk_t,
        tickets_circa, cash_circa, tickets_circa_ml, cash_circa_ml, tickets_circa_t, cash_circa_t,
        tickets_pk, cash_pk, tickets_pk_ml, cash_pk_ml, tickets_pk_t, cash_pk_t,
        total_wagered_pk, num_bets_pk, lm_spread_change_pk, lm_total_change_pk, lm_ml_change_pk,
        close_spread_pk, close_total_pk, close_ml_pk,
        tickets, cash, tickets_t, cash_t, tickets_pg_ml, cash_pg_ml,
        open, close, total, open_t, close_t, open_ml, close_ml,
        tickets_sbd, cash_sbd, tickets_sbd_ml, cash_sbd_ml, tickets_sbd_t, cash_sbd_t
    """
    
    # 1. Try exact query on dk_id
    c.execute(f"SELECT {query_cols} FROM sports.data WHERE dk_id = %s", (gameid,))
    rows = c.fetchall()
    if rows:
        # Sort by maximum non-null values to handle duplicate records in sports.data
        rows.sort(key=count_non_nulls, reverse=True)
        return rows[0]
        
    # 2. Extract date from gameid
    game_date = None
    if len(gameid) >= 8 and gameid[:8].isdigit():
        game_date = f"{gameid[:4]}-{gameid[4:6]}-{gameid[6:8]}"
    else:
        game_date = date_str
        
    sport_prefix = sport_code[:3].upper()
    
    # Query candidate games on same date/sport
    c.execute(f"SELECT {query_cols} FROM sports.data WHERE date::date = %s::date AND (left(sport, 3) = %s OR left(sport, 4) = %s)", 
              (game_date, sport_prefix, sport_prefix))
    candidates = c.fetchall()
    
    if not candidates:
        return None
        
    # Fuzzy match candidate games
    best_cand = None
    best_score = -1
    
    for cand in candidates:
        home = cand[3]
        away = cand[4]
        
        home_aliases = get_team_aliases(home, sport_prefix)
        away_aliases = get_team_aliases(away, sport_prefix)
        
        score_home = max(fuzz.token_set_ratio(alias, pick_text.lower()) for alias in home_aliases)
        score_away = max(fuzz.token_set_ratio(alias, pick_text.lower()) for alias in away_aliases)
        
        total_score = score_home + score_away
        if total_score > best_score:
            best_score = total_score
            best_cand = cand
            
    if best_score >= 120:
        return best_cand
        
    return None

def format_percentage(val):
    if val is None:
        return "N/A"
    val_float = float(val)
    if val_float.is_integer():
        return f"{int(val_float)}%"
    else:
        formatted = f"{val_float:.2f}"
        if formatted.endswith('.00'):
            return f"{int(val_float)}%"
        elif formatted.endswith('0'):
            return f"{val_float:.1f}%"
        return f"{formatted}%"

def format_value(val, fmt=""):
    if val is None:
        return "N/A"
    if fmt == "$":
        return f"${val:,.2f}"
    return str(val)

def generate_markdown(row):
    if not row:
        return "No splits data found."
        
    (
        id, date, sport, home_team, away_team,
        tickets_dk, cash_dk, tickets_dk_ml, cash_dk_ml, tickets_dk_t, cash_dk_t,
        tickets_circa, cash_circa, tickets_circa_ml, cash_circa_ml, tickets_circa_t, cash_circa_t,
        tickets_pk, cash_pk, tickets_pk_ml, cash_pk_ml, tickets_pk_t, cash_pk_t,
        total_wagered_pk, num_bets_pk, lm_spread_change_pk, lm_total_change_pk, lm_ml_change_pk,
        close_spread_pk, close_total_pk, close_ml_pk,
        tickets, cash, tickets_t, cash_t, tickets_pg_ml, cash_pg_ml,
        open_spread, close_spread, total_line, open_total, close_total, open_ml, close_ml,
        tickets_sbd, cash_sbd, tickets_sbd_ml, cash_sbd_ml, tickets_sbd_t, cash_sbd_t
    ) = row

    md = []
    md.append(f"## Betting Splits for {away_team} @ {home_team}")
    md.append(f"**Date/Time:** {date} | **Sport:** {sport}\n")
    
    # Table header
    md.append("| Source | Spread Tickets | Spread Cash | Moneyline Tickets | Moneyline Cash | Total Tickets | Total Cash |")
    md.append("|---|---|---|---|---|---|---|")
    
    # Add DraftKings
    md.append(f"| DraftKings | {format_percentage(tickets_dk)} | {format_percentage(cash_dk)} | {format_percentage(tickets_dk_ml)} | {format_percentage(cash_dk_ml)} | {format_percentage(tickets_dk_t)} | {format_percentage(cash_dk_t)} |")
    
    # Add Circa
    md.append(f"| Circa | {format_percentage(tickets_circa)} | {format_percentage(cash_circa)} | {format_percentage(tickets_circa_ml)} | {format_percentage(cash_circa_ml)} | {format_percentage(tickets_circa_t)} | {format_percentage(cash_circa_t)} |")
    
    # Add Pikkit
    md.append(f"| Pikkit | {format_percentage(tickets_pk)} | {format_percentage(cash_pk)} | {format_percentage(tickets_pk_ml)} | {format_percentage(cash_pk_ml)} | {format_percentage(tickets_pk_t)} | {format_percentage(cash_pk_t)} |")
    
    # Add SportsBettingDime
    md.append(f"| SportsBettingDime | {format_percentage(tickets_sbd)} | {format_percentage(cash_sbd)} | {format_percentage(tickets_sbd_ml)} | {format_percentage(cash_sbd_ml)} | {format_percentage(tickets_sbd_t)} | {format_percentage(cash_sbd_t)} |")
    
    # # Add Pregame
    # md.append(f"| Pregame | {format_percentage(tickets)} | {format_percentage(cash)} | {format_percentage(tickets_pg_ml)} | {format_percentage(cash_pg_ml)} | {format_percentage(tickets_t)} | {format_percentage(cash_t)} |")
    
    md.append("\n### Line & Market Context")
    md.append(f"- **Opening Spread:** {format_value(open_spread)} | **Closing Spread:** {format_value(close_spread)}")
    md.append(f"- **Opening Total:** {format_value(open_total)} | **Closing Total:** {format_value(close_total)}")
    md.append(f"- **Opening Moneyline:** {format_value(open_ml)} | **Closing Moneyline:** {format_value(close_ml)}")
    
    # Pikkit specifics
    md.append("\n### Pikkit Community Action Details")
    md.append(f"- **Total Wagered:** {format_value(total_wagered_pk, '$')} | **Total Number of Bets:** {format_value(num_bets_pk)}")
    md.append(f"- **Line Movement (Pikkit):** Spread: {format_percentage(lm_spread_change_pk)} | Total: {format_percentage(lm_total_change_pk)} | ML: {format_percentage(lm_ml_change_pk)}")
    
    return "\n".join(md)

def generate_game_splits_context(c, gameid, date_str, sport_code, pick_text):
    """
    Looks up a game in the database, formats its splits, writes to todays_splits/game_splits_{gameid}.md,
    and returns the filename (e.g. 'game_splits_{gameid}.md') or None if not found/error.
    """
    try:
        row = find_game_in_db(c, gameid, date_str, sport_code, pick_text)
        if not row:
            print(f"[splits_helper] No database splits match found for {gameid} ({pick_text})")
            return None
            
        markdown_content = generate_markdown(row)
        
        # Ensure todays_splits exists
        os.makedirs("todays_splits", exist_ok=True)
        
        filename = f"game_splits_{gameid}.md"
        filepath = os.path.join("todays_splits", filename)
        
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(markdown_content)
            
        print(f"[splits_helper] Wrote database game splits context to {filepath}")
        return filename
    except Exception as e:
        print(f"[splits_helper] Error generating game splits context: {e}")
        return None
