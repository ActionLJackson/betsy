#!/usr/bin/env python3
import argparse
import base64
import gzip
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone as tz, timedelta
from pathlib import Path
import requests
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from pikkit_alert_helper import send_pikkit_403_slack_alert
from pikkit_cache import find_cached_response, save_cached_response

REPO_DIR = Path(__file__).resolve().parent
PIKKIT_AES_PASSPHRASE = b"Darh6ZoeVhyLcfi8jAraxoLPouW8DTzoa4UMqFcexVMv8wbgtMyTbKfz3"

import re

from kickoff_cutoff import freeze_split_col_sql

_PK_PROBE_PREGAME = "%(is_pregame_splits)s IS TRUE"


def _pk_split_col_sql(col_name: str, param_expr: str) -> str:
    return freeze_split_col_sql(
        col_name,
        param_expr,
        alias="",
        new_date_expr="%(game_date)s",
        pregame_cond=_PK_PROBE_PREGAME,
        archive_backfill_cond=_PK_PROBE_PREGAME,
        grace_minutes=15,
    )


UPDATE_TARGET_GAME_SQL = f"""
UPDATE sports.data
SET pk_id = %(pk_id)s,
    date = CASE 
        WHEN (date::time = '00:00:00' OR start_time_confirmed IS NOT TRUE) 
             AND %(game_date)s IS NOT NULL AND %(game_date)s::time != '00:00:00' 
        THEN %(game_date)s ELSE date END,
    start_time_confirmed = CASE 
        WHEN %(game_date)s IS NOT NULL AND %(game_date)s::time != '00:00:00' 
        THEN TRUE ELSE start_time_confirmed END,
    tickets_pk = {_pk_split_col_sql("tickets_pk", "%(tickets_pk)s")},
    cash_pk = {_pk_split_col_sql("cash_pk", "%(cash_pk)s")},
    tickets_pk_t = {_pk_split_col_sql("tickets_pk_t", "%(tickets_pk_t)s")},
    cash_pk_t = {_pk_split_col_sql("cash_pk_t", "%(cash_pk_t)s")},
    tickets_pk_ml = {_pk_split_col_sql("tickets_pk_ml", "%(tickets_pk_ml)s")},
    cash_pk_ml = {_pk_split_col_sql("cash_pk_ml", "%(cash_pk_ml)s")},
    total_wagered_pk = {_pk_split_col_sql("total_wagered_pk", "%(total_wagered_pk)s")},
    num_bets_pk = {_pk_split_col_sql("num_bets_pk", "%(num_bets_pk)s")},
    close_spread_pk = COALESCE(%(close_spread_pk)s, close_spread_pk),
    close_total_pk = COALESCE(%(close_total_pk)s, close_total_pk),
    close_ml_pk = COALESCE(NULLIF(%(close_ml_pk)s, 0), close_ml_pk),
    lm_spread_change_pk = {_pk_split_col_sql("lm_spread_change_pk", "%(lm_spread_change_pk)s")},
    lm_total_change_pk = {_pk_split_col_sql("lm_total_change_pk", "%(lm_total_change_pk)s")},
    lm_ml_change_pk = {_pk_split_col_sql("lm_ml_change_pk", "%(lm_ml_change_pk)s")}
WHERE id = %(target_id)s;
"""


def normalize_pikkit_sport(sport):
    sp = str(sport or '').strip().upper()
    if sp in ('CBB', 'NCAAM', 'NCAAB', 'NCAAW', 'WCBB', 'COLLEGE-BASKETBALL', 'COLLEGE_BASKETBALL', 'COLLEGE BASKETBALL'):
        return 'CBB'
    if sp in ('CFB', 'NCAAF', 'NCAAFB', 'COLLEGE-FOOTBALL', 'COLLEGE_FOOTBALL', 'COLLEGE FOOTBALL'):
        return 'CFB'
    if sp in ('TEN', 'TENNIS'):
        return 'TEN'
    if sp in ('SOC', 'SOCCER', 'MLS', 'EPL', 'UCL', 'LALIGA', 'SERIEA', 'BUNDESLIGA', 'LIGUE1', 'WSOC'):
        return 'SOC'
    return sp


