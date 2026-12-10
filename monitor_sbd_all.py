#!/usr/bin/env python3
"""Import SportsBettingDime betting splits into sports.data across all supported sports."""

import argparse
import glob
import gzip
import json
import os
import sys
import urllib.request
from collections import Counter
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg2

from dk_splits_db import ensure_sbd_split_columns


# Baseball season is over — skip MLB in default SBD scraping (still supported via --sport mlb)
DEFAULT_SPORTS = ["nfl", "nhl", "ncaafb", "nba", "ncaamb"]
SBD_SPORT_ALIASES = {
    "cfb": "ncaafb",
    "ncaaf": "ncaafb",
    "college-football": "ncaafb",
    "cbb": "ncaamb",
    "ncaab": "ncaamb",
    "ncaamb": "ncaamb",
    "college-basketball": "ncaamb",
    "basketball": "nba",
    "nba": "nba",
}
SPORT_TO_DB_SPORTS = {
    "nba": ["NBA"],
    "nfl": ["NFL"],
    "mlb": ["MLB"],
    "nhl": ["NHL"],
    "ncaafb": ["CFB"],
    "cfb": ["CFB"],
    "ncaamb": ["CBB"],
    "ncaab": ["CBB"],
    "cbb": ["CBB"],
}
DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"
EASTERN = ZoneInfo("America/New_York")
TEAM_CODE_MAPPING = {
    "ATH": "OAK",
    "AZ": "ARI",
    "CUB": "CHC",
    "KC": "KAN",
    "SD": "SDG",
    "SF": "SFO",
    "TB": "TAM",
    "WSH": "WAS",
}

from kickoff_cutoff import PREGAME_STATUSES, freeze_split_col_sql, is_kicked_off_py

_SBD_SP_TIX_EXPR = "CASE WHEN candidate.is_inverted AND %(tickets_spread)s IS NOT NULL THEN (100.0 - %(tickets_spread)s) ELSE %(tickets_spread)s END"
_SBD_SP_CASH_EXPR = "CASE WHEN candidate.is_inverted AND %(cash_spread)s IS NOT NULL THEN (100.0 - %(cash_spread)s) ELSE %(cash_spread)s END"
_SBD_ML_TIX_EXPR = "CASE WHEN candidate.is_inverted AND %(tickets_moneyline)s IS NOT NULL THEN (100.0 - %(tickets_moneyline)s) ELSE %(tickets_moneyline)s END"
_SBD_ML_CASH_EXPR = "CASE WHEN candidate.is_inverted AND %(cash_moneyline)s IS NOT NULL THEN (100.0 - %(cash_moneyline)s) ELSE %(cash_moneyline)s END"
_SBD_ARCHIVE_COND = "%(from_saved_file)s IS TRUE AND %(is_pregame)s IS TRUE"

UPDATE_GAME_SQL = f"""
WITH candidate AS (
    SELECT id,
           CASE WHEN %(force_inverted)s IS TRUE
                 OR ((UPPER(away_team) = ANY(%(home_team_aliases)s) OR UPPER(away_team) = %(home_team)s)
                     AND (UPPER(home_team) = ANY(%(away_team_aliases)s) OR UPPER(home_team) = %(away_team)s))
                THEN TRUE ELSE FALSE END AS is_inverted
    FROM sports.data
    WHERE (
            (%(target_id)s IS NOT NULL AND id = %(target_id)s)
         OR (%(sbd_id)s IS NOT NULL AND sbd_id = %(sbd_id)s)
         OR (
              date::date = %(game_date)s::date
          AND (%(db_sports)s::text[] IS NULL OR UPPER(sport) = ANY(%(db_sports)s::text[]))
          AND (
                ((UPPER(away_team) = ANY(%(away_team_aliases)s) OR UPPER(away_team) = %(away_team)s)
                 AND (UPPER(home_team) = ANY(%(home_team_aliases)s) OR UPPER(home_team) = %(home_team)s))
             OR
                ((UPPER(away_team) = ANY(%(home_team_aliases)s) OR UPPER(away_team) = %(home_team)s)
                 AND (UPPER(home_team) = ANY(%(away_team_aliases)s) OR UPPER(home_team) = %(away_team)s))
              )
          AND NOT (id = ANY(%(excluded_ids)s::int[]))
         )
    )
    AND date >= (CURRENT_DATE - COALESCE(%(lookback_days)s, 2) * INTERVAL '1 day')
    AND (
        %(ignore_time_window)s IS TRUE
        OR date <= CURRENT_TIMESTAMP + COALESCE(NULLIF(%(within_minutes)s, -1), 1440) * INTERVAL '1 minute'
    )
    AND (
        %(max_time_diff_seconds)s IS NULL
        OR abs(extract(epoch FROM (date - %(game_time)s::timestamp))) <= %(max_time_diff_seconds)s
    )
    ORDER BY
        CASE WHEN %(target_id)s IS NOT NULL AND id = %(target_id)s THEN 0 ELSE 1 END,
        CASE WHEN %(sbd_id)s IS NOT NULL AND sbd_id = %(sbd_id)s THEN 0 ELSE 1 END,
        id ASC
    LIMIT 1
)
UPDATE sports.data AS target
SET tickets_sbd = COALESCE(({_SBD_SP_TIX_EXPR}), target.tickets_sbd),
    cash_sbd = COALESCE(({_SBD_SP_CASH_EXPR}), target.cash_sbd),
    tickets_sbd_t = COALESCE(%(tickets_total)s, target.tickets_sbd_t),
    cash_sbd_t = COALESCE(%(cash_total)s, target.cash_sbd_t),
    tickets_sbd_ml = COALESCE(({_SBD_ML_TIX_EXPR}), target.tickets_sbd_ml),
    cash_sbd_ml = COALESCE(({_SBD_ML_CASH_EXPR}), target.cash_sbd_ml),
    sbd_id = COALESCE(%(sbd_id)s, target.sbd_id),
    is_neutral_site = CASE
        WHEN candidate.is_inverted AND UPPER(COALESCE(target.sport, '')) NOT IN ('TEN', 'TENNIS', 'UFC', 'MMA', 'BOX', 'BOXING')
        THEN TRUE
        ELSE COALESCE(target.is_neutral_site, FALSE)
    END,
    date = CASE
        WHEN (target.date::time = '00:00:00' OR target.start_time_confirmed IS NOT TRUE)
             AND %(game_time)s::timestamp::time != '00:00:00'
             AND target.date::date = %(game_date)s::date
        THEN %(game_time)s::timestamp
        ELSE target.date
    END,
    start_time_confirmed = CASE
        WHEN (target.date::time = '00:00:00' OR target.start_time_confirmed IS NOT TRUE)
             AND %(game_time)s::timestamp::time != '00:00:00'
             AND target.date::date = %(game_date)s::date
        THEN TRUE
        ELSE target.start_time_confirmed
    END,
    modified_at = CURRENT_TIMESTAMP
FROM candidate
WHERE target.id = candidate.id
RETURNING target.id
"""


