import os
import re
from datetime import date as date_type, datetime
from thefuzz import fuzz

from dk_splits_db import ensure_dk_line_columns, ensure_sbd_split_columns, ensure_pp_split_columns, ensure_covers_columns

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
    },
    "SOC": {
        "ATL": ["atlanta united", "atlanta utd", "atlanta united fc", "atlanta", "atl"],
        "ATX": ["austin fc", "austin", "atx"],
        "CLT": ["charlotte fc", "charlotte", "clt"],
        "CHI": ["chicago fire", "chi fire", "chicago fire fc", "fire", "chi"],
        "CIN": ["fc cincinnati", "cincinnati", "cincinatti", "cin", "fcc"],
        "COL": ["colorado rapids", "col rapids", "colorado", "col"],
        "CLB": ["columbus crew", "columbus", "crew", "clb"],
        "DCU": ["dc united", "d.c. united", "loudoun united fc", "loudoun united", "loudoun", "dcu", "dc"],
        "DAL": ["fc dallas", "dallas", "dal", "fcd"],
        "HOU": ["houston dynamo", "hou dynamo", "houston dynamo fc", "houston", "hou"],
        "MIA": ["inter miami", "inter miami cf", "miami", "mia"],
        "LAG": ["la galaxy", "los angeles galaxy", "galaxy", "lag"],
        "LAF": ["los angeles fc", "lafc", "la fc", "los angeles", "laf"],
        "MIN": ["minnesota united", "minnesota utd", "minnesota united fc", "minnesota", "min"],
        "MTL": ["cf montreal", "cf montréal", "montreal impact", "montreal", "mtl"],
        "NSH": ["nashville sc", "nashville", "nsh"],
        "NER": ["new england revolution", "ne revolution", "revolution", "revs", "ne", "ner"],
        "NYC": ["new york city fc", "new york city", "nycfc", "nyc fc", "nyc"],
        "NYR": ["new york red bulls", "ny red bulls", "red bulls", "nyrb", "nyr"],
        "ORL": ["orlando city", "orlando city sc", "orlando", "orl"],
        "PHI": ["philadelphia union", "phi union", "philadelphia", "phi"],
        "POR": ["portland timbers", "por timbers", "portland", "por"],
        "RSL": ["real salt lake", "salt lake", "rsl"],
        "SAN": ["san diego fc", "san diego", "san", "sdfc"],
        "SJE": ["san jose earthquakes", "sj earthquakes", "san jose", "quakes", "sje", "sj"],
        "SEA": ["seattle sounders", "seattle sounders fc", "seattle", "sea"],
        "SKC": ["sporting kansas city", "sporting kc", "kansas city", "skc"],
        "STL": ["st louis city sc", "st. louis city sc", "st. louis city", "st louis city", "stl"],
        "TOR": ["toronto fc", "toronto", "tor", "tfc"],
        "VAN": ["vancouver whitecaps", "vancouver whitecaps fc", "vancouver", "van"]
    }
}

def get_team_aliases(team_name, sport_prefix):
    aliases = [team_name.lower()]
    sport_key = sport_prefix.upper()
    if sport_key in ("SOC", "MLS", "WCE", "WCS", "WOC"):
        sport_key = "SOC"
    sport_mappings = TEAM_MAPPINGS.get(sport_key)
    if sport_mappings:
        if team_name.upper() in sport_mappings:
            aliases.extend(sport_mappings[team_name.upper()])
        else:
            for key, val_list in sport_mappings.items():
                if team_name.lower() in [v.lower() for v in val_list]:
                    aliases.extend(val_list)
                    aliases.append(key.lower())
    return list(set(aliases))

