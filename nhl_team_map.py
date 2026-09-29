#!/usr/bin/env python3
"""
nhl_team_map.py
===============
Canonical NHL team franchise names and alias mapping for Betsy.
Guarantees consistency across DraftKings, Circa, BetMGM, Pikkit, SharpAPI,
and database deduplication routines.

Canonical naming convention in sports.data:
- Single-word cities/states: Anaheim, Boston, Buffalo, Calgary, Carolina,
  Chicago, Colorado, Columbus, Dallas, Detroit, Edmonton, Florida,
  Minnesota, Montreal, Nashville, Ottawa, Philadelphia, Pittsburgh,
  Seattle, Toronto, Utah, Vancouver, Vegas, Washington, Winnipeg, Arizona.
- Multi-word franchises: NY Rangers, NY Islanders, New Jersey,
  Los Angeles, San Jose, St. Louis, Tampa Bay.
"""

import re
import unicodedata

# Canonical team names used in sports.data
NHL_CANONICAL_TEAMS = {
    "Anaheim",
    "Boston",
    "Buffalo",
    "Calgary",
    "Carolina",
    "Chicago",
    "Colorado",
    "Columbus",
    "Dallas",
    "Detroit",
    "Edmonton",
    "Florida",
    "Los Angeles",
    "Minnesota",
    "Montreal",
    "Nashville",
    "New Jersey",
    "NY Islanders",
    "NY Rangers",
    "Ottawa",
    "Philadelphia",
    "Pittsburgh",
    "San Jose",
    "Seattle",
    "St. Louis",
    "Tampa Bay",
    "Toronto",
    "Utah",
    "Vancouver",
    "Vegas",
    "Washington",
    "Winnipeg",
    "Arizona",
}

# Mapping from canonical name to full official franchise name
NHL_CANONICAL_TO_FULL_NAME = {
    "Anaheim": "Anaheim Ducks",
    "Boston": "Boston Bruins",
    "Buffalo": "Buffalo Sabres",
    "Calgary": "Calgary Flames",
    "Carolina": "Carolina Hurricanes",
    "Chicago": "Chicago Blackhawks",
    "Colorado": "Colorado Avalanche",
    "Columbus": "Columbus Blue Jackets",
    "Dallas": "Dallas Stars",
    "Detroit": "Detroit Red Wings",
    "Edmonton": "Edmonton Oilers",
    "Florida": "Florida Panthers",
    "Los Angeles": "Los Angeles Kings",
    "Minnesota": "Minnesota Wild",
    "Montreal": "Montreal Canadiens",
    "Nashville": "Nashville Predators",
    "New Jersey": "New Jersey Devils",
    "NY Islanders": "New York Islanders",
    "NY Rangers": "New York Rangers",
    "Ottawa": "Ottawa Senators",
    "Philadelphia": "Philadelphia Flyers",
    "Pittsburgh": "Pittsburgh Penguins",
    "San Jose": "San Jose Sharks",
    "Seattle": "Seattle Kraken",
    "St. Louis": "St. Louis Blues",
    "Tampa Bay": "Tampa Bay Lightning",
    "Toronto": "Toronto Maple Leafs",
    "Utah": "Utah Hockey Club",
    "Vancouver": "Vancouver Canucks",
    "Vegas": "Vegas Golden Knights",
    "Washington": "Washington Capitals",
    "Winnipeg": "Winnipeg Jets",
    "Arizona": "Arizona Coyotes",
}