TEAM_ALIASES = {
    "ARI": ["ARI", "AZ", "ARZ", "ARIZONA", "CARDINALS", "ARIZONA CARDINALS"],
    "ATL": ["ATL", "ATLANTA", "FALCONS", "ATLANTA FALCONS"],
    "BAL": ["BAL", "BALTIMORE", "RAVENS", "BALTIMORE RAVENS"],
    "BUF": ["BUF", "BUFFALO", "BILLS", "BUFFALO BILLS"],
    "CAR": ["CAR", "CAROLINA", "PANTHERS", "CAROLINA PANTHERS"],
    "CHI": ["CHI", "CHICAGO", "BEARS", "CHICAGO BEARS"],
    "CIN": ["CIN", "CINCINNATI", "BENGALS", "CINCINNATI BENGALS"],
    "CLE": ["CLE", "CLEVELAND", "BROWNS", "CLEVELAND BROWNS"],
    "DAL": ["DAL", "DALLAS", "COWBOYS", "DALLAS COWBOYS"],
    "DEN": ["DEN", "DENVER", "BRONCOS", "DENVER BRONCOS"],
    "DET": ["DET", "DETROIT", "LIONS", "DETROIT LIONS"],
    "GB":  ["GB", "GNB", "GREEN BAY", "PACKERS", "GREEN BAY PACKERS"],
    "HOU": ["HOU", "HOUSTON", "TEXANS", "HOUSTON TEXANS"],
    "IND": ["IND", "INDIANAPOLIS", "COLTS", "INDIANAPOLIS COLTS"],
    "JAX": ["JAX", "JAG", "JACKSONVILLE", "JAGUARS", "JACKSONVILLE JAGUARS"],
    "KAN": ["KAN", "KC", "KANSAS CITY", "CHIEFS", "KANSAS CITY CHIEFS"],
    "LAC": ["LAC", "SD", "SDG", "CHARGERS", "LOS ANGELES CHARGERS", "SAN DIEGO CHARGERS"],
    "LAR": ["LAR", "LA", "RAM", "RAMS", "LOS ANGELES RAMS"],
    "LV":  ["LV", "OAK", "RAI", "RAIDERS", "LAS VEGAS RAIDERS", "OAKLAND RAIDERS"],
    "MIA": ["MIA", "MIAMI", "DOLPHINS", "MIAMI DOLPHINS"],
    "MIN": ["MIN", "MINNESOTA", "VIKINGS", "MINNESOTA VIKINGS"],
    "NE":  ["NE", "NEN", "NEW ENGLAND", "PATRIOTS", "NEW ENGLAND PATRIOTS"],
    "NO":  ["NO", "NOS", "NEW ORLEANS", "SAINTS", "NEW ORLEANS SAINTS"],
    "NYG": ["NYG", "GIANTS", "NEW YORK GIANTS"],
    "NYJ": ["NYJ", "JETS", "NEW YORK JETS"],
    "PHI": ["PHI", "PHILADELPHIA", "EAGLES", "PHILADELPHIA EAGLES"],
    "PIT": ["PIT", "PITTSBURGH", "STEELERS", "PITTSBURGH STEELERS"],
    "SF":  ["SF", "SFO", "SAN FRANCISCO", "49ERS", "SAN FRANCISCO 49ERS", "SAN FRANCISCO GIANTS", "GIANTS"],
    "SEA": ["SEA", "SEATTLE", "SEAHAWKS", "SEATTLE SEAHAWKS"],
    "TB":  ["TB", "TAM", "TAMPA BAY", "BUCCANEERS", "TAMPA BAY BUCCANEERS", "TAMPA BAY RAYS", "RAYS"],
    "TEN": ["TEN", "TENNESSEE", "TITANS", "TENNESSEE TITANS"],
    "WAS": ["WAS", "WSH", "WASHINGTON", "COMMANDERS", "WASH COMMANDERS", "REDSKINS", "FOOTBALL TEAM", "WASHINGTON COMMANDERS", "NATIONALS", "WASHINGTON NATIONALS"],

    "OAK": ["OAK", "ATH", "OAKLAND ATHLETICS", "ATHLETICS", "OAKLAND", "RAIDERS", "LAS VEGAS RAIDERS"],
    "SDG": ["SDG", "SD", "SAN DIEGO PADRES", "PADRES", "SAN DIEGO", "CHARGERS", "LOS ANGELES CHARGERS"],
    "SFO": ["SFO", "SF", "SAN FRANCISCO GIANTS", "GIANTS", "SAN FRANCISCO", "49ERS", "SAN FRANCISCO 49ERS"],
    "TAM": ["TAM", "TB", "TAMPA BAY RAYS", "RAYS", "TAMPA BAY", "BUCCANEERS", "TAMPA BAY BUCCANEERS"],
    "WSH": ["WSH", "WAS", "WASHINGTON NATIONALS", "NATIONALS", "WASHINGTON", "COMMANDERS", "WASH COMMANDERS", "WASHINGTON COMMANDERS"],
}


