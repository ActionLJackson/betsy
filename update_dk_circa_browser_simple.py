#!/usr/bin/env python3
"""
update_dk_circa_browser_simple.py

Standalone, zero-local-import copy of update_dk_circa_browser.py that ONLY:
1. Reads already-loaded HTML from open Chrome tabs on port 9222 (or from .html / .html.gz files)
   with NO page reloading, NO tab opening/closing, and NO JavaScript execution.
2. Optionally saves the raw HTML as a .html.gz snapshot in selenium/.
3. Parses the HTML with BeautifulSoup and upserts DK & Circa splits into PostgreSQL sports.data.
"""

import argparse
import base64
import datetime as dt
import gzip
import json
import os
import re
import socket
import struct
import sys
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import psycopg2

DB_DSN = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")


# ==============================================================================
# INLINED KICKOFF CUTOFF SQL HELPERS
# ==============================================================================

def kicked_off_sql(alias: str = "", grace_minutes: int = 5) -> str:
    pfx = f"{alias}." if alias else ""
    interval_literal = f"INTERVAL '{int(grace_minutes)} minutes'"
    return (
        f"({pfx}is_final IS TRUE "
        f"OR LOWER(COALESCE({pfx}status, '')) IN ('inprogress', 'live', 'halftime', 'finished', 'closed', 'complete', 'final') "
        f"OR ({pfx}date IS NOT NULL AND {pfx}date::time <> TIME '00:00:00' "
        f"AND {pfx}date <= (NOW() AT TIME ZONE 'America/New_York') + {interval_literal}))"
    )


def freeze_split_col_sql(col: str, new_expr: str, alias: str = "data", grace_minutes: int = 5) -> str:
    ko = kicked_off_sql(alias=alias, grace_minutes=grace_minutes)
    return f"CASE WHEN {ko} THEN {alias}.{col} ELSE {new_expr} END"


# ==============================================================================
# INLINED MLB & NHL TEAM NORMALIZATION
# ==============================================================================

MLB_CODE_TO_FULL_NAME = {
    "BAL": "Baltimore Orioles", "BOS": "Boston Red Sox", "NYY": "New York Yankees",
    "TAM": "Tampa Bay Rays", "TOR": "Toronto Blue Jays", "CWS": "Chicago White Sox",
    "CLE": "Cleveland Guardians", "DET": "Detroit Tigers", "KAN": "Kansas City Royals",
    "MIN": "Minnesota Twins", "HOU": "Houston Astros", "LAA": "Los Angeles Angels",
    "OAK": "Oakland Athletics", "SEA": "Seattle Mariners", "TEX": "Texas Rangers",
    "ATL": "Atlanta Braves", "MIA": "Miami Marlins", "NYM": "New York Mets",
    "PHI": "Philadelphia Phillies", "WAS": "Washington Nationals", "CHC": "Chicago Cubs",
    "CIN": "Cincinnati Reds", "MIL": "Milwaukee Brewers", "PIT": "Pittsburgh Pirates",
    "STL": "St. Louis Cardinals", "ARI": "Arizona Diamondbacks", "COL": "Colorado Rockies",
    "LAD": "Los Angeles Dodgers", "SDG": "San Diego Padres", "SFO": "San Francisco Giants",
}

MLB_ALIAS_MAP = {
    "BAL": "BAL", "BALTIMORE ORIOLES": "BAL", "BALTIMORE": "BAL", "ORIOLES": "BAL", "O'S": "BAL", "OS": "BAL",
    "BOS": "BOS", "BOSTON RED SOX": "BOS", "BOSTON": "BOS", "RED SOX": "BOS", "REDSOX": "BOS", "BOST": "BOS",
    "NYY": "NYY", "NEW YORK YANKEES": "NYY", "NY YANKEES": "NYY", "YANKEES": "NYY", "BRONX BOMBERS": "NYY",
    "TAM": "TAM", "TB": "TAM", "TBR": "TAM", "TAMPA BAY RAYS": "TAM", "TAMPA BAY": "TAM", "TAMPA": "TAM", "RAYS": "TAM", "DEVIL RAYS": "TAM",
    "TOR": "TOR", "TORONTO BLUE JAYS": "TOR", "TORONTO": "TOR", "BLUE JAYS": "TOR", "JAYS": "TOR", "BLUEJAYS": "TOR",
    "CWS": "CWS", "CHW": "CWS", "CHICAGO WHITE SOX": "CWS", "CHICAGO WS": "CWS", "WHITE SOX": "CWS", "WHITESOX": "CWS", "SOX": "CWS",
    "CLE": "CLE", "CLEVELAND GUARDIANS": "CLE", "CLEVELAND INDIANS": "CLE", "CLEVELAND": "CLE", "GUARDIANS": "CLE", "INDIANS": "CLE",
    "DET": "DET", "DETROIT TIGERS": "DET", "DETROIT": "DET", "TIGERS": "DET",
    "KAN": "KAN", "KC": "KAN", "KCR": "KAN", "KANSAS CITY ROYALS": "KAN", "KANSAS CITY": "KAN", "ROYALS": "KAN",
    "MIN": "MIN", "MINNESOTA TWINS": "MIN", "MINNESOTA": "MIN", "TWINS": "MIN",
    "HOU": "HOU", "HOUSTON ASTROS": "HOU", "HOUSTON": "HOU", "ASTROS": "HOU",
    "LAA": "LAA", "LOS ANGELES ANGELS": "LAA", "LA ANGELS": "LAA", "ANGELS": "LAA", "ANA": "LAA", "ANAHEIM ANGELS": "LAA",
    "OAK": "OAK", "ATH": "OAK", "OAKLAND ATHLETICS": "OAK", "ATHLETICS": "OAK", "OAKLAND A'S": "OAK", "OAKLAND AS": "OAK", "A'S": "OAK", "AS": "OAK",
    "SEA": "SEA", "SEATTLE MARINERS": "SEA", "SEATTLE": "SEA", "MARINERS": "SEA", "M'S": "SEA",
    "TEX": "TEX", "TEXAS RANGERS": "TEX", "TEXAS": "TEX", "RANGERS": "TEX",
    "ATL": "ATL", "ATLANTA BRAVES": "ATL", "ATLANTA": "ATL", "BRAVES": "ATL",
    "MIA": "MIA", "MIAMI MARLINS": "MIA", "FLORIDA MARLINS": "MIA", "MIAMI": "MIA", "MARLINS": "MIA",
    "NYM": "NYM", "NEW YORK METS": "NYM", "NY METS": "NYM", "METS": "NYM",
    "PHI": "PHI", "PHILADELPHIA PHILLIES": "PHI", "PHILADELPHIA": "PHI", "PHILLIES": "PHI", "PHILS": "PHI",
    "WAS": "WAS", "WSH": "WAS", "WASHINGTON NATIONALS": "WAS", "WASHINGTON": "WAS", "NATIONALS": "WAS", "NATS": "WAS", "MONTREAL EXPOS": "WAS",
    "CHC": "CHC", "CUB": "CHC", "CHICAGO CUBS": "CHC", "CHICAGO C": "CHC", "CUBS": "CHC",
    "CIN": "CIN", "CINCINNATI REDS": "CIN", "CINCINNATI": "CIN", "REDS": "CIN",
    "MIL": "MIL", "MILWAUKEE BREWERS": "MIL", "MILWAUKEE": "MIL", "BREWERS": "MIL", "CREW": "MIL",
    "PIT": "PIT", "PITTSBURGH PIRATES": "PIT", "PITTSBURGH": "PIT", "PIRATES": "PIT", "BUCS": "PIT",
    "STL": "STL", "ST. LOUIS CARDINALS": "STL", "ST LOUIS CARDINALS": "STL", "SAINT LOUIS CARDINALS": "STL", "ST. LOUIS": "STL", "ST LOUIS": "STL", "CARDINALS": "STL", "CARDS": "STL",
    "ARI": "ARI", "AZ": "ARI", "ARIZONA DIAMONDBACKS": "ARI", "ARIZONA": "ARI", "DIAMONDBACKS": "ARI", "D-BACKS": "ARI", "DBACKS": "ARI",
    "COL": "COL", "COLORADO ROCKIES": "COL", "COLORADO": "COL", "ROCKIES": "COL",
    "LAD": "LAD", "LA": "LAD", "LOS ANGELES DODGERS": "LAD", "LA DODGERS": "LAD", "DODGERS": "LAD",
    "SDG": "SDG", "SD": "SDG", "SDP": "SDG", "SAN DIEGO PADRES": "SDG", "SAN DIEGO": "SDG", "PADRES": "SDG", "PADS": "SDG",
    "SFO": "SFO", "SF": "SFO", "SFG": "SFO", "SAN FRANCISCO GIANTS": "SFO", "SAN FRANCISCO": "SFO", "GIANTS": "SFO",
}

