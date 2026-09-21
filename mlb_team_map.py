#!/usr/bin/env python3
"""
mlb_team_map.py
================
Canonical MLB team abbreviations, full franchise names, and alias mapping
for Betsy. Guarantees consistency across Pikkit, DraftKings, Circa, BetMGM,
VSiN, and database deduplication routines.
"""

import re
import unicodedata

# Canonical Betsy 3-letter codes mapped to primary franchise names
MLB_CODE_TO_FULL_NAME = {
    "BAL": "Baltimore Orioles",
    "BOS": "Boston Red Sox",
    "NYY": "New York Yankees",
    "TAM": "Tampa Bay Rays",
    "TOR": "Toronto Blue Jays",
    "CWS": "Chicago White Sox",
    "CLE": "Cleveland Guardians",
    "DET": "Detroit Tigers",
    "KAN": "Kansas City Royals",
    "MIN": "Minnesota Twins",
    "HOU": "Houston Astros",
    "LAA": "Los Angeles Angels",
    "OAK": "Oakland Athletics",
    "SEA": "Seattle Mariners",
    "TEX": "Texas Rangers",
    "ATL": "Atlanta Braves",
    "MIA": "Miami Marlins",
    "NYM": "New York Mets",
    "PHI": "Philadelphia Phillies",
    "WAS": "Washington Nationals",
    "CHC": "Chicago Cubs",
    "CIN": "Cincinnati Reds",
    "MIL": "Milwaukee Brewers",
    "PIT": "Pittsburgh Pirates",
    "STL": "St. Louis Cardinals",
    "ARI": "Arizona Diamondbacks",
    "COL": "Colorado Rockies",
    "LAD": "Los Angeles Dodgers",
    "SDG": "San Diego Padres",
    "SFO": "San Francisco Giants",
}

# Exhaustive alias map: maps every known variation, code, nickname, and city to canonical 3-letter code
MLB_ALIAS_MAP = {
    # Baltimore Orioles
    "BAL": "BAL", "BALTIMORE ORIOLES": "BAL", "BALTIMORE": "BAL", "ORIOLES": "BAL", "O'S": "BAL", "OS": "BAL",
    # Boston Red Sox
    "BOS": "BOS", "BOSTON RED SOX": "BOS", "BOSTON": "BOS", "RED SOX": "BOS", "REDSOX": "BOS", "BOST": "BOS",
    # New York Yankees
    "NYY": "NYY", "NEW YORK YANKEES": "NYY", "NY YANKEES": "NYY", "YANKEES": "NYY", "BRONX BOMBERS": "NYY",
    # Tampa Bay Rays
    "TAM": "TAM", "TB": "TAM", "TBR": "TAM", "TAMPA BAY RAYS": "TAM", "TAMPA BAY": "TAM", "TAMPA": "TAM", "RAYS": "TAM", "DEVIL RAYS": "TAM",
    # Toronto Blue Jays
    "TOR": "TOR", "TORONTO BLUE JAYS": "TOR", "TORONTO": "TOR", "BLUE JAYS": "TOR", "JAYS": "TOR", "BLUEJAYS": "TOR",
    # Chicago White Sox
    "CWS": "CWS", "CHW": "CWS", "CHICAGO WHITE SOX": "CWS", "CHICAGO WS": "CWS", "WHITE SOX": "CWS", "WHITESOX": "CWS", "SOX": "CWS",
    # Cleveland Guardians
    "CLE": "CLE", "CLEVELAND GUARDIANS": "CLE", "CLEVELAND INDIANS": "CLE", "CLEVELAND": "CLE", "GUARDIANS": "CLE", "INDIANS": "CLE",
    # Detroit Tigers
    "DET": "DET", "DETROIT TIGERS": "DET", "DETROIT": "DET", "TIGERS": "DET",
    # Kansas City Royals
    "KAN": "KAN", "KC": "KAN", "KCR": "KAN", "KANSAS CITY ROYALS": "KAN", "KANSAS CITY": "KAN", "ROYALS": "KAN",
    # Minnesota Twins
    "MIN": "MIN", "MINNESOTA TWINS": "MIN", "MINNESOTA": "MIN", "TWINS": "MIN",
    # Houston Astros
    "HOU": "HOU", "HOUSTON ASTROS": "HOU", "HOUSTON": "HOU", "ASTROS": "HOU",
    # Los Angeles Angels
    "LAA": "LAA", "LOS ANGELES ANGELS": "LAA", "LA ANGELS": "LAA", "ANGELS": "LAA", "ANA": "LAA", "ANAHEIM ANGELS": "LAA",
    # Oakland Athletics
    "OAK": "OAK", "ATH": "OAK", "OAKLAND ATHLETICS": "OAK", "ATHLETICS": "OAK", "OAKLAND A'S": "OAK", "OAKLAND AS": "OAK", "A'S": "OAK", "AS": "OAK",
    # Seattle Mariners
    "SEA": "SEA", "SEATTLE MARINERS": "SEA", "SEATTLE": "SEA", "MARINERS": "SEA", "M'S": "SEA",
    # Texas Rangers
    "TEX": "TEX", "TEXAS RANGERS": "TEX", "TEXAS": "TEX", "RANGERS": "TEX",
    # Atlanta Braves
    "ATL": "ATL", "ATLANTA BRAVES": "ATL", "ATLANTA": "ATL", "BRAVES": "ATL",
    # Miami Marlins
    "MIA": "MIA", "MIAMI MARLINS": "MIA", "FLORIDA MARLINS": "MIA", "MIAMI": "MIA", "MARLINS": "MIA",
    # New York Mets
    "NYM": "NYM", "NEW YORK METS": "NYM", "NY METS": "NYM", "METS": "NYM",
    # Philadelphia Phillies
    "PHI": "PHI", "PHILADELPHIA PHILLIES": "PHI", "PHILADELPHIA": "PHI", "PHILLIES": "PHI", "PHILS": "PHI",
    # Washington Nationals
    "WAS": "WAS", "WSH": "WAS", "WASHINGTON NATIONALS": "WAS", "WASHINGTON": "WAS", "NATIONALS": "WAS", "NATS": "WAS", "MONTREAL EXPOS": "WAS",
    # Chicago Cubs
    "CHC": "CHC", "CUB": "CHC", "CHICAGO CUBS": "CHC", "CHICAGO C": "CHC", "CUBS": "CHC",
    # Cincinnati Reds
    "CIN": "CIN", "CINCINNATI REDS": "CIN", "CINCINNATI": "CIN", "REDS": "CIN",
    # Milwaukee Brewers
    "MIL": "MIL", "MILWAUKEE BREWERS": "MIL", "MILWAUKEE": "MIL", "BREWERS": "MIL", "CREW": "MIL",
    # Pittsburgh Pirates
    "PIT": "PIT", "PITTSBURGH PIRATES": "PIT", "PITTSBURGH": "PIT", "PIRATES": "PIT", "BUCS": "PIT",
    # St. Louis Cardinals
    "STL": "STL", "ST. LOUIS CARDINALS": "STL", "ST LOUIS CARDINALS": "STL", "SAINT LOUIS CARDINALS": "STL", "ST. LOUIS": "STL", "ST LOUIS": "STL", "CARDINALS": "STL", "CARDS": "STL",
    # Arizona Diamondbacks
    "ARI": "ARI", "AZ": "ARI", "ARIZONA DIAMONDBACKS": "ARI", "ARIZONA": "ARI", "DIAMONDBACKS": "ARI", "D-BACKS": "ARI", "DBACKS": "ARI",
    # Colorado Rockies
    "COL": "COL", "COLORADO ROCKIES": "COL", "COLORADO": "COL", "ROCKIES": "COL",
    # Los Angeles Dodgers
    "LAD": "LAD", "LA": "LAD", "LOS ANGELES DODGERS": "LAD", "LA DODGERS": "LAD", "DODGERS": "LAD",
    # San Diego Padres
    "SDG": "SDG", "SD": "SDG", "SDP": "SDG", "SAN DIEGO PADRES": "SDG", "SAN DIEGO": "SDG", "PADRES": "SDG", "PADS": "SDG",
    # San Francisco Giants
    "SFO": "SFO", "SF": "SFO", "SFG": "SFO", "SAN FRANCISCO GIANTS": "SFO", "SAN FRANCISCO": "SFO", "GIANTS": "SFO",
}