def get_team_aliases(code):
    normalized = str(code or "").upper().strip()
    aliases = list(TEAM_ALIASES.get(normalized, [normalized]))
    if normalized not in aliases:
        aliases.append(normalized)
    return [a.upper() for a in aliases]


def clean_team_code(code):
    normalized = str(code or "").upper().strip()
    return TEAM_CODE_MAPPING.get(normalized, normalized)


from cfb_team_map import generate_dynamic_cfb_aliases

NHL_TEAM_MAP = {
    "ANA": ["ANAHEIM", "ANAHEIM DUCKS", "DUCKS", "ANA"],
    "BOS": ["BOSTON", "BOSTON BRUINS", "BRUINS", "BOS"],
    "BUF": ["BUFFALO", "BUFFALO SABRES", "SABRES", "BUF"],
    "CGY": ["CALGARY", "CALGARY FLAMES", "FLAMES", "CGY"],
    "CAR": ["CAROLINA", "CAROLINA HURRICANES", "HURRICANES", "CANES", "CAR"],
    "CHI": ["CHICAGO", "CHICAGO BLACKHAWKS", "BLACKHAWKS", "HAWKS", "CHI"],
    "COL": ["COLORADO", "COLORADO AVALANCHE", "AVALANCHE", "AVS", "COL"],
    "CBJ": ["COLUMBUS", "COLUMBUS BLUE JACKETS", "BLUE JACKETS", "JACKETS", "CBJ"],
    "DAL": ["DALLAS", "DALLAS STARS", "STARS", "DAL"],
    "DET": ["DETROIT", "DETROIT RED WINGS", "RED WINGS", "WINGS", "DET"],
    "EDM": ["EDMONTON", "EDMONTON OILERS", "OILERS", "EDM"],
    "FLA": ["FLORIDA", "FLORIDA PANTHERS", "PANTHERS", "CATS", "FLA"],
    "LAK": ["LOS", "LOS ANGELES", "LOS ANGELES KINGS", "LA KINGS", "KINGS", "LA", "LAK"],
    "MIN": ["MINNESOTA", "MINNESOTA WILD", "WILD", "MIN"],
    "MTL": ["MONTREAL", "MONTREAL CANADIENS", "CANADIENS", "HABS", "MTL"],
    "NSH": ["NASHVILLE", "NASHVILLE PREDATORS", "PREDATORS", "PREDS", "NSH"],
    "NJD": ["NEW", "NEW JERSEY", "NEW JERSEY DEVILS", "DEVILS", "NJ", "NJD"],
    "NYI": ["NEW", "NEW YORK ISLANDERS", "NY ISLANDERS", "ISLANDERS", "ISLES", "NYI"],
    "NYR": ["NEW", "NEW YORK RANGERS", "NY RANGERS", "RANGERS", "NYR"],
    "OTT": ["OTTAWA", "OTTAWA SENATORS", "SENATORS", "SENS", "OTT"],
    "PHI": ["PHILADELPHIA", "PHILADELPHIA FLYERS", "FLYERS", "PHI"],
    "PIT": ["PITTSBURGH", "PITTSBURGH PENGUINS", "PENGUINS", "PENS", "PIT"],
    "SJS": ["SAN", "SAN JOSE", "SAN JOSE SHARKS", "SHARKS", "SJ", "SJS"],
    "SEA": ["SEATTLE", "SEATTLE KRAKEN", "KRAKEN", "SEA"],
    "STL": ["ST.", "ST. LOUIS", "ST LOUIS", "ST. LOUIS BLUES", "ST LOUIS BLUES", "BLUES", "STL"],
    "TBL": ["TAMPA", "TAMPA BAY", "TAMPA BAY LIGHTNING", "LIGHTNING", "BOLTS", "TB", "TBL"],
    "TOR": ["TORONTO", "TORONTO MAPLE LEAFS", "MAPLE LEAFS", "LEAFS", "TOR"],
    "UTA": ["UTAH", "UTAH HOCKEY CLUB", "UTAH MAMMOTH", "MAMMOTH", "UTA"],
    "VAN": ["VANCOUVER", "VANCOUVER CANUCKS", "CANUCKS", "VAN"],
    "VGK": ["VEGAS", "VEGAS GOLDEN KNIGHTS", "LAS VEGAS", "GOLDEN KNIGHTS", "KNIGHTS", "VGK"],
    "WSH": ["WASHINGTON", "WASHINGTON CAPITALS", "CAPITALS", "CAPS", "WSH"],
    "WPG": ["WINNIPEG", "WINNIPEG JETS", "JETS", "WPG"],
}