# Exhaustive alias map: maps every known variation, code, nickname, and city to canonical Betsy name
NHL_ALIAS_MAP = {
    # Anaheim
    "ANA": "Anaheim", "ANAHEIM": "Anaheim", "ANAHEIM DUCKS": "Anaheim", "DUCKS": "Anaheim", "ANA DUCKS": "Anaheim",
    # Boston
    "BOS": "Boston", "BOSTON": "Boston", "BOSTON BRUINS": "Boston", "BRUINS": "Boston", "BOS BRUINS": "Boston",
    # Buffalo
    "BUF": "Buffalo", "BUFFALO": "Buffalo", "BUFFALO SABRES": "Buffalo", "SABRES": "Buffalo", "BUF SABRES": "Buffalo",
    # Calgary
    "CGY": "Calgary", "CALGARY": "Calgary", "CALGARY FLAMES": "Calgary", "FLAMES": "Calgary", "CGY FLAMES": "Calgary",
    # Carolina
    "CAR": "Carolina", "CAROLINA": "Carolina", "CAROLINA HURRICANES": "Carolina", "HURRICANES": "Carolina", "CANES": "Carolina", "CAR HURRICANES": "Carolina",
    # Chicago
    "CHI": "Chicago", "CHICAGO": "Chicago", "CHICAGO BLACKHAWKS": "Chicago", "BLACKHAWKS": "Chicago", "HAWKS": "Chicago", "CHI BLACKHAWKS": "Chicago",
    # Colorado
    "COL": "Colorado", "COLORADO": "Colorado", "COLORADO AVALANCHE": "Colorado", "AVALANCHE": "Colorado", "AVS": "Colorado", "COL AVALANCHE": "Colorado",
    # Columbus
    "CBJ": "Columbus", "COLUMBUS": "Columbus", "COLUMBUS BLUE JACKETS": "Columbus", "BLUE JACKETS": "Columbus", "JACKETS": "Columbus", "CBJ BLUE JACKETS": "Columbus",
    # Dallas
    "DAL": "Dallas", "DALLAS": "Dallas", "DALLAS STARS": "Dallas", "STARS": "Dallas", "DAL STARS": "Dallas",
    # Detroit
    "DET": "Detroit", "DETROIT": "Detroit", "DETROIT RED WINGS": "Detroit", "RED WINGS": "Detroit", "REDWINGS": "Detroit", "DET RED WINGS": "Detroit",
    # Edmonton
    "EDM": "Edmonton", "EDMONTON": "Edmonton", "EDMONTON OILERS": "Edmonton", "OILERS": "Edmonton", "EDM OILERS": "Edmonton",
    # Florida
    "FLA": "Florida", "FLORIDA": "Florida", "FLORIDA PANTHERS": "Florida", "PANTHERS": "Florida", "FLA PANTHERS": "Florida",
    # Los Angeles
    "LAK": "Los Angeles", "LA": "Los Angeles", "LOS ANGELES": "Los Angeles", "LOS ANGELES KINGS": "Los Angeles", "LA KINGS": "Los Angeles", "L.A. KINGS": "Los Angeles", "KINGS": "Los Angeles",
    # Minnesota
    "MIN": "Minnesota", "MINNESOTA": "Minnesota", "MINNESOTA WILD": "Minnesota", "WILD": "Minnesota", "MIN WILD": "Minnesota",
    # Montreal
    "MTL": "Montreal", "MONTREAL": "Montreal", "MONTREAL CANADIENS": "Montreal", "CANADIENS": "Montreal", "HABS": "Montreal", "MTL CANADIENS": "Montreal",
    # Nashville
    "NSH": "Nashville", "NASHVILLE": "Nashville", "NASHVILLE PREDATORS": "Nashville", "PREDATORS": "Nashville", "PREDS": "Nashville", "NSH PREDATORS": "Nashville",
    # New Jersey
    "NJD": "New Jersey", "NJ": "New Jersey", "NEW JERSEY": "New Jersey", "NEW JERSEY DEVILS": "New Jersey", "NJ DEVILS": "New Jersey", "N.J. DEVILS": "New Jersey", "NJD DEVILS": "New Jersey", "DEVILS": "New Jersey",
    # New York Islanders
    "NYI": "NY Islanders", "NEW YORK ISLANDERS": "NY Islanders", "NY ISLANDERS": "NY Islanders", "N.Y. ISLANDERS": "NY Islanders", "ISLANDERS": "NY Islanders",
    # New York Rangers
    "NYR": "NY Rangers", "NEW YORK RANGERS": "NY Rangers", "NY RANGERS": "NY Rangers", "N.Y. RANGERS": "NY Rangers", "RANGERS": "NY Rangers",
    # Ottawa
    "OTT": "Ottawa", "OTTAWA": "Ottawa", "OTTAWA SENATORS": "Ottawa", "SENATORS": "Ottawa", "SENS": "Ottawa", "OTT SENATORS": "Ottawa",
    # Philadelphia
    "PHI": "Philadelphia", "PHILADELPHIA": "Philadelphia", "PHILADELPHIA FLYERS": "Philadelphia", "FLYERS": "Philadelphia", "PHI FLYERS": "Philadelphia",
    # Pittsburgh
    "PIT": "Pittsburgh", "PITTSBURGH": "Pittsburgh", "PITTSBURGH PENGUINS": "Pittsburgh", "PENGUINS": "Pittsburgh", "PENS": "Pittsburgh", "PIT PENGUINS": "Pittsburgh",
    # San Jose
    "SJS": "San Jose", "SJ": "San Jose", "SAN JOSE": "San Jose", "SAN JOSE SHARKS": "San Jose", "SJ SHARKS": "San Jose", "S.J. SHARKS": "San Jose", "SHARKS": "San Jose",
    # Seattle
    "SEA": "Seattle", "SEATTLE": "Seattle", "SEATTLE KRAKEN": "Seattle", "KRAKEN": "Seattle", "SEA KRAKEN": "Seattle",
    # St. Louis
    "STL": "St. Louis", "ST. LOUIS": "St. Louis", "ST LOUIS": "St. Louis", "SAINT LOUIS": "St. Louis", "ST. LOUIS BLUES": "St. Louis", "ST LOUIS BLUES": "St. Louis", "SAINT LOUIS BLUES": "St. Louis", "STL BLUES": "St. Louis", "BLUES": "St. Louis",
    # Tampa Bay
    "TB": "Tampa Bay", "TAM": "Tampa Bay", "TBL": "Tampa Bay", "TAMPA BAY": "Tampa Bay", "TAMPA BAY LIGHTNING": "Tampa Bay", "TB LIGHTNING": "Tampa Bay", "T.B. LIGHTNING": "Tampa Bay", "LIGHTNING": "Tampa Bay",
    # Toronto
    "TOR": "Toronto", "TORONTO": "Toronto", "TORONTO MAPLE LEAFS": "Toronto", "MAPLE LEAFS": "Toronto", "LEAFS": "Toronto", "TOR MAPLE LEAFS": "Toronto",
    # Utah
    "UTA": "Utah", "UTAH": "Utah", "UTAH HOCKEY CLUB": "Utah", "UTAH MAMMOTH": "Utah", "MAMMOTH": "Utah",
    # Vancouver
    "VAN": "Vancouver", "VANCOUVER": "Vancouver", "VANCOUVER CANUCKS": "Vancouver", "CANUCKS": "Vancouver", "VAN CANUCKS": "Vancouver",
    # Vegas
    "VEG": "Vegas", "VGK": "Vegas", "VEGAS": "Vegas", "VEGAS GOLDEN KNIGHTS": "Vegas", "GOLDEN KNIGHTS": "Vegas", "KNIGHTS": "Vegas", "VGK GOLDEN KNIGHTS": "Vegas",
    # Washington
    "WAS": "Washington", "WSH": "Washington", "WASHINGTON": "Washington", "WASHINGTON CAPITALS": "Washington", "CAPITALS": "Washington", "CAPS": "Washington", "WSH CAPITALS": "Washington",
    # Winnipeg
    "WPG": "Winnipeg", "WINNIPEG": "Winnipeg", "WINNIPEG JETS": "Winnipeg", "JETS": "Winnipeg", "WPG JETS": "Winnipeg",
    # Arizona (historical)
    "ARI": "Arizona", "ARIZONA": "Arizona", "ARIZONA COYOTES": "Arizona", "COYOTES": "Arizona",
}