# Reverse map: Code -> list of all matching aliases
MLB_CODE_TO_ALIASES = {}
for alias, code in MLB_ALIAS_MAP.items():
    MLB_CODE_TO_ALIASES.setdefault(code, set()).add(alias)


def remove_accents(s: str) -> str:
    if not s:
        return ""
    nfkd = unicodedata.normalize("NFKD", s)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def normalize_mlb_team(name: str) -> str:
    """
    Normalizes any MLB team string (code, full name, nickname, city)
    to Betsy's canonical 3-letter code.
    Returns original stripped string if no match found.
    """
    if not name:
        return ""
    cleaned = remove_accents(str(name).strip())
    upper = cleaned.upper()

    # Direct alias lookup
    if upper in MLB_ALIAS_MAP:
        return MLB_ALIAS_MAP[upper]

    # Clean punctuation and check again
    stripped = re.sub(r"[^A-Z0-9\s]", "", upper).strip()
    if stripped in MLB_ALIAS_MAP:
        return MLB_ALIAS_MAP[stripped]

    # Substring / mascot search against canonical teams
    for code, full_name in MLB_CODE_TO_FULL_NAME.items():
        fn_upper = full_name.upper()
        if fn_upper in upper or upper in fn_upper:
            return code
        # Check mascot (e.g. "Tigers" in "Detroit Tigers")
        mascot = fn_upper.split()[-1]
        if mascot == upper or re.search(r"\b" + re.escape(mascot) + r"\b", upper):
            return code

    return cleaned


def mlb_code_to_full_name(code_or_name: str) -> str:
    """
    Returns the official full franchise name for a code or alias.
    """
    code = normalize_mlb_team(code_or_name)
    return MLB_CODE_TO_FULL_NAME.get(code, code_or_name)


def mlb_team_aliases(code_or_name: str) -> list[str]:
    """
    Returns list of all recognized aliases for SQL IN / ANY matching.
    Includes the canonical code and full name.
    """
    code = normalize_mlb_team(code_or_name)
    aliases = MLB_CODE_TO_ALIASES.get(code, set())
    res = set(aliases)
    res.add(code)
    if code in MLB_CODE_TO_FULL_NAME:
        res.add(MLB_CODE_TO_FULL_NAME[code])
        res.add(MLB_CODE_TO_FULL_NAME[code].upper())
    return sorted(list(res))


def is_mlb_sport(sport: str) -> bool:
    if not sport:
        return False
    return str(sport).strip().upper() in ("MLB", "BASEBALL")