NHL_CANONICAL_TEAMS = {
    "Anaheim", "Boston", "Buffalo", "Calgary", "Carolina", "Chicago", "Colorado",
    "Columbus", "Dallas", "Detroit", "Edmonton", "Florida", "Los Angeles", "Minnesota",
    "Montreal", "Nashville", "New Jersey", "NY Islanders", "NY Rangers", "Ottawa",
    "Philadelphia", "Pittsburgh", "San Jose", "Seattle", "St. Louis", "Tampa Bay",
    "Toronto", "Utah", "Vancouver", "Vegas", "Washington", "Winnipeg", "Arizona",
}

NHL_CANONICAL_TO_FULL_NAME = {
    "Anaheim": "Anaheim Ducks", "Boston": "Boston Bruins", "Buffalo": "Buffalo Sabres",
    "Calgary": "Calgary Flames", "Carolina": "Carolina Hurricanes", "Chicago": "Chicago Blackhawks",
    "Colorado": "Colorado Avalanche", "Columbus": "Columbus Blue Jackets", "Dallas": "Dallas Stars",
    "Detroit": "Detroit Red Wings", "Edmonton": "Edmonton Oilers", "Florida": "Florida Panthers",
    "Los Angeles": "Los Angeles Kings", "Minnesota": "Minnesota Wild", "Montreal": "Montreal Canadiens",
    "Nashville": "Nashville Predators", "New Jersey": "New Jersey Devils", "NY Islanders": "New York Islanders",
    "NY Rangers": "New York Rangers", "Ottawa": "Ottawa Senators", "Philadelphia": "Philadelphia Flyers",
    "Pittsburgh": "Pittsburgh Penguins", "San Jose": "San Jose Sharks", "Seattle": "Seattle Kraken",
    "St. Louis": "St. Louis Blues", "Tampa Bay": "Tampa Bay Lightning", "Toronto": "Toronto Maple Leafs",
    "Utah": "Utah Hockey Club", "Vancouver": "Vancouver Canucks", "Vegas": "Vegas Golden Knights",
    "Washington": "Washington Capitals", "Winnipeg": "Winnipeg Jets", "Arizona": "Arizona Coyotes",
}

NHL_ALIAS_MAP = {
    "ANA": "Anaheim", "ANAHEIM": "Anaheim", "ANAHEIM DUCKS": "Anaheim", "DUCKS": "Anaheim", "ANA DUCKS": "Anaheim",
    "BOS": "Boston", "BOSTON": "Boston", "BOSTON BRUINS": "Boston", "BRUINS": "Boston", "BOS BRUINS": "Boston",
    "BUF": "Buffalo", "BUFFALO": "Buffalo", "BUFFALO SABRES": "Buffalo", "SABRES": "Buffalo", "BUF SABRES": "Buffalo",
    "CGY": "Calgary", "CALGARY": "Calgary", "CALGARY FLAMES": "Calgary", "FLAMES": "Calgary", "CGY FLAMES": "Calgary",
    "CAR": "Carolina", "CAROLINA": "Carolina", "CAROLINA HURRICANES": "Carolina", "HURRICANES": "Carolina", "CANES": "Carolina", "CAR HURRICANES": "Carolina",
    "CHI": "Chicago", "CHICAGO": "Chicago", "CHICAGO BLACKHAWKS": "Chicago", "BLACKHAWKS": "Chicago", "HAWKS": "Chicago", "CHI BLACKHAWKS": "Chicago",
    "COL": "Colorado", "COLORADO": "Colorado", "COLORADO AVALANCHE": "Colorado", "AVALANCHE": "Colorado", "AVS": "Colorado", "COL AVALANCHE": "Colorado",
    "CBJ": "Columbus", "COLUMBUS": "Columbus", "COLUMBUS BLUE JACKETS": "Columbus", "BLUE JACKETS": "Columbus", "JACKETS": "Columbus", "CBJ BLUE JACKETS": "Columbus",
    "DAL": "Dallas", "DALLAS": "Dallas", "DALLAS STARS": "Dallas", "STARS": "Dallas", "DAL STARS": "Dallas",
    "DET": "Detroit", "DETROIT": "Detroit", "DETROIT RED WINGS": "Detroit", "RED WINGS": "Detroit", "REDWINGS": "Detroit", "DET RED WINGS": "Detroit",
    "EDM": "Edmonton", "EDMONTON": "Edmonton", "EDMONTON OILERS": "Edmonton", "OILERS": "Edmonton", "EDM OILERS": "Edmonton",
    "FLA": "Florida", "FLORIDA": "Florida", "FLORIDA PANTHERS": "Florida", "PANTHERS": "Florida", "FLA PANTHERS": "Florida",
    "LAK": "Los Angeles", "LA": "Los Angeles", "LOS ANGELES": "Los Angeles", "LOS ANGELES KINGS": "Los Angeles", "LA KINGS": "Los Angeles", "L.A. KINGS": "Los Angeles", "KINGS": "Los Angeles",
    "MIN": "Minnesota", "MINNESOTA": "Minnesota", "MINNESOTA WILD": "Minnesota", "WILD": "Minnesota", "MIN WILD": "Minnesota",
    "MTL": "Montreal", "MONTREAL": "Montreal", "MONTREAL CANADIENS": "Montreal", "CANADIENS": "Montreal", "HABS": "Montreal", "MTL CANADIENS": "Montreal",
    "NSH": "Nashville", "NASHVILLE": "Nashville", "NASHVILLE PREDATORS": "Nashville", "PREDATORS": "Nashville", "PREDS": "Nashville", "NSH PREDATORS": "Nashville",
    "NJD": "New Jersey", "NJ": "New Jersey", "NEW JERSEY": "New Jersey", "NEW JERSEY DEVILS": "New Jersey", "NJ DEVILS": "New Jersey", "N.J. DEVILS": "New Jersey", "NJD DEVILS": "New Jersey", "DEVILS": "New Jersey",
    "NYI": "NY Islanders", "NEW YORK ISLANDERS": "NY Islanders", "NY ISLANDERS": "NY Islanders", "N.Y. ISLANDERS": "NY Islanders", "ISLANDERS": "NY Islanders",
    "NYR": "NY Rangers", "NEW YORK RANGERS": "NY Rangers", "NY RANGERS": "NY Rangers", "N.Y. RANGERS": "NY Rangers", "RANGERS": "NY Rangers",
    "OTT": "Ottawa", "OTTAWA": "Ottawa", "OTTAWA SENATORS": "Ottawa", "SENATORS": "Ottawa", "SENS": "Ottawa", "OTT SENATORS": "Ottawa",
    "PHI": "Philadelphia", "PHILADELPHIA": "Philadelphia", "PHILADELPHIA FLYERS": "Philadelphia", "FLYERS": "Philadelphia", "PHI FLYERS": "Philadelphia",
    "PIT": "Pittsburgh", "PITTSBURGH": "Pittsburgh", "PITTSBURGH PENGUINS": "Pittsburgh", "PENGUINS": "Pittsburgh", "PENS": "Pittsburgh", "PIT PENGUINS": "Pittsburgh",
    "SJS": "San Jose", "SJ": "San Jose", "SAN JOSE": "San Jose", "SAN JOSE SHARKS": "San Jose", "SJ SHARKS": "San Jose", "S.J. SHARKS": "San Jose", "SHARKS": "San Jose",
    "SEA": "Seattle", "SEATTLE": "Seattle", "SEATTLE KRAKEN": "Seattle", "KRAKEN": "Seattle", "SEA KRAKEN": "Seattle",
    "STL": "St. Louis", "ST. LOUIS": "St. Louis", "ST LOUIS": "St. Louis", "SAINT LOUIS": "St. Louis", "ST. LOUIS BLUES": "St. Louis", "ST LOUIS BLUES": "St. Louis", "SAINT LOUIS BLUES": "St. Louis", "STL BLUES": "St. Louis", "BLUES": "St. Louis",
    "TB": "Tampa Bay", "TAM": "Tampa Bay", "TBL": "Tampa Bay", "TAMPA BAY": "Tampa Bay", "TAMPA BAY LIGHTNING": "Tampa Bay", "TB LIGHTNING": "Tampa Bay", "T.B. LIGHTNING": "Tampa Bay", "LIGHTNING": "Tampa Bay",
    "TOR": "Toronto", "TORONTO": "Toronto", "TORONTO MAPLE LEAFS": "Toronto", "MAPLE LEAFS": "Toronto", "LEAFS": "Toronto", "TOR MAPLE LEAFS": "Toronto",
    "UTA": "Utah", "UTAH": "Utah", "UTAH HOCKEY CLUB": "Utah", "UTAH MAMMOTH": "Utah", "MAMMOTH": "Utah",
    "VAN": "Vancouver", "VANCOUVER": "Vancouver", "VANCOUVER CANUCKS": "Vancouver", "CANUCKS": "Vancouver", "VAN CANUCKS": "Vancouver",
    "VEG": "Vegas", "VGK": "Vegas", "VEGAS": "Vegas", "VEGAS GOLDEN KNIGHTS": "Vegas", "GOLDEN KNIGHTS": "Vegas", "KNIGHTS": "Vegas", "VGK GOLDEN KNIGHTS": "Vegas",
    "WAS": "Washington", "WSH": "Washington", "WASHINGTON": "Washington", "WASHINGTON CAPITALS": "Washington", "CAPITALS": "Washington", "CAPS": "Washington", "WSH CAPITALS": "Washington",
    "WPG": "Winnipeg", "WINNIPEG": "Winnipeg", "WINNIPEG JETS": "Winnipeg", "JETS": "Winnipeg", "WPG JETS": "Winnipeg",
    "ARI": "Arizona", "ARIZONA": "Arizona", "ARIZONA COYOTES": "Arizona", "COYOTES": "Arizona",
}