NBA_TEAM_MAP = {
    "ATL": ["ATL", "ATLANTA", "HAWKS", "ATLANTA HAWKS", "ATL HAWKS"],
    "BOS": ["BOS", "BOSTON", "CELTICS", "BOSTON CELTICS", "BOS CELTICS"],
    "BKN": ["BKN", "BRK", "BROOKLYN", "NETS", "BROOKLYN NETS", "BKN NETS", "NJ NETS", "NEW JERSEY NETS"],
    "CHA": ["CHA", "CHO", "CHARLOTTE", "HORNETS", "CHARLOTTE HORNETS", "CHA HORNETS", "BOBCATS"],
    "CHI": ["CHI", "CHICAGO", "BULLS", "CHICAGO BULLS", "CHI BULLS"],
    "CLE": ["CLE", "CLEVELAND", "CAVALIERS", "CAVS", "CLEVELAND CAVALIERS", "CLE CAVALIERS", "CLE CAVS"],
    "DAL": ["DAL", "DALLAS", "MAVERICKS", "MAVS", "DALLAS MAVERICKS", "DAL MAVERICKS", "DAL MAVS"],
    "DEN": ["DEN", "DENVER", "NUGGETS", "DENVER NUGGETS", "DEN NUGGETS"],
    "DET": ["DET", "DETROIT", "PISTONS", "DETROIT PISTONS", "DET PISTONS"],
    "GSW": ["GSW", "GS", "GOLDEN STATE", "WARRIORS", "GOLDEN STATE WARRIORS", "GS WARRIORS", "GSW WARRIORS"],
    "HOU": ["HOU", "HOUSTON", "ROCKETS", "HOUSTON ROCKETS", "HOU ROCKETS"],
    "IND": ["IND", "INDIANA", "PACERS", "INDIANA PACERS", "IND PACERS"],
    "LAC": ["LAC", "LA CLIPPERS", "CLIPPERS", "LOS ANGELES CLIPPERS", "LA", "LOS ANGELES"],
    "LAL": ["LAL", "LA LAKERS", "LAKERS", "LOS ANGELES LAKERS", "LA", "LOS ANGELES"],
    "MEM": ["MEM", "MEMPHIS", "GRIZZLIES", "MEMPHIS GRIZZLIES", "MEM GRIZZLIES"],
    "MIA": ["MIA", "MIAMI", "HEAT", "MIAMI HEAT", "MIA HEAT"],
    "MIL": ["MIL", "MILWAUKEE", "BUCKS", "MILWAUKEE BUCKS", "MIL BUCKS"],
    "MIN": ["MIN", "MINNESOTA", "TIMBERWOLVES", "T-WOLVES", "TWOLVES", "T'WOLVES", "WOLVES", "MINNESOTA TIMBERWOLVES", "MIN TIMBERWOLVES"],
    "NOP": ["NOP", "NO", "NOR", "NEW ORLEANS", "PELICANS", "PELS", "NEW ORLEANS PELICANS", "NO PELICANS", "NOP PELICANS"],
    "NYK": ["NYK", "NY", "NEW YORK", "KNICKS", "NEW YORK KNICKS", "NY KNICKS", "NYK KNICKS"],
    "OKC": ["OKC", "OKLAHOMA CITY", "THUNDER", "OKLAHOMA CITY THUNDER", "OKC THUNDER"],
    "ORL": ["ORL", "ORLANDO", "MAGIC", "ORLANDO MAGIC", "ORL MAGIC"],
    "PHI": ["PHI", "PHILADELPHIA", "76ERS", "SIXERS", "76-ERS", "PHILADELPHIA 76ERS", "PHI 76ERS", "PHI SIXERS"],
    "PHX": ["PHX", "PHO", "PHOENIX", "SUNS", "PHOENIX SUNS", "PHX SUNS", "PHO SUNS"],
    "POR": ["POR", "PORTLAND", "TRAIL BLAZERS", "TRAILBLAZERS", "BLAZERS", "PORTLAND TRAIL BLAZERS", "PORTLAND TRAILBLAZERS", "POR TRAIL BLAZERS", "POR TRAILBLAZERS"],
    "SAC": ["SAC", "SACRAMENTO", "KINGS", "SACRAMENTO KINGS", "SAC KINGS"],
    "SAS": ["SAS", "SA", "SAN ANTONIO", "SPURS", "SAN ANTONIO SPURS", "SA SPURS", "SAS SPURS"],
    "TOR": ["TOR", "TORONTO", "RAPTORS", "TORONTO RAPTORS", "TOR RAPTORS"],
    "UTA": ["UTA", "UTAH", "JAZZ", "UTAH JAZZ", "UTA JAZZ"],
    "WAS": ["WAS", "WSH", "WASHINGTON", "WIZARDS", "WASHINGTON WIZARDS", "WAS WIZARDS", "WSH WIZARDS"],
}


def load_team_translations_map(conn_or_cur):
    """Load persistent translation dictionary from sports.team_translations."""
    try:
        cur = conn_or_cur.cursor() if hasattr(conn_or_cur, "cursor") else conn_or_cur
        cur.execute("SELECT UPPER(sport), raw_name, translated_name FROM sports.team_translations;")
        t_map = {}
        for sp, r_n, t_n in cur.fetchall():
            if r_n and t_n:
                t_map.setdefault((sp, r_n.lower().strip()), set()).add(t_n.strip())
                t_map.setdefault((sp, t_n.lower().strip()), set()).add(r_n.strip())
        return t_map
    except Exception as e:
        print(f"Warning loading team translations: {e}", file=sys.stderr)
        return {}