def clean_team_tokens(s):
    s = str(s).lower().replace("'", "").replace("’", "").replace('-', ' ').replace('.', ' ') + ' '
    # First normalize Saint schools before 'st ' -> 'state ' runs
    saint_replacements = {
        'mt st marys': 'mount saint marys ',
        'mount st marys': 'mount saint marys ',
        'st marys': 'saint marys ',
        'st johns': 'saint johns ',
        'st josephs': 'saint josephs ',
        'st peters': 'saint peters ',
        'st bonaventure': 'saint bonaventure ',
        'st thomas': 'saint thomas ',
        'st francis': 'saint francis ',
        'st louis': 'saint louis ',
        'st cloud': 'saint cloud ',
        'st leo': 'saint leo ',
    }
    for k, v in saint_replacements.items():
        s = re.sub(r'\b' + re.escape(k), v, s)

    replacements = {
        'texas san antonio': 'utsa',
        'texas-san antonio': 'utsa',
        'tx san antonio': 'utsa',
        'ut san antonio': 'utsa',
        'texas el paso': 'utep',
        'tx el paso': 'utep',
        'ut el paso': 'utep',
        'southern u': 'southern',
        'southern university': 'southern',
        'ul monroe': 'la monroe',
        'louisiana monroe': 'la monroe',
        'ul lafayette': 'la lafayette',
        'louisiana lafayette': 'la lafayette',
        'uconn': 'connecticut ',
        'smu': 'southern methodist ',
        'uic': 'illinois chicago ',
        'byu': 'brigham young ',
        'lsu': 'louisiana state ',
        'usc': 'southern california ',
        'ucf': 'central florida ',
        'vcu': 'virginia commonwealth ',
        'tcu': 'texas christian ',
        'uab': 'alabama birmingham ',
        'fiu': 'florida international ',
        'florida intl': 'florida international ',
        'fgcu': 'florida gulf coast ',
        'fl gulf coast': 'florida gulf coast ',
        'liu': 'long island ',
        'umkc': 'missouri kansas city ',
        'unlv': 'nevada las vegas ',
        'ipfw': 'purdue fort wayne ',
        'pfw': 'purdue fort wayne ',
        'fort wayne': 'purdue fort wayne ',
        'siue': 'southern illinois edwardsville ',
        'siu edwardsville': 'southern illinois edwardsville ',
        'utrgv': 'texas rio grande valley ',
        'njit': 'new jersey tech ',
        'umbc': 'maryland baltimore county ',
        'umass': 'massachusetts ',
        'ualbany': 'albany ',
        'upenn': 'pennsylvania ',
        'cal baptist': 'california baptist ',
        'cbu': 'california baptist ',
        'cal poly slo': 'cal poly ',
        'nebraska omaha': 'omaha ',
        'trailblazers': 'trail blazers ',
        'c ': 'central ', 'central ': 'central ',
        'e ': 'east ', 'eastern ': 'east ',
        'w ': 'west ', 'western ': 'west ',
        's ': 'south ', 'southern ': 'south ',
        'so ': 'south ',
        'n ': 'north ', 'northern ': 'north ',
        'st ': 'state ', 'unc ': 'north carolina ', 'vmi ': 'virginia military institute ',
        'nc ': 'north carolina ', 'nc state': 'north carolina state ', 'ncst': 'north carolina state ',
        'ark ': 'arkansas ', 'fla ': 'florida ', 'mass ': 'massachusetts ',
        'wash ': 'washington ', 'pitt ': 'pittsburgh ', 'ole miss': 'mississippi ',
        'bc': 'boston college ', 'rutg': 'rutgers ', 'lou': 'louisville ', 'uva': 'virginia ',
        'norfolk st': 'norfolk state ', 'app state': 'appalachian state ', 'etsu': 'east tennessee state ',
    }
    for k, v in replacements.items():
        s = re.sub(r'\b' + re.escape(k), v, s)
    s = re.sub(r'[^a-z0-9\s]', '', s)
    return set(s.split())


GENERIC_TOKENS = {
    'state', 'college', 'university', 'the', 'of', 'at', 'st',
    'north', 'south', 'east', 'west', 'central',
    'tigers', 'bulldogs', 'wildcats', 'eagles', 'panthers', 'aggies', 'bears',
    'cougars', 'cardinals', 'cowboys', 'hawks', 'rams', 'huskies', 'bobcats',
    'knights', 'lions', 'owls', 'bulls', 'flames', 'rebels', 'trojans', 'bison',
    'spartans', 'mountaineers', 'warriors', 'redhawks', 'pirates', 'patriots',
    'raiders', 'colonels', 'salukis', 'minutemen', 'roadrunners', 'golden', 'yellow'
}

STATE_PAIR_FLAGSHIPS = {
    'tennessee', 'michigan', 'ohio', 'penn', 'washington', 'arizona', 'oregon',
    'colorado', 'florida', 'georgia', 'iowa', 'kansas', 'utah', 'idaho', 'montana',
    'illinois', 'indiana', 'missouri', 'mississippi', 'arkansas', 'alabama', 'texas',
    'oklahoma', 'louisiana', 'california', 'virginia', 'carolina', 'dakota', 'kentucky',
    'maryland', 'wisconsin', 'minnesota', 'nebraska', 'nevada', 'wyoming', 'new mexico'
}


def team_match_score(dk_team, pk_team):
    dk_clean = str(dk_team).strip().lower()
    pk_clean = str(pk_team).strip().lower()
    if not dk_clean or not pk_clean:
        return 0
    if dk_clean == pk_clean:
        return 1000
    t_dk = clean_team_tokens(dk_team)
    t_pk = clean_team_tokens(pk_team)
    intersection = t_dk & t_pk
    distinctive = intersection - GENERIC_TOKENS
    generic = intersection & GENERIC_TOKENS

    # State mismatch check for flagship schools (e.g. Tennessee vs Tennessee State)
    if ('state' in t_dk) != ('state' in t_pk):
        if any(f in distinctive for f in STATE_PAIR_FLAGSHIPS):
            return 0

    if distinctive:
        return 500 * len(distinctive) + 10 * len(generic)
    if intersection and (len(t_dk - {'state'}) <= 1 or len(t_pk - {'state'}) <= 1):
        return 100 * len(intersection)
    return 0


def team_tokens_match(dk_team, pk_team):
    return team_match_score(dk_team, pk_team) > 0