CONTEXT_COLUMNS = (
    "id", "date", "sport", "home_team", "away_team", "dk_id",
    "tickets_dk", "cash_dk", "tickets_dk_ml", "cash_dk_ml", "tickets_dk_t", "cash_dk_t",
    "tickets_circa", "cash_circa", "tickets_circa_ml", "cash_circa_ml", "tickets_circa_t", "cash_circa_t",
    "tickets_pk", "cash_pk", "tickets_pk_ml", "cash_pk_ml", "tickets_pk_t", "cash_pk_t",
    "total_wagered_pk", "num_bets_pk", "lm_spread_change_pk", "lm_total_change_pk", "lm_ml_change_pk",
    "close_spread_pk", "close_total_pk", "close_ml_pk",
    "line_spread_dk", "line_total_dk", "line_moneyline_dk",
    "tickets_sbd", "cash_sbd", "tickets_sbd_ml", "cash_sbd_ml", "tickets_sbd_t", "cash_sbd_t",
    "tickets_pp", "cash_pp", "tickets_pp_ml", "cash_pp_ml", "tickets_pp_t", "cash_pp_t",
    "tickets_covers", "top10_covers", "tickets_covers_ml", "top10_covers_ml", "tickets_covers_t", "top10_covers_t",
    "picks_covers", "picks_covers_ml", "picks_covers_t",
    "top10_picks_covers", "top10_picks_covers_ml", "top10_picks_covers_t",
    "is_neutral_site",
    "status", "status_updated_at", "home_score", "away_score", "is_final",
)


def count_non_nulls(row):
    return sum(1 for val in row if val is not None)


def row_to_context(row):
    return dict(zip(CONTEXT_COLUMNS, row))


def row_date_matches(row, date_str):
    row_date = row[1]
    if isinstance(row_date, datetime):
        row_date = row_date.date()
    elif not isinstance(row_date, date_type):
        try:
            row_date = datetime.fromisoformat(str(row_date)).date()
        except (TypeError, ValueError):
            return False
    try:
        requested_date = datetime.fromisoformat(str(date_str)).date()
    except (TypeError, ValueError):
        return False
    return row_date == requested_date

def find_game_in_db(c, gameid, date_str, sport_code, pick_text, sports_data_id=None):
    ensure_dk_line_columns(c)
    ensure_sbd_split_columns(c)
    ensure_pp_split_columns(c)
    ensure_covers_columns(c)
    query_cols = ", ".join(CONTEXT_COLUMNS)

    # 0. Direct lookup by sports_data_id if provided or linked in temp.picks
    target_sd_id = sports_data_id
    if not target_sd_id and str(gameid or "").isdigit():
        try:
            cand_id = int(gameid)
            c.execute(f"SELECT {query_cols} FROM sports.data WHERE id = %s", (cand_id,))
            row = c.fetchone()
            if row:
                return row_to_context(row)
        except Exception:
            pass

    if not target_sd_id and (gameid or pick_text):
        try:
            c.execute(
                """
                SELECT sports_data_id FROM temp.picks
                WHERE sports_data_id IS NOT NULL AND sports_data_id > 0
                  AND (vsingameid = %s OR pick_text = %s)
                ORDER BY (pick_text = %s) DESC, created_at DESC
                LIMIT 1
                """,
                (str(gameid or ""), str(pick_text or ""), str(pick_text or "")),
            )
            tp_row = c.fetchone()
            if tp_row and tp_row[0]:
                target_sd_id = tp_row[0]
        except Exception:
            pass

    if target_sd_id and int(target_sd_id) > 0:
        c.execute(f"SELECT {query_cols} FROM sports.data WHERE id = %s", (int(target_sd_id),))
        row = c.fetchone()
        if row:
            return row_to_context(row)

    # 1. Try exact query on dk_id
    c.execute(f"SELECT {query_cols} FROM sports.data WHERE dk_id = %s", (gameid,))
    rows = c.fetchall()
    if rows:
        # Prefer the requested date when stale rows share a reused/mistyped DK ID.
        rows.sort(
            key=lambda row: (row_date_matches(row, date_str), count_non_nulls(row)),
            reverse=True,
        )
        return row_to_context(rows[0])
        
    # 2. Extract date from gameid
    game_date = None
    if len(gameid) >= 8 and gameid[:8].isdigit():
        game_date = f"{gameid[:4]}-{gameid[4:6]}-{gameid[6:8]}"
    else:
        game_date = date_str
        
    sport_prefix = sport_code[:3].upper()
    
    # Query candidate games on same date/sport
    c.execute(
        f"SELECT {query_cols} FROM sports.data "
        "WHERE date::date = %s::date AND left(upper(sport), 3) = %s",
        (game_date, sport_prefix),
    )
    candidates = c.fetchall()
    
    if not candidates:
        return None
        
    # Fuzzy match candidate games
    best_cand = None
    best_score = -1
    
    for cand in candidates:
        home = cand[3]
        away = cand[4]
        if not home or not away:
            continue
        
        home_aliases = get_team_aliases(home, sport_prefix)
        away_aliases = get_team_aliases(away, sport_prefix)
        
        score_home = max(fuzz.token_set_ratio(alias, pick_text.lower()) for alias in home_aliases)
        score_away = max(fuzz.token_set_ratio(alias, pick_text.lower()) for alias in away_aliases)
        
        total_score = score_home + score_away
        if total_score > best_score:
            best_score = total_score
            best_cand = cand
            
    if best_score >= 120:
        return row_to_context(best_cand)

    # 3. Prop bet fallback: try resolving player's team if pick_text is a prop bet or missing explicit team
    try:
        player_match_cand = resolve_prop_player_team_game(candidates, sport_prefix, pick_text)
        if player_match_cand:
            return row_to_context(player_match_cand)
    except Exception as prop_err:
        print(f"[splits_helper] Prop player team lookup error: {prop_err}")

    return None