TEAM_NAME_MAPPING = {
    "Ball ST": "Ball State", "Ohio ST": "Ohio State", "Mississippi ST": "Mississippi State",
    "Kent ST": "Kent State", "Penn ST": "Penn State", "Florida ST": "Florida State",
    "Iowa ST": "Iowa State", "Illinois ST": "Illinois State", "SE Missouri ST": "Southeast Missouri State",
    "Arkansas ST": "Arkansas State", "Kansas ST": "Kansas State", "Morgan ST": "Morgan State",
    "Nicholls ST": "Nicholls State", "Utah ST": "Utah State", "Missouri ST": "Missouri State",
    "Georgia ST": "Georgia State", "Texas ST": "Texas State", "Fresno ST": "Fresno State",
    "Oregon ST": "Oregon State", "Colorado ST": "Colorado State", "Washington ST": "Washington State",
    "Arizona ST": "Arizona State", "Portland ST": "Portland State", "New Mexico ST": "New Mexico State",
    "Weber ST": "Weber State", "Montana ST": "Montana State", "C Conn ST": "Central Connecticut State",
    "Southern Miss": "Southern Mississippi", "UConn": "Connecticut", "UMass": "Massachusetts",
    "UTSA": "UT San Antonio", "LIU": "Long Island University", "SE Louisiana": "Southeastern Louisiana",
    "UTEP": "UT El Paso", "LSU": "Louisiana State", "USC": "Southern California",
    "SMU": "Southern Methodist", "BYU": "Brigham Young", "Albany NY": "Albany", "Ole Miss": "Mississippi",
}


def remove_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))


def normalize_mlb_team(name: str) -> str:
    if not name:
        return ""
    cleaned = remove_accents(str(name).strip())
    upper = cleaned.upper()
    if upper in MLB_ALIAS_MAP:
        return MLB_ALIAS_MAP[upper]
    stripped = re.sub(r"[^A-Z0-9\s]", "", upper).strip()
    if stripped in MLB_ALIAS_MAP:
        return MLB_ALIAS_MAP[stripped]
    for code, full_name in MLB_CODE_TO_FULL_NAME.items():
        fn_upper = full_name.upper()
        if fn_upper in upper or upper in fn_upper:
            return code
        mascot = fn_upper.split()[-1]
        if mascot == upper or re.search(r"\b" + re.escape(mascot) + r"\b", upper):
            return code
    return cleaned


def normalize_nhl_team(team_name: str) -> str:
    if not team_name:
        return ""
    cleaned = re.sub(r"\s+", " ", remove_accents(team_name).strip())
    if cleaned in NHL_CANONICAL_TEAMS:
        return cleaned
    upper = cleaned.upper()
    if upper in NHL_ALIAS_MAP:
        return NHL_ALIAS_MAP[upper]
    stripped = re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9\s]", "", upper).strip())
    if stripped in NHL_ALIAS_MAP:
        return NHL_ALIAS_MAP[stripped]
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
    for canon, full_name in NHL_CANONICAL_TO_FULL_NAME.items():
        fn_upper = full_name.upper()
        if fn_upper in upper or upper in fn_upper:
            return canon
        mascot = fn_upper.split()[-1]
        if mascot == upper or re.search(r"\b" + re.escape(mascot) + r"\b", upper):
            return canon
    first_word = cleaned.split()[0]
    if first_word in NHL_CANONICAL_TEAMS:
        return first_word
    return cleaned


# ==============================================================================
# INLINED DK SPLITS DB & PARSING HELPERS
# ==============================================================================

DK_LINE_SCHEMA_STATEMENTS = (
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_spread_dk double precision;",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_total_dk double precision;",
    "ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS line_moneyline_dk double precision;",
)

_DK_KO = kicked_off_sql(alias="data")