MLB_MAP = {
    'NYM': 'New York Mets', 'ATL': 'Atlanta Braves', 'PHI': 'Philadelphia Phillies',
    'WSH': 'Washington Nationals', 'WAS': 'Washington Nationals', 'MIA': 'Miami Marlins',
    'CHC': 'Chicago Cubs', 'CUB': 'Chicago Cubs', 'MIL': 'Milwaukee Brewers', 'STL': 'St. Louis Cardinals',
    'CIN': 'Cincinnati Reds', 'PIT': 'Pittsburgh Pirates', 'LAD': 'Los Angeles Dodgers',
    'LA': 'Los Angeles Dodgers', 'SD': 'San Diego Padres', 'SDG': 'San Diego Padres',
    'SF': 'San Francisco Giants', 'SFO': 'San Francisco Giants', 'ARI': 'Arizona Diamondbacks',
    'AZ': 'Arizona Diamondbacks', 'COL': 'Colorado Rockies', 'NYY': 'New York Yankees',
    'BAL': 'Baltimore Orioles', 'BOS': 'Boston Red Sox', 'TB': 'Tampa Bay Rays',
    'TAM': 'Tampa Bay Rays', 'TOR': 'Toronto Blue Jays', 'CLE': 'Cleveland Guardians',
    'MIN': 'Minnesota Twins', 'DET': 'Detroit Tigers', 'CWS': 'Chicago White Sox',
    'CHW': 'Chicago White Sox', 'KC': 'Kansas City Royals', 'KCR': 'Kansas City Royals',
    'KAN': 'Kansas City Royals', 'HOU': 'Houston Astros', 'TEX': 'Texas Rangers',
    'SEA': 'Seattle Mariners', 'OAK': 'Oakland Athletics', 'ATH': 'Oakland Athletics',
    'LAA': 'Los Angeles Angels'
}


def load_team_translations_map(db_cur):
    try:
        db_cur.execute("SELECT UPPER(sport), raw_name, translated_name FROM sports.team_translations;")
        translations = {}
        for sp, raw_n, trans_n in db_cur.fetchall():
            norm_sp = normalize_pikkit_sport(sp)
            r_low = raw_n.lower().strip()
            t_str = trans_n.strip()
            translations[(sp, r_low)] = t_str
            translations[(norm_sp, r_low)] = t_str
            if norm_sp in ('CBB', 'CFB'):
                # Share college school translations between CBB/NCAAM and CFB
                for c_sp in ('CBB', 'NCAAM', 'NCAAB', 'CFB', 'NCAAF', 'NCAAFB'):
                    translations.setdefault((c_sp, r_low), t_str)
        return translations
    except Exception:
        return {}


def resolve_team_alias(name, sport='', translations=None):
    if not name:
        return ''
    s_name = str(name).strip()
    sp = normalize_pikkit_sport(sport)
    if sp == 'MLB':
        try:
            from mlb_team_map import normalize_mlb_team
            return normalize_mlb_team(s_name)
        except Exception:
            return MLB_MAP.get(s_name.upper(), s_name)
    if s_name.upper() in MLB_MAP:
        return MLB_MAP[s_name.upper()]
    if translations:
        for check_sp in (sp, (sport or '').upper(), 'CBB' if sp == 'CFB' else ('CFB' if sp == 'CBB' else ''), ''):
            key = (check_sp, s_name.lower())
            if key in translations:
                return translations[key]
    if sp in ('CFB', 'CBB', 'NCAAF', 'NCAAFB', 'NCAAM', 'NCAAB', 'NCA'):
        try:
            from cfb_team_map import CFB_CUSTOM_MAP
            s_upper = s_name.upper()
            for code, aliases in CFB_CUSTOM_MAP.items():
                if s_upper == code or s_upper in aliases:
                    return aliases[0] if aliases else s_name
        except Exception:
            pass
    return s_name


def _invert_parsed_pikkit_orientation(parsed):
    """Invert home/away directional fields on a parsed Pikkit dict when DK has reversed home/away."""
    if not isinstance(parsed, dict) or parsed.get('_inverted_match'):
        return
    parsed['_inverted_match'] = True
    for k in ('tickets_pk', 'cash_pk', 'tickets_pk_ml', 'cash_pk_ml'):
        if parsed.get(k) is not None:
            parsed[k] = 100 - int(parsed[k])
    for k in ('close_spread_pk', 'lm_spread_change_pk', 'lm_ml_change_pk'):
        if parsed.get(k) is not None:
            parsed[k] = -float(parsed[k])
    parsed['close_ml_pk'] = None
    parsed['home_score'], parsed['away_score'] = parsed.get('away_score'), parsed.get('home_score')
    parsed['home_reg_score'], parsed['away_reg_score'] = parsed.get('away_reg_score'), parsed.get('home_reg_score')