def resolve_prop_player_team_game(candidates, sport_prefix, pick_text):
    if not candidates or not pick_text:
        return None
    # Extract player name (text before prop terms like Over/Under/To Record/etc.)
    clean_player = re.sub(r'\b(over|under|to record|over/under|anytime|first)\b.*$', '', pick_text, flags=re.IGNORECASE).strip()
    clean_player = re.sub(r'[\+\-\d\.\,\(\)\[\]].*$', '', clean_player).strip()
    if len(clean_player) < 3:
        clean_player = pick_text.strip()

    sport_key = sport_prefix.upper()
    if sport_key in ("SOC", "MLS", "WCE", "WCS", "WOC"):
        sport_key = "SOC"
    sport_mappings = TEAM_MAPPINGS.get(sport_key, {})

    # Check if any team alias in TEAM_MAPPINGS appears in pick_text or search snippets
    snippets = ""
    try:
        import urllib.request
        import urllib.parse
        import json
        query_str = urllib.parse.quote(f"{clean_player} team")
        url = f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={query_str}&format=json"
        req = urllib.request.Request(url, headers={"User-Agent": "BetsyBot/1.0"})
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            snippets = " ".join([item.get("snippet", "") + " " + item.get("title", "") for item in data.get("query", {}).get("search", [])[:5]])
    except Exception:
        snippets = ""

    searchable = f"{pick_text} {snippets}".lower()

    for cand in candidates:
        home = cand[3]
        away = cand[4]
        if not home or not away:
            continue
        home_aliases = get_team_aliases(home, sport_prefix)
        away_aliases = get_team_aliases(away, sport_prefix)

        for alias in home_aliases + away_aliases:
            if len(alias) >= 3 and alias.lower() in searchable:
                return cand

    return None

def format_percentage(val):
    if val is None or val < 0:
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


def inverse_percentage(value):
    if value is None or value < 0:
        return None
    return 100 - value


def split_values(tickets, cash):
    if tickets is None or cash is None or tickets < 0 or cash < 0:
        return None
    return tickets, cash, cash - tickets


def format_split_cell(values):
    if values is None:
        return "N/A"
    tickets, cash, gap = values
    return f"{format_number(tickets)}/{format_number(cash)}/{format_number(gap, signed=True)}"


def combined_gap(values):
    gaps = [value[2] for value in values if value is not None]
    if not gaps:
        return "N/A"
    return format_number(sum(gaps), signed=True)


def format_number(value, signed=False):
    number = float(value)
    if number.is_integer():
        text = str(int(number))
    else:
        text = f"{number:.2f}".rstrip("0").rstrip(".")
    if signed and number >= 0:
        return "+" + text
    return text


def format_line(value):
    if value is None:
        return "N/A"
    number = float(value)
    if number == 0:
        return "PK"
    if number.is_integer():
        return f"{int(number):+d}"
    return f"{number:+g}"


def format_movement(value):
    if value is None:
        return "N/A"
    return f"{float(value):+g}%"