def extract_competitor_aliases(comp, sport="", translations=None):
    aliases = set()
    raw_abbr = str(comp.get("abbreviation") or comp.get("abbr") or "").strip().upper()
    raw_market = str(comp.get("market") or "").strip()
    abbr = clean_team_code(raw_abbr)
    market = clean_team_code(raw_market)
    name = str(comp.get("name") or "").strip()
    nicknames = str(comp.get("nicknames") or "").strip()
    sport_lower = str(sport or "").lower().strip()

    if raw_abbr:
        aliases.add(raw_abbr)
    if abbr:
        aliases.add(abbr)
        if sport_lower in ("nfl", "football", ""):
            for a in get_team_aliases(abbr):
                aliases.add(a)
    if raw_market:
        aliases.add(raw_market.upper())
    if market:
        aliases.add(market.upper())
        if sport_lower in ("nfl", "football", ""):
            for a in get_team_aliases(market):
                aliases.add(a)
    if name:
        aliases.add(name.upper())
        if " " in name:
            aliases.add(name.replace(" ", "").upper())
        if "-" in name:
            aliases.add(name.replace("-", "").upper())
            aliases.add(name.replace("-", " ").upper())

    if nicknames:
        for nick in nicknames.split(","):
            nick_clean = nick.strip().upper()
            if nick_clean:
                aliases.add(nick_clean)
                if " " in nick_clean:
                    aliases.add(nick_clean.replace(" ", ""))
                if "-" in nick_clean:
                    aliases.add(nick_clean.replace("-", ""))
                    aliases.add(nick_clean.replace("-", " "))

    if market and name:
        aliases.add(f"{market} {name}".upper())
        if " " in name:
            aliases.add(f"{market} {name.replace(' ', '')}".upper())
    if abbr and name:
        aliases.add(f"{abbr} {name}".upper())
        if " " in name:
            aliases.add(f"{abbr} {name.replace(' ', '')}".upper())

    # Common city/region prefixes used by sportsbooks (LA, NY, SF, SD, KC, TB, STL)
    m_upper = market.upper()
    abbr_upper = abbr.upper()
    name_upper = name.upper()

    if "LOS ANGELES" in m_upper or abbr_upper in ("LAA", "LAD", "LAR", "LAC", "LAK", "LAL"):
        aliases.add(f"LA {name}".upper())
    if "NEW YORK" in m_upper or abbr_upper in ("NYM", "NYY", "NYG", "NYJ", "NYR", "NYI", "NYK"):
        aliases.add(f"NY {name}".upper())
    if "SAN FRANCISCO" in m_upper or abbr_upper in ("SF", "SFG", "SFO"):
        aliases.add(f"SF {name}".upper())
    if "SAN DIEGO" in m_upper or abbr_upper in ("SD", "SDP", "SDG"):
        aliases.add(f"SD {name}".upper())
    if "KANSAS CITY" in m_upper or abbr_upper in ("KC", "KAN", "KCR"):
        aliases.add(f"KC {name}".upper())
    if "TAMPA BAY" in m_upper or abbr_upper in ("TB", "TAM", "TBR", "TBL"):
        aliases.add(f"TB {name}".upper())
    if "ST. LOUIS" in m_upper or "ST LOUIS" in m_upper or abbr_upper in ("STL",):
        aliases.add(f"STL {name}".upper())
        aliases.add(f"ST LOUIS {name}".upper())
        aliases.add(f"ST. LOUIS {name}".upper())

    # MLB specific enhancements
    if sport_lower in ("mlb", "baseball"):
        if abbr_upper in ("CWS", "CHW") or "WHITE SOX" in name_upper:
            aliases.update(["CWS", "CHI WHITE SOX", "WHITE SOX"])
        if abbr_upper in ("CHC", "CUB") or "CUBS" in name_upper:
            aliases.update(["CHC", "CHI CUBS", "CUBS"])

    # NHL specific enhancements
    if sport_lower in ("nhl", "hockey"):
        for k, v in NHL_TEAM_MAP.items():
            if abbr_upper == k or any(item in name_upper for item in v) or (m_upper and any(item in m_upper for item in v)):
                for alias_item in v:
                    aliases.add(alias_item.upper())

    # NBA specific enhancements
    if sport_lower in ("nba", "basketball"):
        for k, v in NBA_TEAM_MAP.items():
            if (
                abbr_upper == k
                or name_upper in v
                or (nicknames and any(nick.strip().upper() in v for nick in nicknames.split(",")))
                or any(item in name_upper for item in v if len(item) > 3)
            ):
                for alias_item in v:
                    aliases.add(alias_item.upper())

    # If College Football or College Basketball, generate full dynamic and translation aliases
    if sport_lower in ("ncaafb", "cfb", "ncaaf", "college-football", "ncaamb", "ncaab", "cbb", "college-basketball"):
        for m_val, a_val in ((market, abbr), (raw_market, raw_abbr)):
            if m_val or a_val:
                cfb_aliases = generate_dynamic_cfb_aliases(m_val, name, a_val)
                for a in cfb_aliases:
                    aliases.add(a.upper())

    # Apply database team_translations if available
    if translations:
        db_sport_keys = list(SPORT_TO_DB_SPORTS.get(sport_lower, [sport_lower.upper()]))
        if any(k in ("CFB", "CBB") for k in db_sport_keys):
            for col_sp in ("CFB", "CBB"):
                if col_sp not in db_sport_keys:
                    db_sport_keys.append(col_sp)
        for db_key in db_sport_keys:
            for a in list(aliases):
                for lookup_key in (a.lower(), a.strip()):
                    trans = translations.get((db_key, lookup_key))
                    if trans:
                        if isinstance(trans, (set, list, tuple)):
                            for tv in trans:
                                aliases.add(str(tv).upper())
                        else:
                            aliases.add(str(trans).upper())

    return [a.upper() for a in aliases if a]