UPSERT_DK_GAME_SQL = f"""
WITH input_row AS (
    SELECT
        %(tickets_spread)s::integer AS tickets_dk,
        %(tickets_total)s::integer AS tickets_dk_t,
        %(tickets_moneyline)s::integer AS tickets_dk_ml,
        %(cash_spread)s::integer AS cash_dk,
        %(cash_total)s::integer AS cash_dk_t,
        %(cash_moneyline)s::integer AS cash_dk_ml,
        %(line_spread)s::double precision AS line_spread_dk,
        %(line_total)s::double precision AS line_total_dk,
        %(line_moneyline)s::double precision AS line_moneyline_dk,
        NULLIF(BTRIM(%(dk_id)s::text), '') AS dk_id,
        BTRIM(%(sport)s::text) AS sport,
        %(game_date)s::date AS game_date,
        BTRIM(%(away_team)s::text) AS away_team,
        BTRIM(%(home_team)s::text) AS home_team,
        NULLIF(regexp_replace(LOWER(BTRIM(%(away_team)s::text)), '[^a-z0-9]+', '', 'g'), '') AS away_norm,
        NULLIF(regexp_replace(LOWER(BTRIM(%(home_team)s::text)), '[^a-z0-9]+', '', 'g'), '') AS home_norm
),
candidate AS (
    SELECT
        d.id,
        d.away_team,
        d.home_team,
        d.dk_id,
        CASE
            WHEN ir.dk_id IS NOT NULL AND d.dk_id = ir.dk_id AND d.date::date = ir.game_date THEN 0
            WHEN ir.dk_id IS NOT NULL AND d.dk_id = ir.dk_id AND ABS(d.date::date - ir.game_date) <= 1 THEN 1
            WHEN d.date::date = ir.game_date AND LOWER(BTRIM(d.away_team)) = LOWER(ir.away_team) AND LOWER(BTRIM(d.home_team)) = LOWER(ir.home_team) THEN 2
            WHEN d.date::date = ir.game_date AND regexp_replace(LOWER(BTRIM(d.away_team)), '[^a-z0-9]+', '', 'g') = ir.away_norm AND regexp_replace(LOWER(BTRIM(d.home_team)), '[^a-z0-9]+', '', 'g') = ir.home_norm THEN 3
            WHEN d.date::date = ir.game_date AND (
                (ir.away_norm IS NOT NULL AND LENGTH(ir.away_norm) >= 4 AND (
                    regexp_replace(LOWER(BTRIM(d.away_team)), '[^a-z0-9]+', '', 'g') LIKE '%%' || ir.away_norm || '%%'
                    OR ir.away_norm LIKE '%%' || regexp_replace(LOWER(BTRIM(d.away_team)), '[^a-z0-9]+', '', 'g') || '%%'
                ))
                AND
                (ir.home_norm IS NOT NULL AND LENGTH(ir.home_norm) >= 4 AND (
                    regexp_replace(LOWER(BTRIM(d.home_team)), '[^a-z0-9]+', '', 'g') LIKE '%%' || ir.home_norm || '%%'
                    OR ir.home_norm LIKE '%%' || regexp_replace(LOWER(BTRIM(d.home_team)), '[^a-z0-9]+', '', 'g') || '%%'
                ))
            ) THEN 4
            WHEN ABS(d.date::date - ir.game_date) <= 1 AND (
                (LOWER(BTRIM(d.away_team)) = LOWER(ir.away_team) AND LOWER(BTRIM(d.home_team)) = LOWER(ir.home_team))
                OR (regexp_replace(LOWER(BTRIM(d.away_team)), '[^a-z0-9]+', '', 'g') = ir.away_norm AND regexp_replace(LOWER(BTRIM(d.home_team)), '[^a-z0-9]+', '', 'g') = ir.home_norm)
                OR (
                    (ir.away_norm IS NOT NULL AND LENGTH(ir.away_norm) >= 4 AND (
                        regexp_replace(LOWER(BTRIM(d.away_team)), '[^a-z0-9]+', '', 'g') LIKE '%%' || ir.away_norm || '%%'
                        OR ir.away_norm LIKE '%%' || regexp_replace(LOWER(BTRIM(d.away_team)), '[^a-z0-9]+', '', 'g') || '%%'
                    ))
                    AND
                    (ir.home_norm IS NOT NULL AND LENGTH(ir.home_norm) >= 4 AND (
                        regexp_replace(LOWER(BTRIM(d.home_team)), '[^a-z0-9]+', '', 'g') LIKE '%%' || ir.home_norm || '%%'
                        OR ir.home_norm LIKE '%%' || regexp_replace(LOWER(BTRIM(d.home_team)), '[^a-z0-9]+', '', 'g') || '%%'
                    ))
                )
            ) THEN 5
            ELSE 99
        END AS match_rank,
        CASE WHEN d.pk_id IS NOT NULL THEN 0 ELSE 1 END AS pk_rank,
        CASE WHEN d.date::time <> TIME '00:00:00' THEN 0 ELSE 1 END AS time_rank,
        ABS(d.date::date - ir.game_date) AS date_distance
    FROM sports.data AS d
    CROSS JOIN input_row AS ir
    WHERE (
        (
            ir.dk_id IS NOT NULL
            AND d.dk_id = ir.dk_id
            AND (
                d.date::date = ir.game_date
                OR (
                    d.date::date BETWEEN ir.game_date - 1 AND ir.game_date + 1
                    AND (
                        (
                            regexp_replace(LOWER(BTRIM(d.away_team)), '[^a-z0-9]+', '', 'g') = ir.away_norm
                            AND regexp_replace(LOWER(BTRIM(d.home_team)), '[^a-z0-9]+', '', 'g') = ir.home_norm
                        )
                        OR (
                            d.date::time = TIME '00:00:00'
                            AND NOT EXISTS (
                                SELECT 1
                                FROM sports.data AS same_day
                                WHERE same_day.id <> d.id
                                  AND same_day.dk_id = ir.dk_id
                                  AND same_day.date::date = ir.game_date
                            )
                        )
                    )
                )
            )
        )
        OR (
            UPPER(COALESCE(d.sport, '')) = UPPER(ir.sport)
            AND (
                d.date::date = ir.game_date
                OR (
                    UPPER(ir.sport) NOT IN ('MLB', 'NBA', 'NHL')
                    AND d.date::date BETWEEN ir.game_date - 1 AND ir.game_date + 1
                )
                OR (
                    UPPER(ir.sport) IN ('MLB', 'NBA', 'NHL')
                    AND d.date::date = ir.game_date + 1
                    AND d.date::time < TIME '05:00:00'
                )
            )
            AND (
                (LOWER(BTRIM(d.away_team)) = LOWER(ir.away_team) AND LOWER(BTRIM(d.home_team)) = LOWER(ir.home_team))
                OR (
                    regexp_replace(LOWER(BTRIM(d.away_team)), '[^a-z0-9]+', '', 'g') = ir.away_norm
                    AND regexp_replace(LOWER(BTRIM(d.home_team)), '[^a-z0-9]+', '', 'g') = ir.home_norm
                )
                OR (
                    ir.away_norm IS NOT NULL AND LENGTH(ir.away_norm) >= 4
                    AND ir.home_norm IS NOT NULL AND LENGTH(ir.home_norm) >= 4
                    AND (
                        regexp_replace(LOWER(BTRIM(d.away_team)), '[^a-z0-9]+', '', 'g') LIKE '%%' || ir.away_norm || '%%'
                        OR ir.away_norm LIKE '%%' || regexp_replace(LOWER(BTRIM(d.away_team)), '[^a-z0-9]+', '', 'g') || '%%'
                    )
                    AND (
                        regexp_replace(LOWER(BTRIM(d.home_team)), '[^a-z0-9]+', '', 'g') LIKE '%%' || ir.home_norm || '%%'
                        OR ir.home_norm LIKE '%%' || regexp_replace(LOWER(BTRIM(d.home_team)), '[^a-z0-9]+', '', 'g') || '%%'
                    )
                )
            )
        )
    )
    ORDER BY match_rank ASC, pk_rank ASC, time_rank ASC, date_distance ASC, d.id ASC
    LIMIT 1
),
updated AS (
    UPDATE sports.data AS data
    SET
        tickets_dk = CASE WHEN NOT {_DK_KO} THEN COALESCE(ir.tickets_dk, data.tickets_dk) ELSE data.tickets_dk END,
        tickets_dk_t = CASE WHEN NOT {_DK_KO} THEN COALESCE(ir.tickets_dk_t, data.tickets_dk_t) ELSE data.tickets_dk_t END,
        tickets_dk_ml = CASE WHEN NOT {_DK_KO} THEN COALESCE(ir.tickets_dk_ml, data.tickets_dk_ml) ELSE data.tickets_dk_ml END,
        cash_dk = CASE WHEN NOT {_DK_KO} THEN COALESCE(ir.cash_dk, data.cash_dk) ELSE data.cash_dk END,
        cash_dk_t = CASE WHEN NOT {_DK_KO} THEN COALESCE(ir.cash_dk_t, data.cash_dk_t) ELSE data.cash_dk_t END,
        cash_dk_ml = CASE WHEN NOT {_DK_KO} THEN COALESCE(ir.cash_dk_ml, data.cash_dk_ml) ELSE data.cash_dk_ml END,
        line_spread_dk = CASE WHEN NOT {_DK_KO} THEN COALESCE(ir.line_spread_dk, data.line_spread_dk) ELSE data.line_spread_dk END,
        line_total_dk = CASE WHEN NOT {_DK_KO} THEN COALESCE(ir.line_total_dk, data.line_total_dk) ELSE data.line_total_dk END,
        line_moneyline_dk = CASE WHEN NOT {_DK_KO} THEN COALESCE(ir.line_moneyline_dk, data.line_moneyline_dk) ELSE data.line_moneyline_dk END,
        dk_id = COALESCE(ir.dk_id, data.dk_id),
        sport = COALESCE(NULLIF(data.sport, ''), ir.sport),
        away_team = CASE
            WHEN LENGTH(ir.away_team) < LENGTH(data.away_team) THEN ir.away_team
            ELSE data.away_team
        END,
        home_team = CASE
            WHEN LENGTH(ir.home_team) < LENGTH(data.home_team) THEN ir.home_team
            ELSE data.home_team
        END,
        date = CASE
            WHEN data.date::date <> ir.game_date AND data.date::time = TIME '00:00:00'
            THEN ir.game_date::timestamp
            ELSE data.date
        END,
        modified_at = CURRENT_TIMESTAMP
    FROM input_row AS ir
    JOIN candidate AS c ON TRUE
    WHERE data.id = c.id
    RETURNING data.id, 'updated'::text AS action
),
archived_tennis_match AS (
    SELECT t.id
    FROM sports.tennis AS t
    CROSS JOIN input_row AS ir
    WHERE UPPER(ir.sport) IN ('TEN', 'TENNIS')
      AND (
          (ir.dk_id IS NOT NULL AND t.dk_id = ir.dk_id AND ABS(t.date::date - ir.game_date) <= 1)
          OR (
              ABS(t.date::date - ir.game_date) <= 1
              AND (
                  (
                      regexp_replace(LOWER(BTRIM(t.away_team)), '[^a-z0-9]+', '', 'g') = ir.away_norm
                      AND regexp_replace(LOWER(BTRIM(t.home_team)), '[^a-z0-9]+', '', 'g') = ir.home_norm
                  )
                  OR (
                      regexp_replace(LOWER(BTRIM(t.away_team)), '[^a-z0-9]+', '', 'g') = ir.home_norm
                      AND regexp_replace(LOWER(BTRIM(t.home_team)), '[^a-z0-9]+', '', 'g') = ir.away_norm
                  )
              )
          )
      )
    ORDER BY ABS(t.date::date - ir.game_date) ASC, t.id ASC
    LIMIT 1
),
updated_archived_tennis AS (
    UPDATE sports.tennis AS t
    SET
        tickets_dk = ir.tickets_dk,
        tickets_dk_t = ir.tickets_dk_t,
        tickets_dk_ml = ir.tickets_dk_ml,
        cash_dk = ir.cash_dk,
        cash_dk_t = ir.cash_dk_t,
        cash_dk_ml = ir.cash_dk_ml,
        line_spread_dk = COALESCE(ir.line_spread_dk, t.line_spread_dk),
        line_total_dk = COALESCE(ir.line_total_dk, t.line_total_dk),
        line_moneyline_dk = COALESCE(ir.line_moneyline_dk, t.line_moneyline_dk),
        dk_id = COALESCE(ir.dk_id, t.dk_id),
        modified_at = CURRENT_TIMESTAMP
    FROM input_row AS ir
    JOIN archived_tennis_match AS atm ON TRUE
    WHERE t.id = atm.id
      AND NOT EXISTS (SELECT 1 FROM updated)
    RETURNING t.id, 'archived_tennis_updated'::text AS action
),
inserted AS (
    INSERT INTO sports.data (
        tickets_dk, tickets_dk_t, tickets_dk_ml,
        cash_dk, cash_dk_t, cash_dk_ml,
        line_spread_dk, line_total_dk, line_moneyline_dk,
        dk_id, sport, date, away_team, home_team
    )
    SELECT
        ir.tickets_dk, ir.tickets_dk_t, ir.tickets_dk_ml,
        ir.cash_dk, ir.cash_dk_t, ir.cash_dk_ml,
        ir.line_spread_dk, ir.line_total_dk, ir.line_moneyline_dk,
        ir.dk_id, ir.sport, ir.game_date::timestamp, ir.away_team, ir.home_team
    FROM input_row AS ir
    WHERE NOT EXISTS (SELECT 1 FROM updated)
      AND NOT EXISTS (SELECT 1 FROM updated_archived_tennis)
    ON CONFLICT (home_team, away_team, date) DO UPDATE
    SET
        tickets_dk = {freeze_split_col_sql('tickets_dk', 'EXCLUDED.tickets_dk')},
        tickets_dk_t = {freeze_split_col_sql('tickets_dk_t', 'EXCLUDED.tickets_dk_t')},
        tickets_dk_ml = {freeze_split_col_sql('tickets_dk_ml', 'EXCLUDED.tickets_dk_ml')},
        cash_dk = {freeze_split_col_sql('cash_dk', 'EXCLUDED.cash_dk')},
        cash_dk_t = {freeze_split_col_sql('cash_dk_t', 'EXCLUDED.cash_dk_t')},
        cash_dk_ml = {freeze_split_col_sql('cash_dk_ml', 'EXCLUDED.cash_dk_ml')},
        line_spread_dk = {freeze_split_col_sql('line_spread_dk', 'COALESCE(EXCLUDED.line_spread_dk, data.line_spread_dk)')},
        line_total_dk = {freeze_split_col_sql('line_total_dk', 'COALESCE(EXCLUDED.line_total_dk, data.line_total_dk)')},
        line_moneyline_dk = {freeze_split_col_sql('line_moneyline_dk', 'COALESCE(EXCLUDED.line_moneyline_dk, data.line_moneyline_dk)')},
        dk_id = COALESCE(EXCLUDED.dk_id, data.dk_id),
        sport = COALESCE(NULLIF(data.sport, ''), EXCLUDED.sport),
        modified_at = CURRENT_TIMESTAMP
    RETURNING id, CASE WHEN xmax = 0 THEN 'inserted' ELSE 'updated' END AS action
)
SELECT id, action FROM updated
UNION ALL
SELECT id, action FROM updated_archived_tennis
UNION ALL
SELECT id, action FROM inserted
LIMIT 1;
"""