def calculate_implied_team_totals(context):
    total = None
    for field in ("line_total_dk", "close_total_pk", "close_t", "total"):
        val = context.get(field)
        if val is not None and str(val).strip() not in ("", "N/A", "None"):
            try:
                total = float(val)
                break
            except (ValueError, TypeError):
                pass

    spread = None
    for field in ("line_spread_dk", "close_spread_pk", "close"):
        val = context.get(field)
        if val is not None and str(val).strip() not in ("", "N/A", "None"):
            try:
                spread = float(val)
                break
            except (ValueError, TypeError):
                pass

    if total is not None and spread is not None and total > 0:
        implied_home = round((total - spread) / 2.0, 1)
        implied_away = round((total + spread) / 2.0, 1)
        return implied_away, implied_home
    return None, None


def generate_markdown(context):
    if not context:
        return "No splits data found."

    sport = (context.get("sport") or "").upper().strip()
    is_tennis = any(t in sport for t in ("TEN", "TENNIS")) or sport.startswith("TEN")
    is_soccer = sport in ("SOC", "SOCCER") or sport.startswith("SOC")
    is_ten_or_soc = is_tennis or is_soccer

    dk_spread = split_values(context["tickets_dk"], context["cash_dk"])
    dk_total = split_values(context["tickets_dk_t"], context["cash_dk_t"])
    dk_ml = split_values(context["tickets_dk_ml"], context["cash_dk_ml"])
    circa_spread = split_values(context["tickets_circa"], context["cash_circa"])
    circa_total = split_values(context["tickets_circa_t"], context["cash_circa_t"])
    circa_ml = split_values(context["tickets_circa_ml"], context["cash_circa_ml"])
    sbd_spread = split_values(context["tickets_sbd"], context["cash_sbd"])
    sbd_total = split_values(context["tickets_sbd_t"], context["cash_sbd_t"])
    sbd_ml = split_values(context["tickets_sbd_ml"], context["cash_sbd_ml"])
    covers_spread = split_values(context.get("tickets_covers"), context.get("top10_covers"))
    covers_total = split_values(context.get("tickets_covers_t"), context.get("top10_covers_t"))
    covers_ml = split_values(context.get("tickets_covers_ml"), context.get("top10_covers_ml"))

    # Pikkit stores home-side spread/ML percentages. Invert them so every row
    # below represents away spread, over total, and away moneyline.
    pikkit_spread = split_values(
        inverse_percentage(context["tickets_pk"]),
        inverse_percentage(context["cash_pk"]),
    )
    pikkit_total = split_values(context["tickets_pk_t"], context["cash_pk_t"])
    pikkit_ml = split_values(
        inverse_percentage(context["tickets_pk_ml"]),
        inverse_percentage(context["cash_pk_ml"]),
    )

    neutral_sfx = " | Venue: Neutral Site" if context.get("is_neutral_site") else ""
    md = [
        f"## {context['away_team']} @ {context['home_team']}",
        f"Date/time: {context['date']} | Sport: {context['sport']} | DK ID: {context['dk_id']}{neutral_sfx}",
        "",
        "Percent cells are tickets/cash/gap, where gap = cash - tickets (for Covers, Regular%/Top10%/Top10−Regular).",
        "| Source | Away spread T/C/G | Over total T/C/G | Away ML T/C/G |",
        "|---|---:|---:|---:|",
        f"| DraftKings | {format_split_cell(dk_spread)} | {format_split_cell(dk_total)} | {format_split_cell(dk_ml)} |",
        f"| Circa | {format_split_cell(circa_spread)} | {format_split_cell(circa_total)} | {format_split_cell(circa_ml)} |",
        f"| Pikkit | {format_split_cell(pikkit_spread)} | {format_split_cell(pikkit_total)} | {format_split_cell(pikkit_ml)} |",
        f"| SportsBettingDime | {format_split_cell(sbd_spread)} | {format_split_cell(sbd_total)} | {format_split_cell(sbd_ml)} |",
        f"| Covers (Reg/Top10) | {format_split_cell(covers_spread)} | {format_split_cell(covers_total)} | {format_split_cell(covers_ml)} |",
    ]

    if not is_ten_or_soc:
        pp_spread = split_values(context.get("tickets_pp"), context.get("cash_pp"))
        pp_total = split_values(context.get("tickets_pp_t"), context.get("cash_pp_t"))
        pp_ml = split_values(context.get("tickets_pp_ml"), context.get("cash_pp_ml"))
        md.append(
            f"| PlayerProps | {format_split_cell(pp_spread)} | {format_split_cell(pp_total)} | {format_split_cell(pp_ml)} |"
        )
        spread_sources = (dk_spread, circa_spread, pikkit_spread, sbd_spread, covers_spread, pp_spread)
        total_sources = (dk_total, circa_total, pikkit_total, sbd_total, covers_total, pp_total)
        ml_sources = (dk_ml, circa_ml, pikkit_ml, sbd_ml, covers_ml, pp_ml)
    else:
        spread_sources = (dk_spread, circa_spread, pikkit_spread, sbd_spread, covers_spread)
        total_sources = (dk_total, circa_total, pikkit_total, sbd_total, covers_total)
        ml_sources = (dk_ml, circa_ml, pikkit_ml, sbd_ml, covers_ml)

    md.extend([
        f"| Combined gap | {combined_gap(spread_sources)} | {combined_gap(total_sources)} | {combined_gap(ml_sources)} |",
        "",
        f"DK lines: spread {format_line(context['line_spread_dk'])}, total {format_line(context['line_total_dk'])}, ML {format_line(context['line_moneyline_dk'])}.",
        f"Pikkit home/current lines: spread {format_line(context['close_spread_pk'])}, total {format_line(context['close_total_pk'])}, ML {format_line(context['close_ml_pk'])}.",
        f"Pikkit movement: spread {format_movement(context['lm_spread_change_pk'])}, total {format_movement(context['lm_total_change_pk'])}, ML {format_movement(context['lm_ml_change_pk'])}.",
        f"Pikkit volume: {format_value(context['total_wagered_pk'], '$')} across {format_value(context['num_bets_pk'])} bets.",
    ])

    covers_pick_parts = []
    for m_lbl, p_k, tp_k in (
        ("spread", "picks_covers", "top10_picks_covers"),
        ("total", "picks_covers_t", "top10_picks_covers_t"),
        ("ML", "picks_covers_ml", "top10_picks_covers_ml"),
    ):
        p_v, tp_v = context.get(p_k), context.get(tp_k)
        if p_v or tp_v:
            sub = f"{int(p_v):,} regular" if p_v else ""
            if tp_v:
                sub = f"{sub} / {int(tp_v):,} Top 10%" if sub else f"{int(tp_v):,} Top 10%"
            covers_pick_parts.append(f"{m_lbl} ({sub})")
    if covers_pick_parts:
        md.append(f"Covers contest pick counts: {', '.join(covers_pick_parts)}.")

    implied_away_tt, implied_home_tt = calculate_implied_team_totals(context)
    if implied_away_tt is not None and implied_home_tt is not None:
        md.append(
            f"Market-implied team totals: {context['away_team']} {implied_away_tt:.1f} | {context['home_team']} {implied_home_tt:.1f}."
        )

    sport = (context.get("sport") or "").upper()
    is_tennis = any(t in sport for t in ("TEN", "TENNIS"))

    md.append("")
    md.append("### Derivative & Alternative Market Evaluation Instructions:")
    if is_tennis:
        md.append(
            "- **Tennis Set Spread Analysis**: Analyze whether the Set Spread (+1.5 set spread for heavy underdogs or -1.5 set spread for large favorites) offers superior betting value or risk protection compared to the full match moneyline or game spread, based on player matchup fundamentals, surface performance, and market split data."
        )
    else:
        md.append(
            "- **Implied Team Totals Analysis**: Evaluate whether the implied team total (Over or Under on a specific team's implied scoring line) provides better betting value than the full-game side or game total, based on the market split data (ticket/cash gaps) combined with team offensive/defensive fundamentals."
        )
        md.append(
            "- **1H / First 5 Innings vs. Full Game**: Evaluate whether there is a stronger edge in 1H (or First 5 Innings for MLB) vs. full game (e.g. starting pitcher vs. bullpen differential in MLB, fast-starting teams, or early-game script advantages in NBA/WNBA/NFL/CFB)."
        )

    return "\n".join(md)