def parse_percentage(value):
    if value in (None, ""):
        return None
    try:
        percentage = float(value)
    except (TypeError, ValueError):
        return None
    if 0 < abs(percentage) <= 1:
        percentage *= 100
    return percentage


def event_values(match, within_minutes=300, sport="", translations=None, ignore_time_window=False, lookback_days=2):
    sbd_id = match.get("id")
    competitors = match.get("competitors") or {}
    home = competitors.get("home") or {}
    away = competitors.get("away") or {}
    home_code = clean_team_code(home.get("abbreviation") or home.get("abbr") or home.get("market") or "")
    away_code = clean_team_code(away.get("abbreviation") or away.get("abbr") or away.get("market") or "")

    scheduled = match.get("scheduled")
    if not home_code or not away_code or not scheduled:
        return None

    scheduled_eastern = datetime.fromisoformat(scheduled.replace("Z", "+00:00")).astimezone(EASTERN)
    game_date = scheduled_eastern.date()
    game_time = scheduled_eastern.replace(tzinfo=None)

    if not ignore_time_window:
        # Filter out games that start more than 1 day in the future (or outside within_minutes window)
        now_eastern = datetime.now(EASTERN).replace(tzinfo=None)
        min_time = now_eastern - timedelta(days=lookback_days)

        if within_minutes >= 0:
            max_time = now_eastern + timedelta(minutes=within_minutes)
        else:
            max_time = now_eastern + timedelta(days=1)

        if not (min_time <= game_time <= max_time):
            return None

    splits = match.get("bettingSplits") or {}
    if not splits:
        return None

    away_spread = (splits.get("spread") or {}).get("away") or {}
    over_total = (splits.get("total") or {}).get("over") or {}
    away_moneyline = (splits.get("moneyline") or {}).get("away") or {}

    t_spread = parse_percentage(away_spread.get("betsPercentage"))
    c_spread = parse_percentage(away_spread.get("stakePercentage"))
    t_total = parse_percentage(over_total.get("betsPercentage"))
    c_total = parse_percentage(over_total.get("stakePercentage"))
    t_ml = parse_percentage(away_moneyline.get("betsPercentage"))
    c_ml = parse_percentage(away_moneyline.get("stakePercentage"))

    # Skip non-FBS/non-D1 games with completely empty betting splits (e.g. D2/D3/FCS non-betting games)
    fk = match.get("filter_key") or {}
    is_fbs = bool(fk.get("I-A") or fk.get("NCAA Division I"))
    if (
        t_spread is None
        and c_spread is None
        and t_total is None
        and c_total is None
        and t_ml is None
        and c_ml is None
        and not is_fbs
    ):
        return None

    sbd_status = str(match.get("status") or "").strip().lower()
    is_pregame = bool(
        sbd_status in PREGAME_STATUSES
        and not is_kicked_off_py(game_time, status=sbd_status)
    )

    return {
        "sbd_id": str(sbd_id) if sbd_id else None,
        "away_team": away_code,
        "home_team": home_code,
        "away_team_aliases": extract_competitor_aliases(away, sport=sport, translations=translations),
        "home_team_aliases": extract_competitor_aliases(home, sport=sport, translations=translations),
        "db_sports": SPORT_TO_DB_SPORTS.get(str(sport).lower().strip()),
        "game_date": game_date,
        "game_time": game_time,
        "tickets_spread": t_spread,
        "cash_spread": c_spread,
        "tickets_total": t_total,
        "cash_total": c_total,
        "tickets_moneyline": t_ml,
        "cash_moneyline": c_ml,
        "raw_match": match,
        "lookback_days": lookback_days,
        "ignore_time_window": ignore_time_window,
        "from_saved_file": False,
        "is_pregame": is_pregame,
    }


def fetch_matches(url, timeout):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Betsy betting-splits monitor)"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw_text = response.read().decode("utf-8", errors="ignore").strip()
    if not raw_text or raw_text[0] not in ("{", "["):
        return []
    payload = json.loads(raw_text)
    if isinstance(payload, list):
        return payload
    return (payload.get("data") if isinstance(payload, dict) else None) or []


def save_response_gz(values):
    raw_match = values.get("raw_match")
    if not raw_match:
        return
    # Never overwrite an existing pre-game SBD snapshot once a game has kicked off
    if not values.get("is_pregame", True):
        return
    sbd_id = values.get("sbd_id") or ""
    clean_id = sbd_id.replace("sr:match:", "").replace(":", "_")
    date_str = values["game_date"].strftime("%Y-%m-%d")

    filename = f"sbd-{date_str}-{clean_id}.json.gz" if clean_id else f"sbd-{date_str}.json.gz"
    output_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selenium")
    os.makedirs(output_dir, exist_ok=True)
    output_path = os.path.join(output_dir, filename)

    try:
        with gzip.open(output_path, "wt", encoding="utf-8") as f:
            json.dump(raw_match, f, indent=2)
    except Exception as exc:
        print(f"Warning: Could not save SBD response to {output_path}: {exc}", file=sys.stderr)