def parse_line(text):
    cleaned = re.sub(r"[▲▼]", "", text or "").strip()
    if not cleaned or cleaned in {"-", "--", "N/A", "n/a", "OFF", "off"}:
        return None
    if cleaned.upper().startswith("PK"):
        return 0.0
    match = re.search(r"[+-]?\d+(?:\.\d+)?", cleaned)
    return float(match.group(0)) if match else None


def extract_dk_home_lines(away_cells, home_cells):
    line_spread = parse_line(home_cells[2].get_text(" ", strip=True)) if len(home_cells) > 2 else None
    line_total = parse_line(home_cells[5].get_text(" ", strip=True)) if len(home_cells) > 5 else None
    if line_total is None and len(away_cells) > 5:
        line_total = parse_line(away_cells[5].get_text(" ", strip=True))
    line_moneyline = parse_line(home_cells[8].get_text(" ", strip=True)) if len(home_cells) > 8 else None
    return line_spread, line_total, line_moneyline


def ensure_dk_line_columns(cur):
    cur.execute(
        """
        SELECT count(*) FROM information_schema.columns
        WHERE table_schema = 'sports' AND table_name = 'data'
          AND column_name IN ('line_spread_dk', 'line_total_dk', 'line_moneyline_dk')
        """
    )
    row = cur.fetchone()
    if not row or row[0] < 3:
        for statement in DK_LINE_SCHEMA_STATEMENTS:
            cur.execute(statement)


def parse_vsin_section_date(header_cell, now=None):
    reference_now = now or dt.datetime.now(ZoneInfo("America/New_York"))
    raw_text = " ".join((header_cell.get_text(" ", strip=True) if header_cell else "").split())
    text = re.sub(
        r"\b(\d{1,2})(st|nd|rd|th)\b",
        lambda m: f"{int(m.group(1)):02d}",
        raw_text,
        flags=re.IGNORECASE,
    )
    patterns = (
        (r"([A-Za-z]+,\s+[A-Za-z]{3}\s+\d{2},\s+\d{4})", "%A, %b %d, %Y", True),
        (r"([A-Za-z]+,\s+[A-Za-z]+\s+\d{2},\s+\d{4})", "%A, %B %d, %Y", True),
        (r"([A-Za-z]+,\s+[A-Za-z]{3}\s+\d{2})", "%A, %b %d", False),
        (r"([A-Za-z]+,\s+[A-Za-z]+\s+\d{2})", "%A, %B %d", False),
        (r"([A-Za-z]{3}\s+\d{2},\s+\d{4})", "%b %d, %Y", True),
        (r"([A-Za-z]+\s+\d{2},\s+\d{4})", "%B %d, %Y", True),
        (r"([A-Za-z]{3}\s+\d{2})", "%b %d", False),
        (r"([A-Za-z]+\s+\d{2})", "%B %d", False),
    )
    for pattern, date_format, has_explicit_year in patterns:
        match = re.search(pattern, text)
        if not match:
            continue
        candidate_text = match.group(1)
        try:
            if has_explicit_year:
                return dt.datetime.strptime(candidate_text, date_format).date()
            parsed = dt.datetime.strptime(f"{candidate_text} {reference_now.year}", f"{date_format} %Y").date()
            if (parsed - reference_now.date()).days < -180:
                parsed = parsed.replace(year=reference_now.year + 1)
            elif (parsed - reference_now.date()).days > 250:
                parsed = parsed.replace(year=reference_now.year - 1)
            return parsed
        except ValueError:
            continue
    return reference_now.date()