def write_context_markdown(content, context_id):
    os.makedirs("todays_splits", exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", str(context_id))
    filename = f"game_splits_{safe_id}.md"
    filepath = os.path.join("todays_splits", filename)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"[splits_helper] Wrote database game splits context to {filepath}")
    return filename


def generate_game_splits_context(
    c,
    gameid,
    date_str,
    sport_code,
    pick_text,
    context_id=None,
    write_missing_context=False,
    sports_data_id=None,
):
    """
    Looks up a game in the database, formats its splits, writes to todays_splits/game_splits_{gameid}.md,
    and returns the filename (e.g. 'game_splits_{gameid}.md') or None if not found/error.
    """
    try:
        context = find_game_in_db(c, gameid, date_str, sport_code, pick_text, sports_data_id=sports_data_id)
        if not context:
            print(f"[splits_helper] No database splits match found for {gameid} ({pick_text})")
            if not write_missing_context:
                return None
            markdown_content = (
                "## Betting splits unavailable in sports.data database\n"
                f"Pick: {pick_text}\nDK ID: {gameid}\n\n"
                "INSTRUCTIONS FOR MODEL:\n"
                "Betting splits and line movement history are not present in the local database for this play/prop.\n"
                "Please lean heavily on your web search tool and highest level of reasoning to analyze this matchup, evaluate current betting lines and line movement across sportsbooks, analyze recent team and player performance/trends, and evaluate all value angles for this bet.\n"
            )
        else:
            markdown_content = generate_markdown(context)

        try:
            from pikkit_props_store import format_prop_market_telemetry_markdown
            mid_int = int(context_id) if str(context_id or "").isdigit() else None
            prop_md = format_prop_market_telemetry_markdown(
                c,
                pick_text or "",
                sports_data_id=(context.get("id") if context else sports_data_id),
                mid=mid_int,
                sport=sport_code or "",
            )
            if prop_md:
                markdown_content = markdown_content.rstrip() + "\n" + prop_md
        except Exception:
            pass

        if (sport_code or (context.get("sport") if context else "") or "").upper().startswith("NHL"):
            try:
                nhl_props_md = format_nhl_game_pikkit_props_markdown(
                    c,
                    sports_data_id=(context.get("id") if context else sports_data_id),
                )
                if nhl_props_md:
                    markdown_content = markdown_content.rstrip() + "\n\n" + nhl_props_md
            except Exception:
                pass

        return write_context_markdown(markdown_content, context_id or gameid)
    except Exception as e:
        print(f"[splits_helper] Error generating game splits context: {e}")
        if write_missing_context:
            try:
                return write_context_markdown(
                    "## Betting splits unavailable in sports.data database\n"
                    f"Pick: {pick_text}\nDK ID: {gameid}\n"
                    f"Database context generation failed: {type(e).__name__}.\n\n"
                    "INSTRUCTIONS FOR MODEL:\n"
                    "Please lean heavily on your web search tool and highest level of reasoning to analyze this matchup.\n",
                    context_id or gameid,
                )
            except Exception as write_error:
                print(f"[splits_helper] Error writing missing-data context: {write_error}")
        return None