def find_matching_dk_game(db_cur, parsed, translations=None):
    pk_id = parsed.get('pk_id')
    game_date = parsed.get('game_date')
    away_team = parsed.get('away_team') or ''
    home_team = parsed.get('home_team') or ''
    sport = normalize_pikkit_sport(parsed.get('sport'))

    if translations is None:
        translations = load_team_translations_map(db_cur)

    norm_parsed_away = resolve_team_alias(away_team, sport, translations)
    norm_parsed_home = resolve_team_alias(home_team, sport, translations)

    # 1. Match by existing pk_id if already linked to an active canonical row with dk_id
    if pk_id:
        db_cur.execute("""
            SELECT id, away_team, home_team, dk_id 
            FROM sports.data 
            WHERE pk_id = %s 
            ORDER BY CASE WHEN dk_id ~ '^[0-9]{8}' THEN 0 WHEN dk_id IS NOT NULL THEN 1 ELSE 2 END, id DESC 
            LIMIT 1;
        """, (pk_id,))
        row = db_cur.fetchone()
        has_canonical_dk = bool(row and row[3] and (str(row[3])[:8].isdigit() or sport in ('TEN', 'SOC', 'UFC')))
        if row and (has_canonical_dk or not game_date):
            cand_away = resolve_team_alias(row[1], sport, translations)
            cand_home = resolve_team_alias(row[2], sport, translations)
            s_norm = team_match_score(cand_away, norm_parsed_away) + team_match_score(cand_home, norm_parsed_home)
            s_inv = team_match_score(cand_away, norm_parsed_home) + team_match_score(cand_home, norm_parsed_away)
            is_inv_pk = (s_inv > s_norm and team_match_score(cand_away, norm_parsed_home) > 0 and team_match_score(cand_home, norm_parsed_away) > 0)
            if not is_inv_pk and s_norm == 0:
                try:
                    from matchup_dedup_ai import check_matchup_orientation
                    ori = check_matchup_orientation(sport, row[1], row[2], away_team, home_team)
                    if ori is True:
                        is_inv_pk = True
                except Exception:
                    pass
            if is_inv_pk:
                _invert_parsed_pikkit_orientation(parsed)
                try:
                    from matchup_dedup_ai import mark_row_neutral_site
                    mark_row_neutral_site(db_cur, row[0], sport)
                except Exception:
                    pass
            return row[0], row[1], row[2]

    if not game_date:
        return None, None, None

    # 2. Candidate search around game_date (+/- 1 day) for games with DK, PK, Circa, SBD, or PP data
    # Order candidates: exact date first, canonical VSiN dk_id first, unclaimed pk_id first, closest time
    db_cur.execute("""
        SELECT id, away_team, home_team, date, UPPER(sport), pk_id, dk_id 
        FROM sports.data 
        WHERE (
            dk_id IS NOT NULL
            OR pk_id IS NOT NULL
            OR cash_circa IS NOT NULL
            OR tickets_circa IS NOT NULL
            OR tickets_sbd IS NOT NULL
            OR cash_pp IS NOT NULL
            OR tickets_dk IS NOT NULL
            OR tickets_covers IS NOT NULL
            OR is_final IS TRUE
            OR start_time_confirmed IS TRUE
        )
          AND date::date BETWEEN %s::date - 1 AND %s::date + 1
        ORDER BY
          CASE WHEN date::date = %s::date THEN 0 ELSE 1 END,
          CASE WHEN dk_id ~ '^[0-9]{8}' THEN 0 WHEN dk_id IS NOT NULL THEN 1 ELSE 2 END,
          CASE WHEN pk_id IS NULL OR pk_id = %s THEN 0 ELSE 1 END,
          ABS(EXTRACT(EPOCH FROM (date - %s::timestamp))) ASC;
    """, (game_date, game_date, game_date, pk_id, game_date))
    candidates = db_cur.fetchall()

    best_cand = None
    best_score = 0
    best_inverted = False

    for cand in candidates:
        cid, c_away, c_home, c_date, c_sport_raw, c_pk = cand[:6]
        c_sport = normalize_pikkit_sport(c_sport_raw)
        if sport and c_sport and sport != c_sport:
            continue
        cand_away = resolve_team_alias(c_away, c_sport or sport, translations)
        cand_home = resolve_team_alias(c_home, c_sport or sport, translations)

        s_away = team_match_score(cand_away, norm_parsed_away)
        s_home = team_match_score(cand_home, norm_parsed_home)
        if s_away > 0 and s_home > 0:
            total_score = s_away + s_home
            if total_score > best_score:
                best_score = total_score
                best_cand = (cid, c_away, c_home)
                best_inverted = False

        # Also check inverted home/away orientation (neutral-site CBB/CFB games)
        s_away_inv = team_match_score(cand_away, norm_parsed_home)
        s_home_inv = team_match_score(cand_home, norm_parsed_away)
        if s_away_inv > 0 and s_home_inv > 0:
            total_score_inv = s_away_inv + s_home_inv - 1
            if total_score_inv > best_score:
                best_score = total_score_inv
                best_cand = (cid, c_away, c_home)
                best_inverted = True

    if best_cand:
        if best_inverted:
            _invert_parsed_pikkit_orientation(parsed)
            try:
                from matchup_dedup_ai import mark_row_neutral_site
                mark_row_neutral_site(db_cur, best_cand[0], sport)
            except Exception:
                pass
        return best_cand

    # Fallback: canonical school/mascot key matcher from matchup_dedup_ai
    try:
        from matchup_dedup_ai import check_matchup_orientation, mark_row_neutral_site
        for cand in candidates:
            cid, c_away, c_home, c_date, c_sport_raw = cand[:5]
            c_sport = normalize_pikkit_sport(c_sport_raw)
            if sport and c_sport and sport != c_sport:
                continue
            ori = check_matchup_orientation(sport or c_sport, c_away, c_home, away_team, home_team)
            if ori is False:
                return (cid, c_away, c_home)
            if ori is True:
                _invert_parsed_pikkit_orientation(parsed)
                mark_row_neutral_site(db_cur, cid, sport or c_sport)
                return (cid, c_away, c_home)
    except Exception:
        pass

    return None, None, None


def load_dotenv():
    """Loads environment variables from .env.local, .env, and env.txt."""
    for filename in [".env.local", ".env", "env.txt"]:
        path = REPO_DIR / filename
        if not path.is_file():
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    key = key.strip()
                    value = value.strip().strip('"').strip("'")
                    if key:
                        os.environ.setdefault(key, value)
        except Exception as e:
            print(f"Error loading {filename}: {e}", file=sys.stderr)


def find_cached_response_file(event_id: str) -> tuple[dict | None, str | None]:
    """
    Checks if response_{event_id}.json.gz or response_{event_id}.json exists in cache or archives.
    Returns (data, file_path) or (None, None).
    """
    return find_cached_response(event_id)