def upsert_dk_game(
    cur,
    *,
    tickets_spread,
    tickets_total,
    tickets_moneyline,
    cash_spread,
    cash_total,
    cash_moneyline,
    line_spread,
    line_total,
    line_moneyline,
    dk_id,
    sport,
    game_date,
    away_team,
    home_team,
):
    normalized_date = game_date.date() if isinstance(game_date, dt.datetime) else game_date
    cur.execute(
        UPSERT_DK_GAME_SQL,
        {
            "tickets_spread": tickets_spread,
            "tickets_total": tickets_total,
            "tickets_moneyline": tickets_moneyline,
            "cash_spread": cash_spread,
            "cash_total": cash_total,
            "cash_moneyline": cash_moneyline,
            "line_spread": line_spread,
            "line_total": line_total,
            "line_moneyline": line_moneyline,
            "dk_id": None if dk_id in (None, "", "n/a", "N/A") else str(dk_id),
            "sport": sport,
            "game_date": normalized_date,
            "away_team": away_team,
            "home_team": home_team,
        },
    )
    return cur.fetchone()


def parse_perc(text):
    text = re.sub(r"[▲▼]", "", text or "").strip()
    match = re.search(r"(\d+)%", text)
    return int(match.group(1)) if match else 0


def parse_dkid(row):
    btn = row.find("button", class_="sp-act-history")
    if btn and btn.has_attr("data-gamecode"):
        return btn["data-gamecode"]
    btn2 = row.find("button", class_="sp-act-count")
    if btn2 and btn2.has_attr("data-gamecode"):
        return btn2["data-gamecode"]
    return None


def extract_team_name(row):
    cell = row.find("a", class_="sp-team-link") or row.find("td", class_="sp-cell-team")
    if not cell:
        return ""
    cell_copy = BeautifulSoup(str(cell), "html.parser")
    for el in cell_copy.find_all(["button", "span", "img", "svg"]):
        el.extract()
    raw = cell_copy.text.strip()
    return re.sub(r"\s+\d+\s+(?:VSiN\s+)?(?:Pro\s+)?Picks?.*$", "", raw, flags=re.IGNORECASE).strip()


def standardize_team_name(team_name, sport_id):
    if not team_name:
        return ""
    if sport_id in ["NFL", "NBA"]:
        return team_name.split()[-1]
    elif sport_id == "MLB":
        return normalize_mlb_team(team_name)
    elif sport_id == "NHL":
        return normalize_nhl_team(team_name)
    elif sport_id in ["UFC", "MMA"]:
        return team_name.title() if team_name.isupper() else team_name
    else:
        return TEAM_NAME_MAPPING.get(team_name, team_name)


def parse_tab_splits(soup, source, cur, dry_run=False, quiet=True):
    """
    Parses all betting split tables in the BeautifulSoup DOM for DK or CIRCA and upserts into sports.data.
    """
    all_sports_containers = soup.find_all(class_="sp-table-wrap")
    inserted_dk = 0
    updated_dk = 0
    updated_circa = 0
    found_dates = []

    _circa_ko = kicked_off_sql(alias="sports.data")
    circa_query = f"""
        UPDATE sports.data
        SET tickets_circa = CASE WHEN NOT {_circa_ko} THEN COALESCE(%(tickets_circa)s, tickets_circa) ELSE tickets_circa END,
            tickets_circa_t = CASE WHEN NOT {_circa_ko} THEN COALESCE(%(tickets_circa_t)s, tickets_circa_t) ELSE tickets_circa_t END,
            tickets_circa_ml = CASE WHEN NOT {_circa_ko} THEN COALESCE(%(tickets_circa_ml)s, tickets_circa_ml) ELSE tickets_circa_ml END,
            cash_circa = CASE WHEN NOT {_circa_ko} THEN COALESCE(%(cash_circa)s, cash_circa) ELSE cash_circa END,
            cash_circa_t = CASE WHEN NOT {_circa_ko} THEN COALESCE(%(cash_circa_t)s, cash_circa_t) ELSE cash_circa_t END,
            cash_circa_ml = CASE WHEN NOT {_circa_ko} THEN COALESCE(%(cash_circa_ml)s, cash_circa_ml) ELSE cash_circa_ml END,
            circa_id = COALESCE(NULLIF(%(circa_id)s, 'n/a'), circa_id),
            modified_at = CURRENT_TIMESTAMP
        WHERE id = (
            SELECT id
            FROM sports.data
            WHERE (
                (%(circa_id)s IS NOT NULL AND %(circa_id)s != 'n/a' AND (circa_id = %(circa_id)s OR dk_id = %(circa_id)s) AND date::date BETWEEN %(g_date)s::date - 1 AND %(g_date)s::date + 1)
                OR (
                    (date::date = %(g_date)s::date OR (UPPER(%(sport_id)s) IN ('MMA', 'UFC') AND date::date BETWEEN %(g_date)s::date - 1 AND %(g_date)s::date + 1))
                    AND (
                        UPPER(sport) = UPPER(%(sport_id)s)
                        OR LEFT(UPPER(sport), 3) = LEFT(UPPER(%(sport_id)s), 3)
                        OR (UPPER(%(sport_id)s) IN ('MMA', 'UFC') AND UPPER(sport) IN ('MMA', 'UFC'))
                    )
                    AND (
                        (away_team = %(away_team)s AND home_team = %(home_team)s)
                        OR (away_team ILIKE %(away_like)s AND home_team ILIKE %(home_like)s)
                        OR (away_team = %(home_team)s AND home_team = %(away_team)s)
                        OR (away_team ILIKE %(home_like)s AND home_team ILIKE %(away_like)s)
                        OR (REPLACE(LOWER(away_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', '') AND REPLACE(LOWER(home_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', ''))
                        OR (REPLACE(LOWER(away_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', '') AND REPLACE(LOWER(home_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', ''))
                    )
                )
            )
            ORDER BY
                CASE WHEN %(circa_id)s IS NOT NULL AND %(circa_id)s != 'n/a' AND (circa_id = %(circa_id)s OR dk_id = %(circa_id)s) THEN 0 ELSE 1 END,
                CASE WHEN (away_team = %(away_team)s AND home_team = %(home_team)s) THEN 0 ELSE 1 END,
                id ASC
            LIMIT 1
        )
        RETURNING id;
    """

    circa_tennis_query = """
        UPDATE sports.tennis
        SET tickets_circa = %(tickets_circa)s,
            tickets_circa_t = %(tickets_circa_t)s,
            tickets_circa_ml = %(tickets_circa_ml)s,
            cash_circa = %(cash_circa)s,
            cash_circa_t = %(cash_circa_t)s,
            cash_circa_ml = %(cash_circa_ml)s,
            circa_id = COALESCE(NULLIF(%(circa_id)s, 'n/a'), circa_id),
            modified_at = CURRENT_TIMESTAMP
        WHERE id = (
            SELECT id
            FROM sports.tennis
            WHERE (
                (%(circa_id)s IS NOT NULL AND %(circa_id)s != 'n/a' AND (circa_id = %(circa_id)s OR dk_id = %(circa_id)s) AND date::date BETWEEN %(g_date)s::date - 1 AND %(g_date)s::date + 1)
                OR (
                    (date::date = %(g_date)s::date OR abs(date::date - %(g_date)s::date) <= 1)
                    AND (
                        (away_team = %(away_team)s AND home_team = %(home_team)s)
                        OR (away_team ILIKE %(away_like)s AND home_team ILIKE %(home_like)s)
                        OR (away_team = %(home_team)s AND home_team = %(away_team)s)
                        OR (away_team ILIKE %(home_like)s AND home_team ILIKE %(away_like)s)
                        OR (REPLACE(LOWER(away_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', '') AND REPLACE(LOWER(home_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', ''))
                        OR (REPLACE(LOWER(away_team), ' ', '') = REPLACE(LOWER(%(home_team)s), ' ', '') AND REPLACE(LOWER(home_team), ' ', '') = REPLACE(LOWER(%(away_team)s), ' ', ''))
                    )
                )
            )
            ORDER BY
                CASE WHEN %(circa_id)s IS NOT NULL AND %(circa_id)s != 'n/a' AND (circa_id = %(circa_id)s OR dk_id = %(circa_id)s) THEN 0 ELSE 1 END,
                CASE WHEN (away_team = %(away_team)s AND home_team = %(home_team)s) THEN 0 ELSE 1 END,
                id ASC
            LIMIT 1
        )
        RETURNING id;
    """

    for container in all_sports_containers:
        table = container.find("table", class_="sp-table")
        if not table:
            continue

        for thead in table.find_all("thead"):
            tbody = thead.find_next_sibling("tbody")
            if not tbody:
                continue

            sport_th = thead.find("th", class_="sp-sport-name") or thead.find("th")
            if not sport_th:
                continue

            sport_id = "ALL"
            try:
                link = sport_th.find("a")
                sport_id = (link.text if link else sport_th.text).split("-")[0].strip()
                date_val = parse_vsin_section_date(sport_th)
            except Exception:
                date_val = dt.datetime.now(ZoneInfo("America/New_York")).date()

            up_sport = (sport_id or "").upper()
            if up_sport == "MMA":
                sport_id = "UFC"
            elif up_sport == "TENNIS":
                sport_id = "TEN"
            elif up_sport in ("EURO", "EUROLEAGUE"):
                sport_id = "EUR"
            elif up_sport in ("EPL", "UCL", "UEL", "MLS", "LALIGA", "LIGA", "SERIEA", "SERA", "BUND", "LIGUE1", "SOCCER"):
                sport_id = "SOC"

            if (sport_id or "").upper() in ("BOX", "BOXING", "CBASE"):
                continue

            g_date = date_val.date() if isinstance(date_val, dt.datetime) else date_val
            found_dates.append(g_date)

            all_rows = tbody.find_all("tr", class_="sp-row")
            for i in range(0, len(all_rows), 2):
                if i + 1 >= len(all_rows):
                    break
                try:
                    away_row = all_rows[i]
                    home_row = all_rows[i + 1]
                    away_data = away_row.find_all("td")
                    home_data = home_row.find_all("td")
                    if len(away_data) < 11:
                        continue

                    gameid = parse_dkid(away_row) or parse_dkid(home_row)
                    away_team_raw = extract_team_name(away_row)
                    home_team_raw = extract_team_name(home_row)
                    if not away_team_raw or not home_team_raw:
                        continue

                    away_team = standardize_team_name(away_team_raw, sport_id)
                    home_team = standardize_team_name(home_team_raw, sport_id)

                    handle_rl = parse_perc(away_data[3].text)
                    tickets_rl = parse_perc(away_data[4].text)
                    handle_total = parse_perc(away_data[6].text)
                    tickets_total = parse_perc(away_data[7].text)
                    handle_ml = parse_perc(away_data[9].text)
                    tickets_ml = parse_perc(away_data[10].text)

                    if source == "DK":
                        line_spread, line_total, line_moneyline = extract_dk_home_lines(away_data, home_data)
                        if not dry_run:
                            result = upsert_dk_game(
                                cur,
                                tickets_spread=tickets_rl,
                                tickets_total=tickets_total,
                                tickets_moneyline=tickets_ml,
                                cash_spread=handle_rl,
                                cash_total=handle_total,
                                cash_moneyline=handle_ml,
                                line_spread=line_spread,
                                line_total=line_total,
                                line_moneyline=line_moneyline,
                                dk_id=gameid,
                                sport=sport_id,
                                game_date=g_date,
                                away_team=away_team,
                                home_team=home_team,
                            )
                            if result:
                                if result[1] in ("insert", "inserted"):
                                    inserted_dk += 1
                                    if not quiet:
                                        print(f"  [DK Insert] {sport_id}: {away_team} @ {home_team} (ID: {result[0]}, dk_id: {gameid})")
                                else:
                                    updated_dk += 1
                                    if not quiet:
                                        print(f"  [DK Update] {sport_id}: {away_team} @ {home_team} (ID: {result[0]}, dk_id: {gameid})")
                    else:  # CIRCA
                        circa_params = {
                            "tickets_circa": tickets_rl,
                            "tickets_circa_t": tickets_total,
                            "tickets_circa_ml": tickets_ml,
                            "cash_circa": handle_rl,
                            "cash_circa_t": handle_total,
                            "cash_circa_ml": handle_ml,
                            "circa_id": gameid,
                            "g_date": g_date,
                            "sport_id": sport_id,
                            "away_team": away_team,
                            "home_team": home_team,
                            "away_like": f"%{away_team}%",
                            "home_like": f"%{home_team}%",
                        }
                        if not dry_run:
                            cur.execute(circa_query, circa_params)
                            if cur.rowcount > 0:
                                updated_circa += 1
                                if not quiet:
                                    print(f"  [Circa Update] {sport_id}: {away_team} @ {home_team} (circa_id: {gameid})")
                            elif (sport_id or "").upper() in ("TEN", "TENNIS"):
                                cur.execute(circa_tennis_query, circa_params)
                                if cur.rowcount > 0:
                                    updated_circa += 1
                                    if not quiet:
                                        print(f"  [Circa Tennis Archive Update] {sport_id}: {away_team} @ {home_team} (circa_id: {gameid})")
                except Exception:
                    continue

    return {
        "inserted_dk": inserted_dk,
        "updated_dk": updated_dk,
        "updated_circa": updated_circa,
        "dates": [d.isoformat() if hasattr(d, "isoformat") else str(d) for d in found_dates],
    }