def load_saved_sbd_matches(
    restore_days,
    sports_list,
    translations,
    within_minutes=1440,
    live_sbd_ids=None,
    complete_db_sbd_ids=None,
):
    """Load saved selenium/sbd-*.json.gz files to backfill games seeded after SBD dropped them."""
    live_sbd_ids = live_sbd_ids or set()
    complete_db_sbd_ids = complete_db_sbd_ids or set()
    output_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "selenium")
    if not os.path.isdir(output_dir):
        return []

    now_date = datetime.now(EASTERN).date()
    min_date_str = (
        (now_date - timedelta(days=restore_days)).strftime("%Y-%m-%d")
        if restore_days > 0
        else "0000-00-00"
    )
    effective_lookback = restore_days if restore_days > 0 else 3650

    restored = []
    for path in sorted(glob.glob(os.path.join(output_dir, "sbd-*.json.gz"))):
        fname = os.path.basename(path)
        if not fname.startswith("sbd-") or len(fname) < 15:
            continue
        file_date_str = fname[4:14]
        if file_date_str < min_date_str:
            continue
        clean_id = fname[15:].replace(".json.gz", "")
        candidate_sbd_id = f"sr:match:{clean_id}" if clean_id else ""
        if candidate_sbd_id and (candidate_sbd_id in live_sbd_ids or candidate_sbd_id in complete_db_sbd_ids):
            continue
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                raw_match = json.load(f)
        except Exception:
            continue
        raw_sport = str(raw_match.get("league") or "").strip().lower()
        sport = SBD_SPORT_ALIASES.get(raw_sport, raw_sport)
        if sports_list and sport not in sports_list:
            continue
        try:
            vals = event_values(
                raw_match,
                within_minutes=within_minutes,
                sport=sport,
                translations=translations,
                ignore_time_window=True,
                lookback_days=effective_lookback,
            )
            if vals:
                vals["within_minutes"] = within_minutes
                vals["from_saved_file"] = True
                saved_status = str(raw_match.get("status") or "").strip().lower()
                try:
                    file_mtime_et = datetime.fromtimestamp(os.path.getmtime(path), tz=EASTERN).replace(tzinfo=None)
                    saved_before_kickoff = (
                        vals["game_time"].time() == datetime.min.time()
                        or file_mtime_et <= vals["game_time"]
                    )
                except Exception:
                    saved_before_kickoff = False
                vals["is_pregame"] = bool(saved_status in PREGAME_STATUSES and saved_before_kickoff)
                restored.append(vals)
        except Exception:
            continue
    return restored