def decrypt_pikkit_payload(response_text: str) -> dict:
    """Decrypts AES-CBC encrypted Pikkit JSON payloads."""
    if not response_text:
        return {}

    try:
        return json.loads(response_text)
    except json.JSONDecodeError:
        pass

    try:
        response_text = response_text.strip('\"')
        encrypted_bytes = base64.b64decode(response_text)
        if encrypted_bytes[:8] != b'Salted__':
            return {}

        salt = encrypted_bytes[8:16]
        ciphertext = encrypted_bytes[16:]

        key_iv = b''
        prev = b''
        while len(key_iv) < 48:
            prev = hashlib.md5(prev + PIKKIT_AES_PASSPHRASE + salt).digest()
            key_iv += prev

        key = key_iv[:32]
        iv = key_iv[32:48]

        cipher = Cipher(algorithms.AES(key), modes.CBC(iv), backend=default_backend())
        decryptor = cipher.decryptor()
        padded_plaintext = decryptor.update(ciphertext) + decryptor.finalize()
        padding_len = padded_plaintext[-1]
        plaintext = padded_plaintext[:-padding_len]
        return json.loads(plaintext.decode('utf-8'))
    except Exception:
        return {}


def fetch_event(event_id: str, session_id: str, delay: float = 10.0, retries: int = 4, retry_delay: float = 10.0) -> tuple[dict | None, int]:
    """
    Fetches and decrypts event data for event_id.
    Returns (event_data, http_status_code). Always sleeps `delay` seconds after request.
    """
    delay = max(10.0, float(delay))
    active_session_id = os.environ.get("PIKKIT_SESSION_ID") or session_id
    url = f"https://prod-website.pikkit.app/event/foryou/{event_id}"
    headers = {
        "Authorization": active_session_id,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
    }

    result_data = None
    result_status = 0

    for attempt in range(retries):
        try:
            res = requests.get(url, headers=headers, timeout=12)
            result_status = res.status_code
            if res.status_code == 200:
                result_data = decrypt_pikkit_payload(res.text)
                break
            elif res.status_code == 404:
                result_data = None
                break
            elif res.status_code == 403:
                send_pikkit_403_slack_alert("pikkit_probe_event_range.py", f"HTTP 403 on event {event_id}")
                new_session = os.environ.get("PIKKIT_SESSION_ID")
                if new_session and new_session != active_session_id:
                    active_session_id = new_session
                    headers["Authorization"] = active_session_id
                    continue
                result_data = None
                break
            elif res.status_code == 429:
                wait_time = max(retry_delay, 12.0) * (2 ** attempt)
                print(f"\n⚠️  Rate limited (HTTP 429). Sleeping {wait_time:.1f}s (attempt {attempt + 1}/{retries})...", file=sys.stderr)
                time.sleep(wait_time)
            else:
                result_data = None
                break
        except requests.RequestException as e:
            if attempt == retries - 1:
                result_data = None
                result_status = 0
                break
            time.sleep(retry_delay)

    if delay > 0:
        time.sleep(delay)

    return result_data, result_status


def parse_counter(val: str) -> int:
    """Parses integer or hex string like '0xf69d30' or 'f69d30' or '16162096'."""
    val = val.strip()
    if len(val) == 24:
        return int(val[-6:], 16)
    if val.startswith("0x") or val.startswith("0X"):
        return int(val, 16)
    try:
        return int(val, 16)
    except ValueError:
        return int(val)


def bisection_find_next_active(
    curr_counter: int,
    end_counter: int,
    prefix: str,
    session_id: str,
    delay: float
) -> int | None:
    """
    Given an empty/error region starting at curr_counter, performs bisection / jump probes
    to quickly locate any active 200/cached event between curr_counter and end_counter.
    Once a hit is found, binary searches backwards to find the exact start of the active cluster.
    """
    gap = end_counter - curr_counter
    if gap <= 1:
        return None

    print(f"\n⚡ [Smart Jump] Status 500 / Empty space detected. Initiating bisection search across 0x{curr_counter:06x} -> 0x{end_counter:06x}...")

    # 1. Sample jump checkpoints across the interval
    checkpoints = []
    for step in [16, 64, 256, 1024]:
        if curr_counter + step < end_counter:
            checkpoints.append(curr_counter + step)

    for frac in [0.25, 0.50, 0.75]:
        pt = curr_counter + int(gap * frac)
        if curr_counter < pt < end_counter and pt not in checkpoints:
            checkpoints.append(pt)

    checkpoints.sort()

    found_hit = None
    for pt in checkpoints:
        event_id = f"{prefix}{pt:06x}"
        cached_data, _ = find_cached_response_file(event_id)
        if cached_data:
            print(f"   ↳ Jump checkpoint 0x{pt:06x} [Cached] -> HIT!")
            found_hit = pt
            break

        sys.stdout.write(f"   ↳ Jump checkpoint 0x{pt:06x} ({event_id})... ")
        sys.stdout.flush()
        ev_data, st = fetch_event(event_id, session_id, delay=delay)
        if st == 200 and ev_data:
            print("HIT (200 OK)!")
            found_hit = pt
            break
        else:
            print(f"Empty (Status {st})")

    if found_hit is None:
        mid = (curr_counter + end_counter) // 2
        if mid not in checkpoints and mid < end_counter:
            sys.stdout.write(f"   ↳ Midpoint probe at 0x{mid:06x}... ")
            sys.stdout.flush()
            ev_data, st = fetch_event(f"{prefix}{mid:06x}", session_id, delay=delay)
            if st == 200 and ev_data:
                print("HIT (200 OK)!")
                found_hit = mid
            else:
                print(f"Empty (Status {st})")

    if found_hit is None:
        print(f"   ❌ No active events detected across remaining range 0x{curr_counter:06x} -> 0x{end_counter:06x}.\n")
        return None

    # 2. Binary search backwards from found_hit down to curr_counter to find the EXACT start
    print(f"   🎯 Active cluster detected near 0x{found_hit:06x}! Binary searching left edge (0x{curr_counter:06x} -> 0x{found_hit:06x})...")
    low = curr_counter + 1
    high = found_hit
    first_valid = found_hit

    while low <= high:
        mid = (low + high) // 2
        mid_id = f"{prefix}{mid:06x}"
        cached_data, _ = find_cached_response_file(mid_id)
        if cached_data:
            first_valid = mid
            high = mid - 1
            continue

        sys.stdout.write(f"      [Bisection] Checking 0x{mid:06x}... ")
        sys.stdout.flush()
        ev_data, st = fetch_event(mid_id, session_id, delay=delay)
        if st == 200 and ev_data:
            print("200 OK (Searching earlier)")
            first_valid = mid
            high = mid - 1
        else:
            print(f"Empty ({st}) (Searching later)")
            low = mid + 1

    print(f"   🚀 Cluster start identified at 0x{first_valid:06x} ({prefix}{first_valid:06x})! Resuming sequential scan...\n")
    return first_valid