def format_nhl_game_pikkit_props_markdown(c, sports_data_id=None, pk_id=None):
    """
    Formats all Pikkit per-slip prop market data (Over slips, Under slips, total tracked slips,
    Over %, popular pick side, and Over/Under odds) for a single NHL game.
    """
    if not sports_data_id and not pk_id:
        return ""
    if sports_data_id and not pk_id:
        try:
            c.execute("SELECT pk_id FROM sports.data WHERE id = %s", (int(sports_data_id),))
            r_pk = c.fetchone()
            if r_pk and r_pk[0]:
                pk_id = r_pk[0]
        except Exception:
            pass

    conds = []
    params = []
    if sports_data_id:
        conds.append("sports_data_id = %s")
        params.append(int(sports_data_id))
    if pk_id:
        conds.append("pk_event_id = %s")
        params.append(str(pk_id))
    if not conds:
        return ""

    where_sql = " OR ".join(conds)
    c.execute(
        f"""
        SELECT market_display, player_name, stat_type, line_value,
               over_picks, under_picks, market_total_picks, over_pick_pct,
               pop_pick_side, pop_pick_count, over_odds_am, under_odds_am
        FROM sports.pikkit_prop_markets
        WHERE ({where_sql})
          AND (
              COALESCE(market_total_picks, 0) > 0
              OR COALESCE(pop_pick_count, 0) > 0
              OR COALESCE(over_picks, 0) > 0
              OR COALESCE(under_picks, 0) > 0
          )
        ORDER BY
            COALESCE(market_total_picks, pop_pick_count, 0) DESC,
            market_display ASC,
            line_value ASC
        """,
        tuple(params),
    )
    rows = c.fetchall()
    if not rows:
        return ""

    lines = [
        "### 🏒 Pikkit NHL Per-Slip Player & Game Prop Data",
        "| Prop Market | Line | Over Slips | Under Slips | Total Tracked Slips | Over % | Top Side (Slips) | Odds (O / U) |",
        "|---|---:|---:|---:|---:|---:|---|---:|",
    ]
    for (
        m_disp, p_name, st_type, l_val,
        o_picks, u_picks, tot_picks, o_pct,
        pop_side, pop_cnt, o_am, u_am,
    ) in rows:
        label = (m_disp or f"{p_name or ''} {st_type or ''}").strip()
        line_str = f"{float(l_val):g}" if l_val is not None else "N/A"
        o_str = str(o_picks) if o_picks is not None else "-"
        u_str = str(u_picks) if u_picks is not None else "-"
        tot_str = str(tot_picks) if tot_picks is not None else (str(pop_cnt) if pop_cnt is not None else "0")
        pct_str = f"{float(o_pct):.1f}%" if o_pct is not None else "-"
        pop_str = f"{pop_side.upper()} ({pop_cnt})" if (pop_side and pop_cnt is not None) else "-"
        o_am_str = f"{int(o_am):+d}" if o_am is not None else "N/A"
        u_am_str = f"{int(u_am):+d}" if u_am is not None else "N/A"
        lines.append(
            f"| {label} | {line_str} | {o_str} | {u_str} | {tot_str} | {pct_str} | {pop_str} | {o_am_str} / {u_am_str} |"
        )
    return "\n".join(lines)