def detect_source_from_name_or_html(name_or_url: str, html: str = "", explicit_source: str = "") -> str:
    if explicit_source and explicit_source.upper() in ("DK", "CIRCA"):
        return explicit_source.upper()
    lower = (name_or_url or "").lower()
    if "circa" in lower:
        return "CIRCA"
    if "dk" in lower:
        return "DK"
    if "source=circa" in (html or "").lower():
        return "CIRCA"
    return "DK"


def upsert_from_files(file_paths, explicit_source="", dry_run=False, quiet=True):
    conn = None
    cur = None
    if not dry_run:
        conn = psycopg2.connect(DB_DSN)
        conn.autocommit = True
        cur = conn.cursor()
        ensure_dk_line_columns(cur)

    total_inserted_dk = 0
    total_updated_dk = 0
    total_updated_circa = 0

    for fp in file_paths:
        path = Path(fp)
        if not path.exists():
            print(f"⚠️ File not found: {fp}")
            continue
        if path.name.endswith(".gz") or path.name.endswith(".gzip"):
            with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
                html = f.read()
        else:
            html = path.read_text(encoding="utf-8", errors="replace")

        source = detect_source_from_name_or_html(path.name, html, explicit_source)
        soup = BeautifulSoup(html, "html.parser")
        stats = parse_tab_splits(soup, source, cur, dry_run=dry_run, quiet=quiet)
        total_inserted_dk += stats["inserted_dk"]
        total_updated_dk += stats["updated_dk"]
        total_updated_circa += stats["updated_circa"]
        print(
            f"📂 Processed {path.name} ({source}): "
            f"DK Inserted={stats['inserted_dk']}, DK Updated={stats['updated_dk']}, CIRCA Updated={stats['updated_circa']}"
        )

    if cur:
        cur.close()
    if conn:
        conn.close()

    print(
        f"\n🏁 Finished upserting {len(file_paths)} file(s). "
        f"DK Inserted: {total_inserted_dk} | DK Updated: {total_updated_dk} | CIRCA Updated: {total_updated_circa}"
    )
    return 0