# Precompute reverse map: canonical team -> set of uppercase aliases
NHL_CANONICAL_TO_ALIASES = {}
for alias, canon in NHL_ALIAS_MAP.items():
    NHL_CANONICAL_TO_ALIASES.setdefault(canon, set()).add(alias)


def remove_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))


def normalize_nhl_team(team_name: str) -> str:
    """
    Normalizes any NHL team input (full name, city, mascot, code, abbreviation)
    to the canonical Betsy sports.data name.
    """
    if not team_name:
        return ""

    cleaned = remove_accents(team_name).strip()
    # Normalize internal whitespace
    cleaned = re.sub(r"\s+", " ", cleaned)

    # Direct canonical match
    if cleaned in NHL_CANONICAL_TEAMS:
        return cleaned

    upper = cleaned.upper()
    if upper in NHL_ALIAS_MAP:
        return NHL_ALIAS_MAP[upper]

    # Strip punctuation and check again
    stripped = re.sub(r"[^A-Z0-9\s]", "", upper).strip()
    stripped = re.sub(r"\s+", " ", stripped)
    if stripped in NHL_ALIAS_MAP:
        return NHL_ALIAS_MAP[stripped]

    # Specific multi-word checks
    if "RANGERS" in upper:
        return "NY Rangers"
    if "ISLANDERS" in upper:
        return "NY Islanders"
    if "DEVILS" in upper or "NEW JERSEY" in upper:
        return "New Jersey"
    if "KINGS" in upper or "LOS ANGELES" in upper:
        return "Los Angeles"
    if "SHARKS" in upper or "SAN JOSE" in upper:
        return "San Jose"
    if "BLUES" in upper or "ST LOUIS" in stripped or "ST. LOUIS" in upper or "SAINT LOUIS" in upper:
        return "St. Louis"
    if "LIGHTNING" in upper or "TAMPA BAY" in upper:
        return "Tampa Bay"
    if "MAMMOTH" in upper or "UTAH" in upper:
        return "Utah"

    # Substring / mascot search against canonical teams
    for canon, full_name in NHL_CANONICAL_TO_FULL_NAME.items():
        fn_upper = full_name.upper()
        if fn_upper in upper or upper in fn_upper:
            return canon
        mascot = fn_upper.split()[-1]
        if mascot == upper or re.search(r"\b" + re.escape(mascot) + r"\b", upper):
            return canon

    # Fallback to single-word city if present
    first_word = cleaned.split()[0]
    if first_word in NHL_CANONICAL_TEAMS:
        return first_word

    return cleaned