def main():
    parser = argparse.ArgumentParser(description="Import SportsBettingDime splits across sports.")
    parser.add_argument("--dry-run", action="store_true", help="fetch and parse without updating PostgreSQL")
    parser.add_argument(
        "--all-open",
        action="store_true",
        help="Update all open/non-final games regardless of time window (sets within-minutes to 100000).",
    )
    parser.add_argument(
        "--within-minutes",
        type=int,
        default=1440,
        help="Only update games starting within N minutes (default: 1440 / 24h). Use -1 for games starting within 1 day.",
    )
    parser.add_argument(
        "--sports",
        "--sport",
        type=str,
        default=",".join(DEFAULT_SPORTS),
        help=f"Comma-separated list of SBD sports (default: {','.join(DEFAULT_SPORTS)})",
    )
    parser.add_argument(
        "--restore-saved",
        action="store_true",
        help="Restore/backfill sports.data from saved selenium/sbd-*.json.gz API responses across --restore-days.",
    )
    parser.add_argument(
        "--restore-days",
        type=int,
        default=None,
        help="Number of past days of saved selenium/sbd-*.json.gz files to check (default: 2 on live runs, 14 with --restore-saved, 0 for all).",
    )
    parser.add_argument("--timeout", type=int, default=30, help="HTTP timeout in seconds")
    args = parser.parse_args()

    if args.all_open:
        args.within_minutes = max(args.within_minutes, 100000)

    restore_days = args.restore_days
    if restore_days is None:
        restore_days = 14 if args.restore_saved else 2

    raw_sports_list = [s.strip().lower() for s in args.sports.split(",") if s.strip()]
    sports_list = [SBD_SPORT_ALIASES.get(s, s) for s in raw_sports_list]
    parsed_games = []

    translations = {}
    complete_db_sbd_ids = set()
    try:
        tmp_conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
        translations = load_team_translations_map(tmp_conn)
        with tmp_conn.cursor() as tmp_cur:
            lookback_q = restore_days if restore_days > 0 else 3650
            tmp_cur.execute(
                """
                SELECT sbd_id FROM sports.data
                WHERE sbd_id IS NOT NULL
                  AND tickets_sbd IS NOT NULL
                  AND tickets_sbd_ml IS NOT NULL
                  AND tickets_sbd_t IS NOT NULL
                  AND date >= CURRENT_DATE - (%s * INTERVAL '1 day')
                """,
                (lookback_q,),
            )
            complete_db_sbd_ids = {r[0] for r in tmp_cur.fetchall() if r[0]}
        tmp_conn.close()
    except Exception:
        pass

    for sport in sports_list:
        url = f"https://www.sportsbettingdime.com/wp-json/adpt/v1/{sport}-odds?format=us"
        try:
            matches = fetch_matches(url, args.timeout)
            print(f"Found {len(matches)} total matches in SBD {sport} feed.")
            sport_parsed = 0
            for match in matches:
                try:
                    vals = event_values(match, within_minutes=args.within_minutes, sport=sport, translations=translations)
                    if vals:
                        vals["within_minutes"] = args.within_minutes
                        parsed_games.append(vals)
                        sport_parsed += 1
                except Exception as exc:
                    print(f"Skipping malformed SBD {sport} event: {exc}", file=sys.stderr)
            print(f"  -> {sport_parsed} games starting within target window.")
        except Exception as exc:
            print(f"Error fetching SBD {sport} API: {exc}", file=sys.stderr)

    live_sbd_ids = {v.get("sbd_id") for v in parsed_games if v.get("sbd_id")}
    saved_games = load_saved_sbd_matches(
        restore_days=restore_days,
        sports_list=sports_list,
        translations=translations,
        within_minutes=args.within_minutes,
        live_sbd_ids=live_sbd_ids,
        complete_db_sbd_ids=complete_db_sbd_ids,
    )
    if saved_games:
        if args.restore_saved:
            print(f"Loaded {len(saved_games)} saved SBD response file(s) from selenium/ for restoration.")
        parsed_games.extend(saved_games)

    if args.dry_run:
        print(f"\nDry-run: {len(parsed_games)} games matched within target window:")
        for values in parsed_games:
            print(
                f"[{values.get('sbd_id')}] {values['away_team']} @ {values['home_team']} {values['game_time']}: "
                f"spread {values['tickets_spread']}/{values['cash_spread']}, "
                f"total {values['tickets_total']}/{values['cash_total']}, "
                f"ML {values['tickets_moneyline']}/{values['cash_moneyline']}"
            )
        return 0

    try:
        conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
    except Exception as exc:
        print(f"Unable to connect to sports database: {exc}", file=sys.stderr)
        return 1

    updated = 0
    restored_count = 0
    unmatched = 0
    matchup_counts = Counter(
        (values["game_date"], values["away_team"], values["home_team"])
        for values in parsed_games
    )
    assigned_row_ids = set()

    try:
        conn.autocommit = True
        with conn.cursor() as cursor:
            ensure_sbd_split_columns(cursor)
            for values in parsed_games:
                is_saved = bool(values.get("from_saved_file"))
                if not is_saved:
                    save_response_gz(values)
                matchup_key = (values["game_date"], values["away_team"], values["home_team"])
                values["excluded_ids"] = list(assigned_row_ids)
                values["max_time_diff_seconds"] = 7200 if matchup_counts[matchup_key] > 1 else None
                values["target_id"] = None
                values["force_inverted"] = False
                try:
                    from matchup_dedup_ai import check_matchup_orientation, find_existing_matchup_interchangeable
                    sp_hint = (values.get("db_sports") or [""])[0]
                    if values.get("sbd_id"):
                        cursor.execute(
                            "SELECT id, sport, away_team, home_team FROM sports.data WHERE sbd_id = %s ORDER BY id ASC LIMIT 1",
                            (values["sbd_id"],),
                        )
                        sbd_row = cursor.fetchone()
                        if sbd_row:
                            values["target_id"] = sbd_row[0]
                            ori = check_matchup_orientation(
                                sbd_row[1] or sp_hint,
                                sbd_row[2] or "",
                                sbd_row[3] or "",
                                values.get("away_team") or "",
                                values.get("home_team") or "",
                            )
                            if ori is True:
                                values["force_inverted"] = True
                    if values["target_id"] is None and values.get("game_date") and sp_hint and sp_hint.upper() not in ("TEN", "TENNIS"):
                        gd_s = values["game_date"]
                        if isinstance(gd_s, datetime):
                            gd_s = gd_s.date()
                        elif not hasattr(gd_s, "year"):
                            gd_s = datetime.strptime(str(gd_s)[:10], "%Y-%m-%d").date()
                        ex_s, inv_s = find_existing_matchup_interchangeable(
                            cursor,
                            sport=sp_hint,
                            game_date=gd_s,
                            away_team=str(values.get("away_team") or ""),
                            home_team=str(values.get("home_team") or ""),
                            allow_ai=False,
                        )
                        if ex_s and ex_s["id"] not in assigned_row_ids:
                            values["target_id"] = ex_s["id"]
                            values["force_inverted"] = bool(inv_s)
                except Exception:
                    pass
                cursor.execute(UPDATE_GAME_SQL, values)
                row_ids = [row[0] for row in cursor.fetchall()]
                if row_ids:
                    assigned_row_ids.update(row_ids)
                    updated += len(row_ids)
                    if is_saved:
                        restored_count += len(row_ids)
                        print(f"Restored from saved SBD file: {values['away_team']} @ {values['home_team']} (sbd_id: {values['sbd_id']}): {row_ids}")
                    else:
                        print(f"Updated {values['away_team']} @ {values['home_team']} (sbd_id: {values['sbd_id']}): {row_ids}")
                elif not is_saved:
                    unmatched += 1
                    print(
                        f"No sports.data match for {values['away_team']} @ "
                        f"{values['home_team']} on {values['game_date']}"
                    )
            if updated > 0:
                try:
                    cursor.execute(
                        """
                        CREATE TABLE IF NOT EXISTS sports.source_feed_status (
                            source_key TEXT PRIMARY KEY,
                            last_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            note TEXT
                        );
                        INSERT INTO sports.source_feed_status (source_key, last_updated_at)
                        VALUES ('sbd', NOW())
                        ON CONFLICT (source_key) DO UPDATE SET last_updated_at = NOW();
                        """
                    )
                except Exception as hb_exc:
                    print(f"[sbd] Warning updating source_feed_status: {hb_exc}", file=sys.stderr)
    finally:
        conn.close()

    if restored_count:
        print(f"SBD import complete: {updated} row(s) updated ({restored_count} restored from saved files), {unmatched} live game(s) unmatched.")
    else:
        print(f"SBD import complete: {updated} row(s) updated, {unmatched} game(s) unmatched.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