def generate_nhl_only_jd_splits_and_props_markdown(c, target_date=None, output_path=None):
    """
    Generates a clean, NHL-ONLY splits + Pikkit per-slip NHL prop context markdown file
    (excluding all CBB, CFB, NFL, NBA, Tennis, and Soccer noise).
    """
    from zoneinfo import ZoneInfo

    ensure_dk_line_columns(c)
    ensure_sbd_split_columns(c)
    ensure_pp_split_columns(c)
    ensure_covers_columns(c)

    if not target_date:
        target_date = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

    query_cols = ", ".join(CONTEXT_COLUMNS)
    c.execute(
        f"""
        SELECT {query_cols}, pk_id
        FROM sports.data
        WHERE UPPER(sport) = 'NHL'
          AND date::date = %s::date
        ORDER BY date ASC, id ASC
        """,
        (target_date,),
    )
    rows = c.fetchall()

    # Fallback: if no NHL games found on exact target_date, check +/- 1 day
    if not rows:
        c.execute(
            f"""
            SELECT {query_cols}, pk_id
            FROM sports.data
            WHERE UPPER(sport) = 'NHL'
              AND date::date BETWEEN %s::date - 1 AND %s::date + 1
            ORDER BY date DESC, id ASC
            """,
            (target_date, target_date),
        )
        rows = c.fetchall()

    sections = [
        f"# 🏒 NHL-Only Betting Splits & Pikkit Per-Slip Prop Data ({target_date})",
        "Contains ONLY NHL game splits (DraftKings, Circa, Pikkit, SportsBettingDime, PlayerProps) and Pikkit per-slip NHL prop breakdowns.",
        "",
    ]

    if not rows:
        sections.append("_No NHL games found in sports.data for this date._")
    else:
        for row in rows:
            ctx = row_to_context(row[:-1])
            pk_id = row[-1]
            game_md = generate_markdown(ctx)
            props_md = format_nhl_game_pikkit_props_markdown(c, sports_data_id=ctx["id"], pk_id=pk_id)
            sections.append(game_md)
            if props_md:
                sections.append("")
                sections.append(props_md)
            sections.append("")
            sections.append("---")
            sections.append("")

    full_md = "\n".join(sections).strip() + "\n"
    if output_path:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)) or ".", exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(full_md)
    return full_md