def get_target_date_dk_status(db_cur, target_date: str, sport: str = None) -> list[dict]:
    """Retrieves all DK-seeded games for target_date and their enrichment status."""
    query = """
        SELECT id, away_team, home_team, sport, pk_id
        FROM sports.data
        WHERE (dk_id IS NOT NULL OR pk_id IS NOT NULL OR cash_circa IS NOT NULL OR tickets_circa IS NOT NULL) AND date::date = %s::date
    """
    params = [target_date]
    if sport:
        query += " AND (sport ILIKE %s OR sport ILIKE %s)"
        params.extend([f"%{sport}%", f"%{sport[:3]}%"])
    query += " ORDER BY id ASC;"
    db_cur.execute(query, params)
    rows = db_cur.fetchall()
    return [
        {
            "id": r[0],
            "away_team": r[1],
            "home_team": r[2],
            "sport": r[3],
            "pk_id": r[4],
            "is_enriched": bool(r[4])
        }
        for r in rows
    ]


def main():
    today_str = datetime.now().strftime("%Y-%m-%d")
    parser = argparse.ArgumentParser(description="Probe sequential Pikkit event IDs to discover unlisted/hidden games.")
    parser.add_argument("--prefix", default="6a2fcd5ee5287fb776", help="18-hex character MongoDB ObjectId prefix (default: 6a2fcd5ee5287fb776)")
    parser.add_argument("--start", default="f69d30", help="Start counter (hex or full ID, default: f69d30)")
    parser.add_argument("--end", default="f69dc0", help="End counter (hex or full ID, default: f69dc0)")
    parser.add_argument("--delay", type=float, default=10.0, help="Delay in seconds between network requests (default: 10.0, minimum: 10.0)")
    parser.add_argument("--session-id", default="", help="Optional PIKKIT_SESSION_ID override")
    parser.add_argument("--target-date", default=today_str, help=f"Target date to track/enrich DK games (default: today {today_str})")
    parser.add_argument("--target-sport", default="", help="Optional sport filter (e.g. ncaafb, cfb, baseball)")
    parser.add_argument("--refresh", "--refresh-cached", dest="refresh_cached", action="store_true", help="Always fetch latest live splits over network even if cached response exists")
    parser.add_argument("--save-cache", action="store_true", default=True, help="Save valid responses to pikkit_splits/ (default: True)")
    parser.add_argument("--probabilistic", "--priority", dest="probabilistic", action="store_true", help="Probe using empirical priority delta offsets from last confirmed hit")
    parser.add_argument("--linear", "--no-jump", dest="linear", action="store_true", help="Scan sequentially ID-by-ID without bisection jumps")
    parser.add_argument("--stride", type=int, default=1, help="Advance counter by N IDs immediately after finding a valid game (e.g. --stride 4 to skip empty trailing slots)")
    parser.add_argument("--jump", "--bisection", dest="force_jump", action="store_true", help="Enable/force smart bisection jumps on empty IDs regardless of range size")
    parser.add_argument("--jump-threshold", dest="jump_threshold", type=int, default=30, help="Minimum remaining IDs to trigger bisection jump (default: 30)")
    parser.add_argument("--import-db", action="store_true", help="Only enrich existing sports.data records that have a dk_id already filled out")
    parser.add_argument("--no-stop-when-done", action="store_true", help="Keep scanning full range even after all target day DK games are enriched")
    parser.add_argument("--out-csv", default="discovered_pikkit_events.csv", help="CSV filename to save discovered games")
    args = parser.parse_args()

    target_date = args.target_date or today_str
    load_dotenv()
    session_id = args.session_id or os.environ.get("PIKKIT_SESSION_ID", "6a13c476e4196d0e9023b741")

    db_conn = None
    db_cur = None
    dk_target_games = []
    if args.import_db:
        try:
            import psycopg2
            from importers.import_pikkit_raw_json import DB_DSN
            db_conn = psycopg2.connect(DB_DSN)
            db_conn.autocommit = True
            db_cur = db_conn.cursor()
            print("🗄️  Connected to PostgreSQL (sports.data) for live enrichment of existing DK-seeded games.")
            dk_target_games = get_target_date_dk_status(db_cur, target_date, args.target_sport)
            enriched_cnt = sum(1 for g in dk_target_games if g["is_enriched"])
            total_dk = len(dk_target_games)
            print(f"🎯 Target Date [{target_date}]: {enriched_cnt}/{total_dk} DK games currently enriched.")
            if total_dk > 0 and enriched_cnt < total_dk:
                pending = [f"{g['away_team']} @ {g['home_team']} (ID: {g['id']})" for g in dk_target_games if not g["is_enriched"]]
                print("   ⏳ Still pending enrichment:")
                for p in pending:
                    print(f"      - {p}")
        except Exception as e:
            print(f"Warning: Could not connect to DB: {e}", file=sys.stderr)

    prefix = args.prefix.strip()
    if len(prefix) > 18:
        prefix = prefix[:18]

    start_num = parse_counter(args.start)
    end_num = parse_counter(args.end)

    if start_num > end_num:
        start_num, end_num = end_num, start_num

    args.delay = max(10.0, float(args.delay))
    delay = args.delay
    total_ids = (end_num - start_num) + 1
    est_minutes = (total_ids * delay) / 60.0

    print("=" * 70)
    print("🔍 Pikkit Event ID Sequential Probe (with Smart Bisection Jump)")
    print(f"Prefix:       {prefix}")
    print(f"Range:        0x{start_num:06x} -> 0x{end_num:06x} ({total_ids} IDs)")
    print(f"Delay:        {delay:.1f}s (applied only on uncached network calls; strictly >= 10.0s)")
    print(f"Target Date:  {target_date}")
    if args.target_sport:
        print(f"Target Sport: {args.target_sport}")
    print("=" * 70 + "\n")

    os.makedirs(REPO_DIR / "pikkit_splits", exist_ok=True)
    os.makedirs(REPO_DIR / "pikkit_db/clean", exist_ok=True)

    found_events = []
    scanned = 0
    cached_hits = 0
    stopped_early = False

    def process_event_hit(event_id, event_data, is_cached, current_scanned):
        nonlocal stopped_early
        info = event_data.get("info", {})
        event_info = info.get("event_info", {})
        home_team = event_info.get("home", {}).get("full", "")
        away_team = event_info.get("away", {}).get("full", "")

        league_info = event_info.get("league", {}) or {}
        league = (league_info.get("short") or league_info.get("name") or "").upper()
        sport_info = event_info.get("sport", {}) or {}
        sport = (sport_info.get("short") or sport_info.get("name") or "").upper()

        community = event_data.get("community", {}) or {}
        total_wagered = community.get("total_wagered", 0)
        num_picks = community.get("num_picks", 0)

        # Date & Time resolution with UTC -> local (EDT -4) conversion
        raw_time = info.get("start_time") or info.get("date") or event_info.get("start_date") or ""
        local_date_str = ""
        time_display = ""
        if raw_time:
            try:
                clean_t = str(raw_time).replace("Z", "+00:00")
                dt_obj = datetime.fromisoformat(clean_t)
                if dt_obj.tzinfo:
                    edt_tz = tz(timedelta(hours=-4))
                    local_dt = dt_obj.astimezone(edt_tz)
                else:
                    local_dt = dt_obj - timedelta(hours=4)
                local_date_str = local_dt.strftime("%Y-%m-%d")
                time_display = local_dt.strftime("%I:%M %p ET")
            except Exception:
                local_date_str = str(raw_time)[:10]

        is_today = (local_date_str == target_date) or (target_date in str(raw_time))
        today_flag = f"🔥 [{target_date}] " if is_today else ""
        cache_flag = "[Cached] " if is_cached else ""

        print(f"[{current_scanned}/{total_ids}] {cache_flag}✅ FOUND! {today_flag}{away_team} @ {home_team} | {league or sport} | {local_date_str} {time_display} | Vol: ${total_wagered:,.0f} ({num_picks} bets)")

        # Save compressed json.gz cache if fetched over network
        if not is_cached and args.save_cache:
            try:
                save_cached_response(event_id, event_data, target_dir="pikkit_splits", mirror_clean=True)
            except Exception as e:
                print(f"   Warning: Failed to save cached response for {event_id}: {e}")

        # Live DB Enrichment
        if db_cur and event_data:
            try:
                from importers.import_pikkit_raw_json import parse_single_pikkit_dict
                parsed = parse_single_pikkit_dict(event_data)
                if parsed:
                    matched_id, m_away, m_home = find_matching_dk_game(db_cur, parsed)
                    if matched_id:
                        parsed["target_id"] = matched_id
                        db_cur.execute(UPDATE_TARGET_GAME_SQL, parsed)
                        print(f"   ↳ [DB] Enriched DK Game ID {matched_id}: {m_away} @ {m_home}")
                        for g in dk_target_games:
                            if g["id"] == matched_id:
                                g["is_enriched"] = True
                                g["pk_id"] = event_id

                        if dk_target_games and not args.no_stop_when_done:
                            if all(g["is_enriched"] for g in dk_target_games):
                                print(f"\n🎉 [COMPLETE] All {len(dk_target_games)} DraftKings games for {target_date} are now enriched with Pikkit data!\n")
                                stopped_early = True
            except Exception as db_err:
                print(f"   ↳ [DB Error]: {db_err}", file=sys.stderr)

        found_events.append({
            "event_id": event_id,
            "date": local_date_str or raw_time,
            "time": time_display,
            "raw_start_time": raw_time,
            "league": league,
            "sport": sport,
            "away_team": away_team,
            "home_team": home_team,
            "total_wagered": total_wagered,
            "num_picks": num_picks,
        })

    PRIORITY_OFFSETS = [7, 9, 10, 6, 5, 11, 8, 4, 14, 12, 13, 15, 16]
    probed_set = set()
    last_hit = None

    counter = start_num
    try:
        while counter <= end_num and not stopped_early:
            if counter in probed_set:
                counter += 1
                continue

            # Probabilistic Priority Jumps from Last Confirmed Hit
            if args.probabilistic and last_hit is not None:
                priority_hit = False
                for delta in PRIORITY_OFFSETS:
                    cand = last_hit + delta
                    if cand > end_num or cand in probed_set:
                        continue
                    probed_set.add(cand)
                    scanned += 1
                    event_id = f"{prefix}{cand:06x}"
                    cached_data, _ = find_cached_response_file(event_id)
                    if cached_data:
                        cached_hits += 1
                        event_data = cached_data
                        is_cached = True
                        status_code = 200
                    else:
                        sys.stdout.write(f"[{scanned}/{total_ids}] Probing {event_id} (0x{cand:06x}, +{delta} priority)... ")
                        sys.stdout.flush()
                        event_data, status_code = fetch_event(event_id, session_id, delay=args.delay)
                        is_cached = False

                    if event_data:
                        process_event_hit(event_id, event_data, is_cached, scanned)
                        last_hit = cand
                        counter = cand
                        priority_hit = True
                        break
                    elif not is_cached:
                        if status_code == 500:
                            print("⚠️ Status 500 (Unallocated Space)")
                        elif status_code == 404:
                            print("❌ 404 Not Found")
                        elif status_code == 403:
                            print("⛔ 403 Forbidden (Check PIKKIT_SESSION_ID)")
                        else:
                            print(f"⚠️ Status {status_code}")

                if priority_hit:
                    continue
                else:
                    # All top priority offsets missed (cluster boundary / bye dates)
                    # Advance to anchor sweep without skipping potential games
                    counter = last_hit + 4
                    last_hit = None
                    continue

            # Standard Anchor / Sweep probing
            probed_set.add(counter)
            scanned += 1
            event_id = f"{prefix}{counter:06x}"

            cached_data, _ = find_cached_response_file(event_id)
            if cached_data and not args.refresh_cached and cached_data.get("community"):
                cached_hits += 1
                event_data = cached_data
                is_cached = True
                status_code = 200
            else:
                sys.stdout.write(f"[{scanned}/{total_ids}] Probing {event_id} (0x{counter:06x})... ")
                sys.stdout.flush()
                event_data, status_code = fetch_event(event_id, session_id, delay=args.delay)
                is_cached = False

            if event_data:
                process_event_hit(event_id, event_data, is_cached, scanned)
                last_hit = counter
                if not args.probabilistic:
                    counter += max(args.stride, 1)
            elif not is_cached:
                if status_code in (500, 404):
                    if status_code == 500:
                        print("⚠️ Status 500 (Unallocated Space)")
                    else:
                        print("❌ 404 Not Found")
                    should_jump = (args.force_jump or (end_num - counter) >= args.jump_threshold) and not args.linear
                    if should_jump:
                        next_active = bisection_find_next_active(counter, end_num, prefix, session_id, args.delay)
                        if next_active is not None:
                            counter = next_active
                            continue
                        else:
                            print(f"⏩ No active events detected in remaining range 0x{counter:06x} -> 0x{end_num:06x}. Finished range.\n")
                            break
                    counter += max(args.stride, 1) if not args.probabilistic else 1
                elif status_code == 403:
                    print("⛔ 403 Forbidden (Check PIKKIT_SESSION_ID)")
                    counter += 1
                else:
                    print(f"⚠️ Status {status_code}")
                    counter += max(args.stride, 1) if not args.probabilistic else 1

    except KeyboardInterrupt:
        print("\n\n⏹️  Probe paused by user. Saving discovered events so far...")

    if db_conn and db_cur:
        # Final status report for target_date
        print("\n" + "=" * 60)
        print(f"📊 DraftKings Games Status for {target_date}:")
        final_status = get_target_date_dk_status(db_cur, target_date, args.target_sport)
        enriched_count = sum(1 for g in final_status if g["is_enriched"])
        total_count = len(final_status)
        for g in final_status:
            status_tag = f"✅ [ENRICHED] (PK: {g['pk_id']})" if g["is_enriched"] else "⏳ [PENDING]"
            print(f"  - {status_tag:<32} {g['away_team']} @ {g['home_team']} (ID: {g['id']})")
        print(f"\nTotal Enriched for {target_date}: {enriched_count}/{total_count}")
        print("=" * 60)
        db_conn.close()

    if db_conn:
        db_conn.close()

    # Write CSV summary
    if found_events:
        import csv
        csv_path = REPO_DIR / args.out_csv
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["event_id", "date", "time", "raw_start_time", "league", "sport", "away_team", "home_team", "total_wagered", "num_picks"])
            writer.writeheader()
            writer.writerows(found_events)
        print(f"\n📁 Saved {len(found_events)} discovered events to {csv_path}")

    print("\n" + "=" * 50)
    print("Probe Summary:")
    print(f"  IDs Scanned:       {scanned}/{total_ids}")
    print(f"  Cached Fast-Hits:  {cached_hits}")
    print(f"  Events Discovered: {len(found_events)}")
    if args.target_date:
        matching_date = sum(1 for e in found_events if args.target_date in e["date"])
        print(f"  Matching '{args.target_date}': {matching_date}")
    print("=" * 50)


if __name__ == "__main__":
    main()