def fetch_outer_html_via_cdp(ws_url: str, timeout: float = 10.0) -> str:
    """
    Fetches document outerHTML directly from Chrome's C++ DOM tree via DevTools
    DOM.getDocument + DOM.getOuterHTML without ChromeDriver and without executing any JS.
    """
    try:
        import websocket  # websocket-client
        ws = websocket.create_connection(ws_url, timeout=timeout)
        try:
            ws.send(json.dumps({"id": 1, "method": "DOM.getDocument", "params": {"depth": 0}}))
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == 1:
                    node_id = msg["result"]["root"]["nodeId"]
                    break
            ws.send(json.dumps({"id": 2, "method": "DOM.getOuterHTML", "params": {"nodeId": node_id}}))
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == 2:
                    return msg["result"]["outerHTML"]
        finally:
            ws.close()
    except ImportError:
        pass

    # Pure Python stdlib WebSocket fallback (zero external dependencies)
    parsed = urllib.parse.urlparse(ws_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 9222
    path = parsed.path or "/"
    key = base64.b64encode(os.urandom(16)).decode("ascii")

    with socket.create_connection((host, port), timeout=timeout) as sock:
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket handshake closed unexpectedly")
            buf += chunk
        _, leftover = buf.split(b"\r\n\r\n", 1)

        def ws_send(payload_str: str):
            data = payload_str.encode("utf-8")
            mask = os.urandom(4)
            header = bytearray([0x81])
            n = len(data)
            if n < 126:
                header.append(0x80 | n)
            elif n < 65536:
                header.append(0x80 | 126)
                header.extend(struct.pack("!H", n))
            else:
                header.append(0x80 | 127)
                header.extend(struct.pack("!Q", n))
            header.extend(mask)
            masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            sock.sendall(bytes(header) + masked)

        rx_buf = bytearray(leftover)

        def read_exact(num_bytes: int) -> bytes:
            while len(rx_buf) < num_bytes:
                chunk = sock.recv(65536)
                if not chunk:
                    raise RuntimeError("WebSocket closed during read")
                rx_buf.extend(chunk)
            out = bytes(rx_buf[:num_bytes])
            del rx_buf[:num_bytes]
            return out

        def ws_recv() -> str:
            while True:
                b1, b2 = read_exact(2)
                opcode = b1 & 0x0F
                masked = bool(b2 & 0x80)
                length = b2 & 0x7F
                if length == 126:
                    length = struct.unpack("!H", read_exact(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", read_exact(8))[0]
                mask_key = read_exact(4) if masked else b""
                payload = read_exact(length)
                if masked:
                    payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
                if opcode == 0x1:
                    return payload.decode("utf-8", errors="replace")

        ws_send(json.dumps({"id": 1, "method": "DOM.getDocument", "params": {"depth": 0}}))
        while True:
            msg = json.loads(ws_recv())
            if msg.get("id") == 1:
                node_id = msg["result"]["root"]["nodeId"]
                break
        ws_send(json.dumps({"id": 2, "method": "DOM.getOuterHTML", "params": {"nodeId": node_id}}))
        while True:
            msg = json.loads(ws_recv())
            if msg.get("id") == 2:
                return msg["result"]["outerHTML"]


def poll_browser_splits_simple(host="127.0.0.1", port=9222, output_dir="selenium", save_gzip=True, dry_run=False, quiet=True):
    """
    Reads already-loaded DOM directly from open betting-splits tabs on host:port
    with NO ChromeDriver, NO reloading, NO tab manipulation, and NO JavaScript execution,
    saves .html.gz snapshots, parses with BeautifulSoup, and upserts to PostgreSQL.
    """
    list_url = f"http://{host}:{port}/json/list"
    try:
        with urllib.request.urlopen(list_url, timeout=5) as resp:
            targets = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        print(f"⚠️ Unable to query Chrome targets on {list_url}: {exc}")
        return 1

    page_targets = [
        t for t in targets
        if t.get("type") == "page"
        and (t.get("url") or "").startswith("http")
        and "betting-splits" in (t.get("url") or "")
        and t.get("webSocketDebuggerUrl")
    ]

    conn = None
    cur = None
    if not dry_run:
        try:
            conn = psycopg2.connect(DB_DSN)
            conn.autocommit = True
            cur = conn.cursor()
            ensure_dk_line_columns(cur)
        except Exception as exc:
            print(f"❌ Database connection error: {exc}", file=sys.stderr)
            return 1

    if save_gzip and not dry_run:
        os.makedirs(output_dir, exist_ok=True)

    now_ny = dt.datetime.now(ZoneInfo("America/New_York"))
    timestamp_str = now_ny.strftime("%Y-%m-%d_%H%M%S")
    today_str = now_ny.strftime("%Y-%m-%d")

    total_inserted_dk = 0
    total_updated_dk = 0
    total_updated_circa = 0
    tabs_processed = 0

    for idx, target in enumerate(page_targets):
        url = target.get("url") or ""
        ws_url = target.get("webSocketDebuggerUrl") or ""
        try:
            html = fetch_outer_html_via_cdp(ws_url, timeout=10.0)
        except Exception as exc:
            print(f"  ⚠️ [Tab {idx+1}] Failed reading DOM from {url}: {exc}")
            continue

        if "sp-table-wrap" not in html and "<table" not in html.lower():
            continue

        parsed_url = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed_url.query)
        source_param = qs.get("source", [""])[0].upper()
        source = "CIRCA" if ("CIRCA" in source_param or "source=circa" in url.lower()) else "DK"

        raw_sport = qs.get("sport", [""])[0].upper()
        raw_league = qs.get("league", [""])[0].strip()
        if raw_sport:
            if raw_sport in ("UFC", "MMA"):
                sport_tag = "ufc"
            elif raw_league:
                sport_tag = f"{raw_sport.lower()}.{raw_league}"
            else:
                sport_tag = raw_sport.lower()
        else:
            sport_tag = "all"

        src_prefix = source.lower()
        if sport_tag == "all":
            archive_filename = f"{src_prefix}-{timestamp_str}.all.html.gz"
            daily_filename = f"{src_prefix}-{today_str}.all.html.gz"
        else:
            archive_filename = f"{src_prefix}-{timestamp_str}-{sport_tag}.html.gz"
            daily_filename = f"{src_prefix}-{today_str}-{sport_tag}.html.gz"

        if save_gzip and not dry_run:
            html_bytes = html.encode("utf-8")
            archive_path = os.path.join(output_dir, archive_filename)
            daily_path = os.path.join(output_dir, daily_filename)
            with gzip.open(archive_path, "wb") as f_gz:
                f_gz.write(html_bytes)
            with gzip.open(daily_path, "wb") as f_gz:
                f_gz.write(html_bytes)

        soup = BeautifulSoup(html, "html.parser")
        stats = parse_tab_splits(soup, source, cur, dry_run=dry_run, quiet=quiet)
        total_inserted_dk += stats["inserted_dk"]
        total_updated_dk += stats["updated_dk"]
        total_updated_circa += stats["updated_circa"]
        tabs_processed += 1
        print(
            f"📂 [Tab {idx+1}] {source} ({sport_tag.upper()}): "
            f"DK Inserted={stats['inserted_dk']}, DK Updated={stats['updated_dk']}, CIRCA Updated={stats['updated_circa']} | {url}"
        )

    if cur:
        cur.close()
    if conn:
        conn.close()

    print(
        f"\n🏁 Finished {tabs_processed} tab(s). "
        f"DK Inserted: {total_inserted_dk} | DK Updated: {total_updated_dk} | CIRCA Updated: {total_updated_circa}"
    )
    return 0


def main():
    parser = argparse.ArgumentParser(
        description="Standalone BeautifulSoup betting-splits upserter (no reloading, no JS, zero local imports)."
    )
    parser.add_argument("files", nargs="*", help="Optional .html or .html.gz files to parse and upsert directly.")
    parser.add_argument("--file", "-f", action="append", default=[], help="Optional .html or .html.gz file path.")
    parser.add_argument("--source", type=str, default="", help="Force source (DK or CIRCA) when parsing from files.")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="Chrome remote debugging host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=9222, help="Chrome remote debugging port (default: 9222).")
    parser.add_argument("--output-dir", type=str, default="selenium", help="Directory for .html.gz snapshots (default: selenium).")
    parser.add_argument("--no-save-gzip", dest="save_gzip", action="store_false", default=True, help="Skip saving .html.gz snapshots.")
    parser.add_argument("--dry-run", action="store_true", help="Parse DOM without modifying DB or writing files.")
    parser.add_argument("--quiet", action="store_true", default=True, help="Suppress per-matchup printouts (default: True).")
    parser.add_argument("--verbose", dest="quiet", action="store_false", help="Print each upserted matchup.")
    args = parser.parse_args()

    all_files = list(args.files) + list(args.file)
    if all_files:
        sys.exit(upsert_from_files(all_files, explicit_source=args.source, dry_run=args.dry_run, quiet=args.quiet))

    sys.exit(
        poll_browser_splits_simple(
            host=args.host,
            port=args.port,
            output_dir=args.output_dir,
            save_gzip=args.save_gzip,
            dry_run=args.dry_run,
            quiet=args.quiet,
        )
    )


if __name__ == "__main__":
    main()