def nhl_team_aliases(canon_or_name: str) -> list[str]:
    """
    Returns list of all recognized aliases for SQL IN / ANY matching.
    Includes the canonical name, full franchise name, and all aliases.
    """
    canon = normalize_nhl_team(canon_or_name)
    aliases = NHL_CANONICAL_TO_ALIASES.get(canon, set())
    res = set(aliases)
    res.add(canon)
    if canon in NHL_CANONICAL_TO_FULL_NAME:
        full = NHL_CANONICAL_TO_FULL_NAME[canon]
        res.add(full)
        res.add(full.upper())
    return sorted(list(res))


def is_nhl_sport(sport: str) -> bool:
    if not sport:
        return False
    return str(sport).strip().upper() in ("NHL", "HOCKEY")


if __name__ == "__main__":
    test_cases = [
        ("New York Rangers", "NY Rangers"),
        ("NY Rangers", "NY Rangers"),
        ("Boston Bruins", "Boston"),
        ("Boston", "Boston"),
        ("New York Islanders", "NY Islanders"),
        ("NY Islanders", "NY Islanders"),
        ("New Jersey Devils", "New Jersey"),
        ("New Jersey", "New Jersey"),
        ("Los Angeles Kings", "Los Angeles"),
        ("LA Kings", "Los Angeles"),
        ("San Jose Sharks", "San Jose"),
        ("SJ Sharks", "San Jose"),
        ("St. Louis Blues", "St. Louis"),
        ("St Louis Blues", "St. Louis"),
        ("Tampa Bay Lightning", "Tampa Bay"),
        ("Tampa Bay", "Tampa Bay"),
        ("Utah Mammoth", "Utah"),
        ("Utah Hockey Club", "Utah"),
        ("Montreal Canadiens", "Montreal"),
        ("Chicago Blackhawks", "Chicago"),
        ("Toronto Maple Leafs", "Toronto"),
        ("Vegas Golden Knights", "Vegas"),
    ]
    all_passed = True
    for raw, expected in test_cases:
        actual = normalize_nhl_team(raw)
        if actual != expected:
            print(f"FAILED: {raw!r} -> {actual!r} (expected {expected!r})")
            all_passed = False
        else:
            print(f"PASSED: {raw!r} -> {actual!r}")
    if all_passed:
        print("ALL TESTS PASSED!")
