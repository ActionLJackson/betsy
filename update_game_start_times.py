#!/usr/bin/env python3
"""
Script to fetch exact game start times for sports matches (e.g. low-volume sports, Tennis, Soccer, etc.)
from Sofascore (via API impersonation) or Gemini 2.5 Flash Search, and update sports.data timestamps.
Defaults to TODAY's date.
"""

import argparse
from collections import Counter
import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from zoneinfo import ZoneInfo

import psycopg2
from dotenv import load_dotenv

load_dotenv('.env.local')
load_dotenv('.env')

# Try importing curl_cffi for Sofascore bypass
try:
    from curl_cffi import requests as cffi_requests
    HAS_CURL_CFFI = True
except ImportError:
    HAS_CURL_CFFI = False
    import requests as cffi_requests

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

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


def ensure_translation_table(conn):
    cur = conn.cursor()
    cur.execute("""
        CREATE SCHEMA IF NOT EXISTS sports;
        CREATE TABLE IF NOT EXISTS sports.team_translations (
            id SERIAL PRIMARY KEY,
            sport TEXT NOT NULL,
            raw_name TEXT NOT NULL,
            translated_name TEXT NOT NULL,
            source TEXT DEFAULT 'agy',
            created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
            modified_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
            CONSTRAINT uq_sport_raw_name UNIQUE (sport, raw_name)
        );
    """)
    if hasattr(conn, "commit") and not getattr(conn, "in_atomic_block", False):
        try:
            conn.commit()
        except Exception:
            pass
    cur.close()


def load_team_translations(conn, sport=None):
    cur = conn.cursor()
    try:
        ensure_translation_table(conn)
        if sport:
            cur.execute("SELECT UPPER(sport), raw_name, translated_name FROM sports.team_translations WHERE UPPER(sport) = %s;", (sport.upper(),))
        else:
            cur.execute("SELECT UPPER(sport), raw_name, translated_name FROM sports.team_translations;")
        rows = cur.fetchall()
        translations = {}
        for sp, raw_n, trans_n in rows:
            translations[(sp, raw_n.lower().strip())] = trans_n.strip()
        return translations
    except Exception as e:
        print(f"Warning loading team translations: {e}")
        return {}
    finally:
        cur.close()


def save_team_translation(conn, sport, raw_name, translated_name, source='agy'):
    if not raw_name or not translated_name or raw_name.strip().lower() == translated_name.strip().lower():
        return
    raw_clean = raw_name.strip()
    if raw_clean in ('-', '+', '+1.5', '-1.5') or re.match(r'^[0-9.+-]+$', raw_clean):
        return
    sp_upper = (sport or '').upper().strip()
    if sp_upper == 'MLB' and raw_clean.upper() in MLB_MAP:
        return
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO sports.team_translations (sport, raw_name, translated_name, source, modified_at)
            VALUES (%s, %s, %s, %s, NOW())
            ON CONFLICT (sport, raw_name)
            DO UPDATE SET translated_name = EXCLUDED.translated_name, source = EXCLUDED.source, modified_at = NOW();
        """, (sport.upper().strip(), raw_name.strip(), translated_name.strip(), source))
        if hasattr(conn, "commit") and not getattr(conn, "in_atomic_block", False):
            try:
                conn.commit()
            except Exception:
                pass
        print(f"   💾 [Memory] Saved translation: [{sport.upper()}] '{raw_name}' -> '{translated_name}' (source: {source})")
    except Exception as e:
        if hasattr(conn, "rollback") and not getattr(conn, "in_atomic_block", False):
            try:
                conn.rollback()
            except Exception:
                pass
        print(f"   ⚠️ Warning saving translation ({raw_name} -> {translated_name}): {e}")
    finally:
        cur.close()


def remove_accents(input_str):
    if not input_str:
        return ''
    nfkd = unicodedata.normalize('NFKD', input_str)
    return ''.join([c for c in nfkd if not unicodedata.combining(c)])


def clean_team_name(name, sport='', translations=None):
    if not name:
        return ''
    sp = (sport or '').upper()
    if sp == 'MLB' and name in MLB_MAP:
        return MLB_MAP[name]
    if translations and (sp, name.lower().strip()) in translations:
        return translations[(sp, name.lower().strip())]
    name = re.sub(r'\[.*?\]', '', name).strip()
    name = remove_accents(name)
    name = re.sub(r'\bSaint\b', 'St.', name, flags=re.IGNORECASE)
    name = re.sub(r'\bSankt\b', 'St.', name, flags=re.IGNORECASE)
    name = re.sub(r'\bCape Verde\b', 'Cabo Verde', name, flags=re.IGNORECASE)
    return name


def get_sofascore_session():
    proxy = os.environ.get("SOFASCORE_PROXY") or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY")
    proxies = {"http": proxy, "https": proxy} if proxy else None
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.sofascore.com/",
        "Origin": "https://www.sofascore.com",
    }
    if HAS_CURL_CFFI:
        sess = cffi_requests.Session(impersonate='chrome120', proxies=proxies, headers=headers)
    else:
        sess = cffi_requests.Session()
        sess.headers.update(headers)
        if proxies:
            sess.proxies = proxies
    sess.is_challenge_blocked = False
    return sess


def calculate_mma_fight_duration(det_entity):
    """
    Computes fight duration in rounds for UFC / MMA bouts (e.g. 1.63 for R2 3:10 TKO).
    Returns (round_duration, winner_code, win_type, final_round).
    """
    winner_code = det_entity.get('winnerCode')
    win_type = (det_entity.get('winType') or '').upper().strip()
    final_round = det_entity.get('finalRound') or 3
    time_obj = det_entity.get('time') or {}

    is_decision = win_type in ('UD', 'SD', 'MD', 'DEC', 'DECISION')
    if is_decision:
        round_duration = float(final_round)
    else:
        sec_in_round = time_obj.get(f'period{final_round}')
        if sec_in_round is None:
            played_sec = time_obj.get('played')
            if played_sec is not None:
                sec_in_round = played_sec % 300
                if sec_in_round == 0 and played_sec > 0:
                    sec_in_round = 300
        if sec_in_round is None:
            sec_in_round = 150  # default 2:30 half round
        round_duration = round((int(final_round) - 1) + (float(sec_in_round) / 300.0), 2)

    return round_duration, winner_code, win_type, final_round


SOFASCORE_SPORT_MAP = {
    # American Football
    'CFB': {'american-football'},
    'NCAAF': {'american-football'},
    'NCAAFB': {'american-football'},
    'NFL': {'american-football'},
    # Basketball
    'CBB': {'basketball'},
    'NCAAB': {'basketball'},
    'NBA': {'basketball'},
    'WNBA': {'basketball'},
    # Baseball
    'MLB': {'baseball'},
    'BASEBALL': {'baseball'},
    'KBO': {'baseball'},
    'NPB': {'baseball'},
    # Hockey
    'NHL': {'ice-hockey', 'hockey'},
    'HOCKEY': {'ice-hockey', 'hockey'},
    # Tennis
    'TEN': {'tennis'},
    'TENNIS': {'tennis'},
    'ATP': {'tennis'},
    'WTA': {'tennis'},
    # Combat
    'UFC': {'mma', 'martial-arts', 'boxing'},
    'MMA': {'mma', 'martial-arts', 'boxing'},
    'BOX': {'boxing', 'mma'},
    'BOXING': {'boxing', 'mma'},
    # Soccer
    'SOC': {'football'},
    'SOCCER': {'football'},
}

SOFASCORE_STOPWORDS = {
    "st", "state", "university", "fc", "sc", "club", "the", "of", "and",
    "women", "men", "city", "de", "la", "san", "santa", "los", "united"
}


def teams_match_sofascore(clean_h, clean_a, ev_h, ev_a):
    h_tokens = set(re.sub(r"[^a-zA-Z0-9\s]", "", (clean_h or "").lower()).split()) - SOFASCORE_STOPWORDS
    a_tokens = set(re.sub(r"[^a-zA-Z0-9\s]", "", (clean_a or "").lower()).split()) - SOFASCORE_STOPWORDS
    ev_h_tokens = set(re.sub(r"[^a-zA-Z0-9\s]", "", (ev_h or "").lower()).split()) - SOFASCORE_STOPWORDS
    ev_a_tokens = set(re.sub(r"[^a-zA-Z0-9\s]", "", (ev_a or "").lower()).split()) - SOFASCORE_STOPWORDS

    if not h_tokens:
        h_tokens = set(re.sub(r"[^a-zA-Z0-9\s]", "", (clean_h or "").lower()).split())
    if not a_tokens:
        a_tokens = set(re.sub(r"[^a-zA-Z0-9\s]", "", (clean_a or "").lower()).split())
    if not ev_h_tokens:
        ev_h_tokens = set(re.sub(r"[^a-zA-Z0-9\s]", "", (ev_h or "").lower()).split())
    if not ev_a_tokens:
        ev_a_tokens = set(re.sub(r"[^a-zA-Z0-9\s]", "", (ev_a or "").lower()).split())

    normal = bool(h_tokens & ev_h_tokens) and bool(a_tokens & ev_a_tokens)
    inverted = bool(h_tokens & ev_a_tokens) and bool(a_tokens & ev_h_tokens)
    return normal or inverted


def search_sofascore(session, home, away, sport, target_date, match_index=0, translations=None):
    if getattr(session, "is_challenge_blocked", False):
        return None

    clean_h = clean_team_name(home, sport, translations=translations)
    clean_a = clean_team_name(away, sport, translations=translations)

    candidate_queries = []
    
    # 1. Full cleaned names
    candidate_queries.append(f"{clean_h} {clean_a}")

    # 2. First 2 words of names (e.g. for "Daniel Merida Aguilar" -> "Daniel Merida")
    h_words = clean_h.split()
    a_words = clean_a.split()
    if len(h_words) > 2 or len(a_words) > 2:
        candidate_queries.append(f"{' '.join(h_words[:2])} {' '.join(a_words[:2])}")

    # 3. First word + last word if different
    if len(h_words) >= 2 or len(a_words) >= 2:
        candidate_queries.append(f"{h_words[0]} {a_words[0]}")

    matching_events = []
    seen_event_ids = set()

    for q in candidate_queries:
        url = f"https://api.sofascore.com/api/v1/search/all?q={cffi_requests.utils.quote(q)}"
        try:
            time.sleep(SOFASCORE_DELAY)  # Paced rate limit delay for SofaScore
            resp = session.get(url, timeout=5)
            if resp.status_code == 403:
                session.is_challenge_blocked = True
                print(f"   ⚠️ [SofaScore] 403 Challenge encountered (Rate-limited/Cloudflare). Bypassing further SofaScore queries for this session.")
                return None
            if resp.status_code == 200:
                data = resp.json()
                results = data.get('results', [])
                for item in results:
                    if item.get('type') == 'event':
                        entity = item.get('entity', {})
                        event_id = entity.get('id')
                        if event_id in seen_event_ids:
                            continue
                        seen_event_ids.add(event_id)

                        # Enforce sport validation if sport is recognized
                        sport_slug = (
                            entity.get('tournament', {}).get('category', {}).get('sport', {}).get('slug')
                            or entity.get('homeTeam', {}).get('sport', {}).get('slug')
                        )
                        sp_upper = (sport or '').upper().strip()
                        if sp_upper in SOFASCORE_SPORT_MAP and sport_slug:
                            if sport_slug not in SOFASCORE_SPORT_MAP[sp_upper]:
                                continue

                        start_ts = entity.get('startTimestamp')
                        if start_ts:
                            dt_utc = datetime.datetime.fromtimestamp(start_ts, tz=datetime.timezone.utc)
                            dt_est = dt_utc.astimezone(ZoneInfo('America/New_York'))
                            
                            # Check if the date is within +/- 1 day of target_date (accounting for TZ differences)
                            day_diff = abs((dt_est.date() - target_date).days)
                            if day_diff <= 1:
                                ev_h = entity.get('homeTeam', {}).get('name', '')
                                ev_a = entity.get('awayTeam', {}).get('name', '')

                                # Enforce bidirectional team name match
                                if not teams_match_sofascore(clean_h, clean_a, ev_h, ev_a):
                                    continue

                                status_obj = entity.get('status') or {}
                                status_type = (status_obj.get('type') or '').lower()
                                
                                matching_events.append({
                                    'source': 'sofascore',
                                    'event_id': event_id,
                                    'home': ev_h,
                                    'away': ev_a,
                                    'dt_est': dt_est,
                                    'status_type': status_type,
                                    'query': q,
                                    'day_diff': day_diff
                                })
        except Exception:
            pass

    if not matching_events:
        return None

    # Sort matching events primarily by exact day matching, then start time
    matching_events.sort(key=lambda x: (x.get('day_diff', 0), x['dt_est']))

    idx = min(match_index, len(matching_events) - 1)
    target_event = matching_events[idx]

    event_id = target_event['event_id']
    try:
        time.sleep(SOFASCORE_DELAY)
        det_resp = session.get(f"https://api.sofascore.com/api/v1/event/{event_id}", timeout=5)
        if det_resp.status_code == 200:
            det_entity = det_resp.json().get('event', {})
            status_obj = det_entity.get('status') or {}
            status_type = (status_obj.get('type') or '').lower()
            target_event['status_type'] = status_type
            target_event['is_final'] = True if status_type in ('finished', 'ended') else (False if status_type in ('notstarted', 'inprogress', 'live', 'in_progress') else None)
            
            sport_upper = (sport or '').upper()
            is_mma = sport_upper in ('UFC', 'MMA') or det_entity.get('tournament', {}).get('category', {}).get('slug') == 'mma' or det_entity.get('homeTeam', {}).get('sport', {}).get('slug') == 'mma'
            
            is_tennis = sport_upper in ('TEN', 'TENNIS') or det_entity.get('tournament', {}).get('category', {}).get('sport', {}).get('name') == 'Tennis' or det_entity.get('homeTeam', {}).get('sport', {}).get('slug') == 'tennis'
            
            if is_mma and target_event.get('is_final'):
                duration, winner_code, win_type, final_round = calculate_mma_fight_duration(det_entity)
                if winner_code == 1:
                    target_event['home_score'] = duration
                    target_event['away_score'] = 0.0
                elif winner_code == 2:
                    target_event['home_score'] = 0.0
                    target_event['away_score'] = duration
                elif winner_code == 3:
                    target_event['home_score'] = 0.0
                    target_event['away_score'] = 0.0
                else:
                    target_event['home_score'] = duration
                    target_event['away_score'] = 0.0
                target_event['mma_win_type'] = win_type
                target_event['mma_final_round'] = final_round
            elif is_tennis:
                h_score_obj = det_entity.get('homeScore') or {}
                a_score_obj = det_entity.get('awayScore') or {}
                # Sum period1..period5 games won
                h_games = sum(h_score_obj.get(f'period{i}', 0) or 0 for i in range(1, 6))
                a_games = sum(a_score_obj.get(f'period{i}', 0) or 0 for i in range(1, 6))
                
                # Check player alignment between queried home/away and SofaScore home/away
                ev_h = target_event.get('home', '')
                ev_a = target_event.get('away', '')
                clean_h_words = set(re.sub(r'[^a-zA-Z\s]', '', home.lower()).split())
                clean_a_words = set(re.sub(r'[^a-zA-Z\s]', '', away.lower()).split())
                ev_h_words = set(re.sub(r'[^a-zA-Z\s]', '', ev_h.lower()).split())
                ev_a_words = set(re.sub(r'[^a-zA-Z\s]', '', ev_a.lower()).split())
                
                normal_match = len(clean_h_words & ev_h_words) + len(clean_a_words & ev_a_words)
                inverted_match = len(clean_h_words & ev_a_words) + len(clean_a_words & ev_h_words)
                
                h_sets = h_score_obj.get('display') if h_score_obj.get('display') is not None else h_score_obj.get('current')
                a_sets = a_score_obj.get('display') if a_score_obj.get('display') is not None else a_score_obj.get('current')
                
                if inverted_match > normal_match:
                    assigned_h_games, assigned_a_games = a_games, h_games
                    assigned_h_sets, assigned_a_sets = a_sets, h_sets
                else:
                    assigned_h_games, assigned_a_games = h_games, a_games
                    assigned_h_sets, assigned_a_sets = h_sets, a_sets

                if assigned_h_games > 0 or assigned_a_games > 0:
                    target_event['home_score'] = float(assigned_h_games)
                    target_event['away_score'] = float(assigned_a_games)
                else:
                    target_event['home_score'] = float(assigned_h_sets) if assigned_h_sets is not None else None
                    target_event['away_score'] = float(assigned_a_sets) if assigned_a_sets is not None else None
                    
                target_event['home_reg_score'] = float(assigned_h_sets) if assigned_h_sets is not None else None
                target_event['away_reg_score'] = float(assigned_a_sets) if assigned_a_sets is not None else None
            else:
                h_score_obj = det_entity.get('homeScore') or {}
                a_score_obj = det_entity.get('awayScore') or {}
                target_event['home_score'] = h_score_obj.get('display') if h_score_obj.get('display') is not None else h_score_obj.get('current')
                target_event['away_score'] = a_score_obj.get('display') if a_score_obj.get('display') is not None else a_score_obj.get('current')
    except Exception:
        pass

    return target_event


ESPN_SPORT_MAP = {
    'CFB': 'football/college-football',
    'NCAAF': 'football/college-football',
    'NCAAFB': 'football/college-football',
    'NFL': 'football/nfl',
    'NBA': 'basketball/nba',
    'WNBA': 'basketball/wnba',
    'NHL': 'hockey/nhl',
    'CBB': 'basketball/mens-college-basketball',
    'NCAAB': 'basketball/mens-college-basketball',
    'TEN': 'tennis',
    'TENNIS': 'tennis',
    'ATP': 'tennis',
    'WTA': 'tennis',
    'UFC': 'mma/ufc',
    'MMA': 'mma/ufc',
    'SOC': 'soccer/all',
    'SOCCER': 'soccer/all',
    'WSOC': 'soccer/all',
    'MLS': 'soccer/usa.1',
}

SOFASCORE_DELAY = 1.5  # Rate limit delay for SofaScore to prevent 403s


def clean_team_name_fuzzy(name):
    s = re.sub(r'[^\w\s]', ' ', (name or '').lower())
    s = ' '.join(s.split())
    s = re.sub(r'\bst\b', 'state', s)
    s = re.sub(r'\bu\b', 'university', s)
    s = re.sub(r'\be\b', 'eastern', s)
    s = re.sub(r'\bw\b', 'western', s)
    s = re.sub(r'\bn\b', 'northern', s)
    s = re.sub(r'\bs\b', 'southern', s)
    s = re.sub(r'\bnc\b', 'north carolina', s)
    return s


def fetch_espn_schedule(sport, target_date):
    """
    Fetches full schedule, scores, and exact start times from ESPN API.
    For CFB/NCAAF, queries both FBS (groups=80) and FCS (groups=81).
    For Tennis (TEN/ATP/WTA), queries both ATP and WTA public scoreboards.
    Fast, public, free, zero rate-limits.
    """
    sport_key = (sport or '').upper().strip()
    espn_path = ESPN_SPORT_MAP.get(sport_key)
    if not espn_path:
        return []

    d_str = target_date.strftime('%Y%m%d') if target_date else datetime.datetime.now().strftime('%Y%m%d')
    s = cffi_requests.Session(impersonate='chrome120') if HAS_CURL_CFFI else cffi_requests.Session()

    if espn_path == 'tennis':
        all_events = []
        seen_ids = set()
        for tour in ['atp', 'wta']:
            url = f"https://site.api.espn.com/apis/site/v2/sports/tennis/{tour}/scoreboard"
            try:
                r = s.get(url, timeout=10)
                if r.status_code != 200:
                    continue
                data = r.json()
                for ev in data.get('events', []):
                    t_name = ev.get('name', '')
                    for g in ev.get('groupings', []):
                        for comp in g.get('competitions', []):
                            cid = comp.get('id')
                            if cid in seen_ids:
                                continue
                            seen_ids.add(cid)
                            comps = comp.get('competitors', [])
                            if len(comps) < 2:
                                continue
                            p0, p1 = comps[0], comps[1]
                            h_ath = p0.get('athlete') or p0.get('roster') or {}
                            a_ath = p1.get('athlete') or p1.get('roster') or {}
                            h_name = h_ath.get('displayName') or h_ath.get('fullName') or ''
                            a_name = a_ath.get('displayName') or a_ath.get('fullName') or ''
                            if not h_name or not a_name or 'TBD' in (h_name, a_name):
                                continue

                            date_utc = comp.get('date') or comp.get('startDate')
                            dt_est = datetime.datetime.fromisoformat(date_utc.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York')) if date_utc else None

                            st = comp.get('status', {}).get('type', {})
                            is_final = st.get('completed', False)
                            st_name = (st.get('name') or '').upper()
                            status_type = 'finished' if is_final else ('inprogress' if 'IN_PROGRESS' in st_name or 'LIVE' in st_name else 'notstarted')

                            h_ls = [x.get('value', 0) for x in p0.get('linescores', [])]
                            a_ls = [x.get('value', 0) for x in p1.get('linescores', [])]
                            h_games = sum(h_ls)
                            a_games = sum(a_ls)
                            h_sets = sum(1 for x in p0.get('linescores', []) if x.get('winner'))
                            a_sets = sum(1 for x in p1.get('linescores', []) if x.get('winner'))

                            h_score = float(h_games) if (h_games > 0 or a_games > 0) else (float(h_sets) if is_final else None)
                            a_score = float(a_games) if (h_games > 0 or a_games > 0) else (float(a_sets) if is_final else None)
                            h_reg = float(h_sets) if (h_sets > 0 or a_sets > 0) else None
                            a_reg = float(a_sets) if (h_sets > 0 or a_sets > 0) else None

                            all_events.append({
                                'source': 'ESPN Tennis API',
                                'home': h_name,
                                'away': a_name,
                                'home_abbr': '',
                                'away_abbr': '',
                                'dt_est': dt_est,
                                'is_final': is_final,
                                'status_type': status_type,
                                'home_score': h_score,
                                'away_score': a_score,
                                'home_reg_score': h_reg,
                                'away_reg_score': a_reg,
                                'tournament': t_name,
                            })
            except Exception:
                pass
        return all_events

    if espn_path == 'mma/ufc':
        all_events = []
        seen_ids = set()
        urls_to_try = [f"https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard?dates={d_str}"]
        if target_date:
            prev_d_str = (target_date - datetime.timedelta(days=1)).strftime('%Y%m%d')
            urls_to_try.append(f"https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard?dates={prev_d_str}")
        urls_to_try.append("https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard")

        for url in urls_to_try:
            try:
                r = s.get(url, timeout=10)
                if r.status_code == 200:
                    data = r.json()
                    events_list = data.get('events', [])
                    if not events_list:
                        continue
                    for ev in events_list:
                        for comp in ev.get('competitions', []):
                            cid = comp.get('id')
                            if cid in seen_ids:
                                continue
                            seen_ids.add(cid)
                            comps = comp.get('competitors', [])
                            if len(comps) < 2:
                                continue
                            p0, p1 = comps[0], comps[1]
                            h_name = p0.get('athlete', {}).get('displayName', '')
                            a_name = p1.get('athlete', {}).get('displayName', '')
                            if not h_name or not a_name:
                                continue

                            date_utc = comp.get('date') or ev.get('date')
                            dt_est = datetime.datetime.fromisoformat(date_utc.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York')) if date_utc else None

                            st = comp.get('status', {}).get('type', {})
                            is_final = st.get('completed', False)
                            st_name = (st.get('name') or '').upper()
                            status_type = 'finished' if is_final else ('inprogress' if 'IN_PROGRESS' in st_name or 'LIVE' in st_name else 'notstarted')

                            h_winner = p0.get('winner', False)
                            a_winner = p1.get('winner', False)
                            h_score = 1.0 if h_winner else (0.0 if a_winner else None)
                            a_score = 1.0 if a_winner else (0.0 if h_winner else None)

                            all_events.append({
                                'source': 'ESPN UFC API',
                                'home': h_name,
                                'away': a_name,
                                'home_abbr': '',
                                'away_abbr': '',
                                'dt_est': dt_est,
                                'is_final': is_final,
                                'status_type': status_type,
                                'home_score': h_score,
                                'away_score': a_score,
                                'home_reg_score': h_score,
                                'away_reg_score': a_score,
                                'event_name': ev.get('name', ''),
                            })
                    if all_events:
                        break
            except Exception:
                pass
        return all_events

    group_ids = ["80", "81"] if sport_key in ('CFB', 'NCAAF', 'NCAAFB') else [None]
    all_events = []
    seen_ids = set()

    for gid in group_ids:
        limit = 500 if 'soccer' in espn_path else 200
        url = f"https://site.api.espn.com/apis/site/v2/sports/{espn_path}/scoreboard?dates={d_str}&limit={limit}"
        if gid:
            url += f"&groups={gid}"
        try:
            r = s.get(url, timeout=10)
            if r.status_code != 200:
                continue
            data = r.json()
            for ev in data.get('events', []):
                eid = ev.get('id')
                if eid in seen_ids:
                    continue
                seen_ids.add(eid)

                date_utc = ev.get('date')
                if not date_utc:
                    continue
                try:
                    dt_est = datetime.datetime.fromisoformat(date_utc.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York'))
                except Exception:
                    continue
                comps = ev.get('competitions', [{}])[0].get('competitors', [])
                if len(comps) < 2:
                    continue
                home = next((c for c in comps if c.get('homeAway') == 'home'), comps[0])
                away = next((c for c in comps if c.get('homeAway') == 'away'), comps[1])

                h_name = home.get('team', {}).get('displayName') or home.get('team', {}).get('name') or ''
                a_name = away.get('team', {}).get('displayName') or away.get('team', {}).get('name') or ''
                h_abbr = home.get('team', {}).get('abbreviation') or ''
                a_abbr = away.get('team', {}).get('abbreviation') or ''

                status_name = (ev.get('status', {}).get('type', {}).get('name') or '').upper()
                is_final = ev.get('status', {}).get('type', {}).get('completed', False)
                status_type = 'finished' if is_final else ('inprogress' if 'IN_PROGRESS' in status_name or 'LIVE' in status_name else 'notstarted')

                h_score = int(home.get('score')) if home.get('score') is not None and str(home.get('score')).isdigit() else None
                a_score = int(away.get('score')) if away.get('score') is not None and str(away.get('score')).isdigit() else None

                all_events.append({
                    'source': 'ESPN Scoreboard API',
                    'home': h_name,
                    'away': a_name,
                    'home_abbr': h_abbr,
                    'away_abbr': a_abbr,
                    'dt_est': dt_est,
                    'is_final': is_final,
                    'status_type': status_type,
                    'home_score': h_score,
                    'away_score': a_score,
                })
        except Exception as e:
            pass

    return all_events


def match_espn_game(home, away, espn_events, sport='CFB'):
    """
    Finds the best matching ESPN event for a given (home, away) matchup using fuzzy token matching.
    Supports both direct and inverted player/team orientation for Tennis, UFC, and Soccer (neutral venues).
    """
    if not espn_events:
        return None
    try:
        from thefuzz import fuzz
    except ImportError:
        fuzz = None
        import difflib

    best_match = None
    best_score = 0
    clean_h = clean_team_name_fuzzy(home)
    clean_a = clean_team_name_fuzzy(away)
    sport_upper = str(sport).upper().strip()
    is_individual = sport_upper in ('TEN', 'TENNIS', 'ATP', 'WTA', 'UFC', 'MMA')
    is_soccer = sport_upper in ('SOC', 'SOCCER', 'WSOC', 'MLS') or sport_upper.startswith('SOC')
    allow_inverted = is_individual or is_soccer

    for ev in espn_events:
        ev_h_clean = clean_team_name_fuzzy(ev['home'])
        ev_a_clean = clean_team_name_fuzzy(ev['away'])

        if fuzz:
            h_sc = fuzz.token_set_ratio(clean_h, ev_h_clean)
            a_sc = fuzz.token_set_ratio(clean_a, ev_a_clean)
        else:
            h_sc = int(difflib.SequenceMatcher(None, clean_h, ev_h_clean).ratio() * 100)
            a_sc = int(difflib.SequenceMatcher(None, clean_a, ev_a_clean).ratio() * 100)

        if ev.get('home_abbr') and home.upper().strip() == ev['home_abbr']:
            h_sc = max(h_sc, 100)
        if ev.get('away_abbr') and away.upper().strip() == ev['away_abbr']:
            a_sc = max(a_sc, 100)

        tot_sc = h_sc + a_sc
        if h_sc >= 65 and a_sc >= 65 and tot_sc > best_score:
            best_score = tot_sc
            best_match = ev

        if allow_inverted:
            if fuzz:
                h_sc_inv = fuzz.token_set_ratio(clean_h, ev_a_clean)
                a_sc_inv = fuzz.token_set_ratio(clean_a, ev_h_clean)
            else:
                h_sc_inv = int(difflib.SequenceMatcher(None, clean_h, ev_a_clean).ratio() * 100)
                a_sc_inv = int(difflib.SequenceMatcher(None, clean_a, ev_h_clean).ratio() * 100)
            tot_sc_inv = h_sc_inv + a_sc_inv
            min_thresh = 65 if is_individual else 70
            if h_sc_inv >= min_thresh and a_sc_inv >= min_thresh and tot_sc_inv > best_score:
                best_score = tot_sc_inv
                best_match = dict(ev)
                best_match['home'] = ev['away']
                best_match['away'] = ev['home']
                best_match['home_score'], best_match['away_score'] = ev.get('away_score'), ev.get('home_score')
                best_match['home_reg_score'], best_match['away_reg_score'] = ev.get('away_reg_score'), ev.get('home_reg_score')

    return best_match


_AGY_CONSECUTIVE_FAILURES = 0
_AGY_DISABLED = False


def find_codex_binary():
    codex_bin = os.environ.get("CODEX_BIN", "codex")
    if shutil.which(codex_bin):
        return shutil.which(codex_bin)
    for candidate in [
        "/usr/bin/codex",
        "/usr/local/bin/codex",
        "/opt/homebrew/bin/codex",
        "/Applications/ChatGPT.app/Contents/Resources/codex",
        "/Applications/Codex.app/Contents/Resources/codex",
    ]:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def search_codex_web_fallback(home, away, sport, target_date, conn=None, translations=None):
    """
    Invokes OpenAI via Codex CLI with live web search enabled (matching openai-business.sh / openai-business.py).
    Does NOT use an OpenAI API key. Uses local/remote ChatGPT account session in Codex CLI.
    """
    codex_bin = find_codex_binary()
    if not codex_bin:
        return None

    configured_candidates = os.environ.get("OPENAI_MODEL_CANDIDATES", "").strip()
    if configured_candidates:
        models = [m.strip() for m in configured_candidates.split(",") if m.strip()]
    elif os.environ.get("OPENAI_MODEL"):
        models = [os.environ.get("OPENAI_MODEL").strip()]
    else:
        models = ["gpt-5.6-sol", "gpt-6-astra", "gpt-5.6-luna", "gpt-5.6-terra"]

    prompt = (
        f"Search the web for the official {sport} match between '{home}' and '{away}' on {target_date.strftime('%B %d, %Y')}. "
        f"Provide the exact kickoff/start time in US Eastern Time (EST/EDT, format YYYY-MM-DD HH:MM), whether it has finished, "
        f"and the final score if finished.\n\n"
        f"Reply ONLY in valid JSON with this exact format:\n"
        f'{{"matched": true, "date_est": "YYYY-MM-DD HH:MM", "home_standard": "Canonical Home Team", "away_standard": "Canonical Away Team", "is_final": true, "home_score": 2, "away_score": 1}}\n'
        f'If no such match exists, reply ONLY: {{"matched": false}}'
    )

    reasoning_effort = os.environ.get("OPENAI_REASONING_EFFORT", "low").strip()
    web_search_mode = "live"

    import tempfile
    from pathlib import Path

    for model in models:
        print(f"   [Codex CLI] Searching web via {model} (reasoning: {reasoning_effort}, search: {web_search_mode})...", flush=True)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as out_file:
            out_path = out_file.name

        cmd = [
            codex_bin,
            "exec",
            "-m", model,
            "-c", f"model_reasoning_effort={reasoning_effort}",
            "-c", f'web_search="{web_search_mode}"',
            "--ephemeral",
            "--dangerously-bypass-approvals-and-sandbox",
            "-o", out_path,
        ]

        try:
            proc = subprocess.run(
                cmd,
                input=prompt,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=45,
            )

            out_content = ""
            if Path(out_path).is_file():
                out_content = Path(out_path).read_text(encoding="utf-8", errors="replace").strip()
                try:
                    os.unlink(out_path)
                except Exception:
                    pass

            if not out_content and proc.stdout:
                out_content = proc.stdout.strip()

            data = None
            m = re.search(r'\{.*\}', out_content, re.DOTALL)
            if m:
                try:
                    data = json.loads(m.group(0))
                except Exception:
                    pass

            if proc.returncode == 0 and isinstance(data, dict):
                if data.get("matched") is True and data.get("date_est"):
                    m_date = re.search(r'(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})', data["date_est"].strip())
                    if m_date:
                        d_str, t_str = m_date.groups()
                        dt_naive = datetime.datetime.strptime(f"{d_str} {t_str}", "%Y-%m-%d %H:%M")
                        dt_est = dt_naive.replace(tzinfo=ZoneInfo('America/New_York'))
                        is_fin = bool(data.get("is_final", False))
                        h_sc = data.get("home_score")
                        a_sc = data.get("away_score")
                        try:
                            h_sc = int(h_sc) if h_sc is not None else None
                        except Exception:
                            h_sc = None
                        try:
                            a_sc = int(a_sc) if a_sc is not None else None
                        except Exception:
                            a_sc = None

                        home_std = (data.get("home_standard") or home).strip()
                        away_std = (data.get("away_standard") or away).strip()

                        if conn:
                            if home_std and home_std.lower() != home.strip().lower():
                                save_team_translation(conn, sport, home, home_std, source="codex")
                                if translations is not None:
                                    translations[(sport.upper(), home.lower().strip())] = home_std
                            if away_std and away_std.lower() != away.strip().lower():
                                save_team_translation(conn, sport, away, away_std, source="codex")
                                if translations is not None:
                                    translations[(sport.upper(), away.lower().strip())] = away_std

                        return {
                            'source': f'codex_{model}',
                            'home': home_std,
                            'away': away_std,
                            'dt_est': dt_est,
                            'is_final': is_fin,
                            'home_score': h_sc,
                            'away_score': a_sc,
                            'status_type': 'finished' if is_fin else 'scheduled',
                            'raw_response': out_content
                        }

            # Check for 429 rate limit and try rotating account via codex_accounts if available
            err_msg = proc.stderr.strip() or proc.stdout.strip()
            try:
                from openai.codex_accounts import is_rate_limit_error, handle_rate_limit
                if is_rate_limit_error(err_msg):
                    print(f"   [Codex CLI] 429 rate limit on {model}. Attempting account rotation...", flush=True)
                    if handle_rate_limit(error_text=err_msg, model=model):
                        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as retry_file:
                            retry_out_path = retry_file.name
                        cmd[-1] = retry_out_path
                        retry_proc = subprocess.run(
                            cmd,
                            input=prompt,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            timeout=45,
                        )
                        if Path(retry_out_path).is_file():
                            retry_content = Path(retry_out_path).read_text(encoding="utf-8", errors="replace").strip()
                            try:
                                os.unlink(retry_out_path)
                            except Exception:
                                pass
                            m_ret = re.search(r'\{.*\}', retry_content, re.DOTALL)
                            if m_ret:
                                retry_data = json.loads(m_ret.group(0))
                                if retry_data.get("matched") is True and retry_data.get("date_est"):
                                    m_date = re.search(r'(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})', retry_data["date_est"].strip())
                                    if m_date:
                                        d_str, t_str = m_date.groups()
                                        dt_naive = datetime.datetime.strptime(f"{d_str} {t_str}", "%Y-%m-%d %H:%M")
                                        dt_est = dt_naive.replace(tzinfo=ZoneInfo('America/New_York'))
                                        is_fin = bool(retry_data.get("is_final", False))
                                        h_sc = retry_data.get("home_score")
                                        a_sc = retry_data.get("away_score")
                                        return {
                                            'source': f'codex_{model}',
                                            'home': (retry_data.get("home_standard") or home).strip(),
                                            'away': (retry_data.get("away_standard") or away).strip(),
                                            'dt_est': dt_est,
                                            'is_final': is_fin,
                                            'home_score': int(h_sc) if h_sc is not None else None,
                                            'away_score': int(a_sc) if a_sc is not None else None,
                                            'status_type': 'finished' if is_fin else 'scheduled',
                                            'raw_response': retry_content
                                        }
            except Exception:
                pass

        except Exception as exc:
            print(f"   [Codex CLI Warning] {model}: {exc}")

    return None


def search_agy_fallback(home, away, sport, target_date, conn=None, translations=None, model="gemini-3.8-flash", effort="low"):
    global _AGY_CONSECUTIVE_FAILURES, _AGY_DISABLED

    # 1. Try OpenAI via Codex CLI with live web search first (like openai-business.sh)
    codex_res = search_codex_web_fallback(home, away, sport, target_date, conn=conn, translations=translations)
    if codex_res:
        return codex_res

    if _AGY_DISABLED:
        return None

    prompt = (
        f"Search the web for the real {sport} match between '{home}' and '{away}' played on/around {target_date.strftime('%B %d, %Y')}. "
        f"Provide the exact start time in US Eastern Time (EST/EDT), game final status and final score if finished, "
        f"and the standard/canonical team names used on FlashScore, Sofascore, or ESPN.\n\n"
        f"Reply ONLY in valid JSON with this exact format:\n"
        f"{{\n"
        f'  "matched": true,\n'
        f'  "date_est": "YYYY-MM-DD HH:MM",\n'
        f'  "home_standard": "Canonical Home Team Name",\n'
        f'  "away_standard": "Canonical Away Team Name",\n'
        f'  "is_final": true,\n'
        f'  "home_score": 2,\n'
        f'  "away_score": 1\n'
        f"}}\n"
        f'If no such match exists on {target_date.strftime("%Y-%m-%d")}, reply ONLY: {{"matched": false}}'
    )

    agy_path = shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")
    if not os.path.exists(agy_path):
        return None

    try:
        res = subprocess.run(
            [agy_path, "--print", prompt, f"--model={model}", f"--effort={effort}", "--dangerously-skip-permissions"],
            capture_output=True, text=True, timeout=45
        )
        if res.returncode != 0:
            _AGY_CONSECUTIVE_FAILURES += 1
            if _AGY_CONSECUTIVE_FAILURES >= 5:
                _AGY_DISABLED = True
                print(f"   ⚠️ [agy CLI] Too many consecutive failures ({_AGY_CONSECUTIVE_FAILURES}); disabling agy fallback for this run.")
            return None

        text = (res.stdout or "").strip()
        _AGY_CONSECUTIVE_FAILURES = 0

        # 1. Parse JSON response from AGY
        data = None
        json_match = re.search(r'\{.*\}', text, re.DOTALL)
        if json_match:
            try:
                import json
                data = json.loads(json_match.group(0))
            except Exception:
                pass

        if data and data.get("matched") is True and data.get("date_est"):
            date_time_str = data["date_est"].strip()
            m = re.search(r'(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})', date_time_str)
            if m:
                d_str, t_str = m.groups()
                dt_naive = datetime.datetime.strptime(f"{d_str} {t_str}", "%Y-%m-%d %H:%M")
                dt_est = dt_naive.replace(tzinfo=ZoneInfo('America/New_York'))

                home_std = (data.get("home_standard") or "").strip()
                away_std = (data.get("away_standard") or "").strip()
                is_fin = bool(data.get("is_final", False))
                h_sc = data.get("home_score")
                a_sc = data.get("away_score")
                try:
                    h_sc = int(h_sc) if h_sc is not None else None
                except Exception:
                    h_sc = None
                try:
                    a_sc = int(a_sc) if a_sc is not None else None
                except Exception:
                    a_sc = None

                status_type = 'finished' if is_fin else 'scheduled'

                if conn:
                    if home_std and home_std.lower() != home.strip().lower():
                        save_team_translation(conn, sport, home, home_std, source="agy")
                        if translations is not None:
                            translations[(sport.upper(), home.lower().strip())] = home_std
                    if away_std and away_std.lower() != away.strip().lower():
                        save_team_translation(conn, sport, away, away_std, source="agy")
                        if translations is not None:
                            translations[(sport.upper(), away.lower().strip())] = away_std

                return {
                    'source': 'agy_cli',
                    'home': home_std or home,
                    'away': away_std or away,
                    'dt_est': dt_est,
                    'is_final': is_fin,
                    'home_score': h_sc,
                    'away_score': a_sc,
                    'status_type': status_type,
                    'raw_response': text
                }

        # 2. Text regex fallback if JSON was omitted or partial
        match = re.search(r'(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})', text)
        if match:
            date_str, time_str = match.groups()
            dt_naive = datetime.datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
            dt_est = dt_naive.replace(tzinfo=ZoneInfo('America/New_York'))
            return {
                'source': 'agy_cli',
                'home': home,
                'away': away,
                'dt_est': dt_est,
                'status_type': 'scheduled',
                'raw_response': text
            }
    except Exception as e:
        _AGY_CONSECUTIVE_FAILURES += 1
        if _AGY_CONSECUTIVE_FAILURES >= 5:
            _AGY_DISABLED = True
            print(f"   ⚠️ [agy CLI] Too many consecutive failures ({_AGY_CONSECUTIVE_FAILURES}); disabling agy fallback for this run.")
        print(f"   [agy CLI Error] {e}")

    return None


MERGE_SPORTS_DATA_COLUMNS_SQL = """
    UPDATE sports.data m
    SET 
        pk_id = COALESCE(m.pk_id, d.pk_id),
        dk_id = COALESCE(m.dk_id, d.dk_id),
        sbd_id = COALESCE(m.sbd_id, d.sbd_id),
        sr_id = COALESCE(m.sr_id, d.sr_id),
        sharpapi_id = COALESCE(m.sharpapi_id, d.sharpapi_id),
        rot = COALESCE(m.rot, d.rot),
        date = CASE WHEN m.date::time = '00:00:00' AND d.date::time != '00:00:00' THEN d.date ELSE m.date END,
        tickets_dk = COALESCE(m.tickets_dk, d.tickets_dk),
        cash_dk = COALESCE(m.cash_dk, d.cash_dk),
        tickets_dk_t = COALESCE(m.tickets_dk_t, d.tickets_dk_t),
        cash_dk_t = COALESCE(m.cash_dk_t, d.cash_dk_t),
        tickets_dk_ml = COALESCE(m.tickets_dk_ml, d.tickets_dk_ml),
        cash_dk_ml = COALESCE(m.cash_dk_ml, d.cash_dk_ml),
        line_spread_dk = COALESCE(m.line_spread_dk, d.line_spread_dk),
        line_total_dk = COALESCE(m.line_total_dk, d.line_total_dk),
        line_moneyline_dk = COALESCE(m.line_moneyline_dk, d.line_moneyline_dk),
        tickets_circa = COALESCE(m.tickets_circa, d.tickets_circa),
        cash_circa = COALESCE(m.cash_circa, d.cash_circa),
        tickets_circa_t = COALESCE(m.tickets_circa_t, d.tickets_circa_t),
        cash_circa_t = COALESCE(m.cash_circa_t, d.cash_circa_t),
        tickets_circa_ml = COALESCE(m.tickets_circa_ml, d.tickets_circa_ml),
        cash_circa_ml = COALESCE(m.cash_circa_ml, d.cash_circa_ml),
        tickets_mgm = COALESCE(m.tickets_mgm, d.tickets_mgm),
        cash_mgm = COALESCE(m.cash_mgm, d.cash_mgm),
        tickets_mgm_t = COALESCE(m.tickets_mgm_t, d.tickets_mgm_t),
        cash_mgm_t = COALESCE(m.cash_mgm_t, d.cash_mgm_t),
        tickets_mgm_ml = COALESCE(m.tickets_mgm_ml, d.tickets_mgm_ml),
        cash_mgm_ml = COALESCE(m.cash_mgm_ml, d.cash_mgm_ml),
        line_spread_mgm = COALESCE(m.line_spread_mgm, d.line_spread_mgm),
        line_total_mgm = COALESCE(m.line_total_mgm, d.line_total_mgm),
        line_moneyline_mgm = COALESCE(m.line_moneyline_mgm, d.line_moneyline_mgm),
        tickets_sbd = COALESCE(m.tickets_sbd, d.tickets_sbd),
        cash_sbd = COALESCE(m.cash_sbd, d.cash_sbd),
        tickets_sbd_t = COALESCE(m.tickets_sbd_t, d.tickets_sbd_t),
        cash_sbd_t = COALESCE(m.cash_sbd_t, d.cash_sbd_t),
        tickets_sbd_ml = COALESCE(m.tickets_sbd_ml, d.tickets_sbd_ml),
        cash_sbd_ml = COALESCE(m.cash_sbd_ml, d.cash_sbd_ml),
        tickets_pk = COALESCE(m.tickets_pk, d.tickets_pk),
        cash_pk = COALESCE(m.cash_pk, d.cash_pk),
        tickets_pk_t = COALESCE(m.tickets_pk_t, d.tickets_pk_t),
        cash_pk_t = COALESCE(m.cash_pk_t, d.cash_pk_t),
        tickets_pk_ml = COALESCE(m.tickets_pk_ml, d.tickets_pk_ml),
        cash_pk_ml = COALESCE(m.cash_pk_ml, d.cash_pk_ml),
        total_wagered_pk = COALESCE(m.total_wagered_pk, d.total_wagered_pk),
        num_bets_pk = COALESCE(m.num_bets_pk, d.num_bets_pk),
        lm_spread_change_pk = COALESCE(m.lm_spread_change_pk, d.lm_spread_change_pk),
        lm_total_change_pk = COALESCE(m.lm_total_change_pk, d.lm_total_change_pk),
        lm_ml_change_pk = COALESCE(m.lm_ml_change_pk, d.lm_ml_change_pk),
        close_spread_pk = COALESCE(m.close_spread_pk, d.close_spread_pk),
        close_total_pk = COALESCE(m.close_total_pk, d.close_total_pk),
        close_ml_pk = COALESCE(m.close_ml_pk, d.close_ml_pk),
        juice_spread_dk = COALESCE(m.juice_spread_dk, d.juice_spread_dk),
        juice_total_dk = COALESCE(m.juice_total_dk, d.juice_total_dk),
        juice_spread_circa = COALESCE(m.juice_spread_circa, d.juice_spread_circa),
        juice_total_circa = COALESCE(m.juice_total_circa, d.juice_total_circa),
        juice_spread_mgm = COALESCE(m.juice_spread_mgm, d.juice_spread_mgm),
        juice_total_mgm = COALESCE(m.juice_total_mgm, d.juice_total_mgm),
        juice_moneyline_mgm = COALESCE(m.juice_moneyline_mgm, d.juice_moneyline_mgm),
        gap = COALESCE(m.gap, d.gap),
        gap_t = COALESCE(m.gap_t, d.gap_t),
        gap_a = COALESCE(m.gap_a, d.gap_a),
        is_final = CASE 
            WHEN m.status IN ('notstarted', 'scheduled') THEN FALSE
            WHEN m.date::date != d.date::date THEN m.is_final
            ELSE COALESCE(m.is_final, d.is_final)
        END,
        is_overtime = CASE 
            WHEN m.status IN ('notstarted', 'scheduled') THEN FALSE
            WHEN m.date::date != d.date::date THEN m.is_overtime
            ELSE COALESCE(m.is_overtime, d.is_overtime)
        END,
        home_score = CASE 
            WHEN m.status IN ('notstarted', 'scheduled') THEN NULL
            WHEN m.date::date != d.date::date THEN m.home_score
            ELSE COALESCE(m.home_score, d.home_score)
        END,
        away_score = CASE 
            WHEN m.status IN ('notstarted', 'scheduled') THEN NULL
            WHEN m.date::date != d.date::date THEN m.away_score
            ELSE COALESCE(m.away_score, d.away_score)
        END,
        home_reg_score = CASE 
            WHEN m.status IN ('notstarted', 'scheduled') THEN NULL
            WHEN m.date::date != d.date::date THEN m.home_reg_score
            ELSE COALESCE(m.home_reg_score, d.home_reg_score)
        END,
        away_reg_score = CASE 
            WHEN m.status IN ('notstarted', 'scheduled') THEN NULL
            WHEN m.date::date != d.date::date THEN m.away_reg_score
            ELSE COALESCE(m.away_reg_score, d.away_reg_score)
        END,
        status = CASE 
            WHEN m.status IN ('notstarted', 'scheduled') THEN m.status
            WHEN m.date::date != d.date::date THEN m.status
            ELSE COALESCE(m.status, d.status)
        END,
        status_updated_at = CASE
            WHEN m.date::date != d.date::date THEN m.status_updated_at
            ELSE COALESCE(m.status_updated_at, d.status_updated_at)
        END,
        start_time_confirmed = COALESCE(m.start_time_confirmed, d.start_time_confirmed)
    FROM sports.data d
    WHERE m.id = %s AND d.id = %s;
"""


def _merge_duplicate_batch(cur, master_id, dup_ids, dry_run=False, canonical_away=None, canonical_home=None):
    if not dup_ids:
        return 0, 0

    # Safety guard: Never merge rows across different calendar dates separated by > 24 hours
    cur.execute("SELECT id, date FROM sports.data WHERE id = ANY(%s);", ([master_id] + list(dup_ids),))
    row_info = {r[0]: r[1] for r in cur.fetchall()}
    m_date = row_info.get(master_id)
    if m_date:
        valid_dup_ids = []
        for d_id in dup_ids:
            d_date = row_info.get(d_id)
            if not d_date:
                valid_dup_ids.append(d_id)
                continue
            if abs((m_date - d_date).total_seconds()) > 86400:
                print(f"⚠️ [Duplicate Merge Guard] Refusing to merge ID {d_id} ({d_date}) into Master ID {master_id} ({m_date}): dates differ by > 24 hours!", flush=True)
                continue
            valid_dup_ids.append(d_id)
        dup_ids = valid_dup_ids

    if not dup_ids:
        return 0, 0

    cur.execute("SELECT COUNT(*) FROM temp.picks WHERE sports_data_id = ANY(%s);", (dup_ids,))
    p_count = cur.fetchone()[0]
    if dry_run:
        return p_count, len(dup_ids)

    if p_count > 0:
        cur.execute("UPDATE temp.picks SET sports_data_id = %s WHERE sports_data_id = ANY(%s);", (master_id, dup_ids))

    for dup_id in dup_ids:
        cur.execute(MERGE_SPORTS_DATA_COLUMNS_SQL, (master_id, dup_id))

    if canonical_away and canonical_home:
        cur.execute("UPDATE sports.data SET away_team = %s, home_team = %s WHERE id = %s;", (canonical_away, canonical_home, master_id))

    cur.execute("DELETE FROM sports.data WHERE id = ANY(%s);", (dup_ids,))
    return p_count, len(dup_ids)


def resolve_sports_data_duplicates(conn, dry_run=False):
    """
    Find duplicate rows in sports.data sharing the same dk_id OR (home_team, away_team, date::date).
    Accounts for MLB doubleheaders by checking distinct dk_id, sbd_id, rot, and start time separation.
    For each duplicate group:
      1. Pick master row (prefer exact start time, non-null sbd_id/dk_id, latest id).
      2. Transfer temp.picks (UPDATE temp.picks SET sports_data_id = master_id WHERE sports_data_id IN (dup_ids)).
      3. Merge columns (dk_id, sbd_id, pk_id, tickets_*, cash_*, line_*, juices, scores) into master row.
      4. Standardize MLB team abbreviations to canonical 3-letter codes.
      5. Delete duplicate rows.
    """
    cur = conn.cursor()

    try:
        from mlb_team_map import normalize_mlb_team
    except ImportError:
        def normalize_mlb_team(x): return str(x).strip()

    merged_count = 0
    picks_transferred = 0
    deleted_count = 0
    processed_ids = set()

    # 1. Duplicate groups sharing the exact same non-empty dk_id ON THE SAME DATE
    cur.execute("""
        SELECT dk_id, array_agg(id ORDER BY 
            CASE WHEN date::time != '00:00:00' THEN 0 ELSE 1 END,
            CASE WHEN sbd_id IS NOT NULL THEN 0 ELSE 1 END,
            id DESC
        )
        FROM sports.data
        WHERE dk_id IS NOT NULL AND dk_id != ''
        GROUP BY dk_id, date::date
        HAVING COUNT(*) > 1;
    """)
    dk_groups = cur.fetchall()

    for dk_id, ids in dk_groups:
        master_id = ids[0]
        dup_ids = ids[1:]

        if master_id in processed_ids or any(d in processed_ids for d in dup_ids):
            continue

        # Check sport and teams for canonical naming
        cur.execute("SELECT UPPER(sport), away_team, home_team FROM sports.data WHERE id = %s;", (master_id,))
        m_row = cur.fetchone()
        c_away, c_home = None, None
        if m_row and m_row[0] in ('MLB', 'BASEBALL'):
            c_away = normalize_mlb_team(m_row[1])
            c_home = normalize_mlb_team(m_row[2])

        p_trans, d_cnt = _merge_duplicate_batch(
            cur, master_id, dup_ids, dry_run=dry_run, canonical_away=c_away, canonical_home=c_home
        )
        picks_transferred += p_trans
        deleted_count += d_cnt
        merged_count += 1
        processed_ids.update(ids)

    # 2. Duplicate groups by normalized team matchup & date (catches cross-format entries e.g. "Baltimore Orioles" vs "BAL")
    cur.execute("""
        SELECT id, dk_id, sbd_id, rot, date, UPPER(sport), away_team, home_team
        FROM sports.data
        WHERE is_final IS NOT TRUE AND date >= CURRENT_DATE - INTERVAL '5 days'
        ORDER BY
            CASE WHEN date::time != '00:00:00' THEN 0 ELSE 1 END,
            CASE WHEN sbd_id IS NOT NULL THEN 0 ELSE 1 END,
            id DESC;
    """)
    all_active_rows = cur.fetchall()

    team_groups = {}
    for r in all_active_rows:
        cid, c_dk, c_sbd, c_rot, c_date, c_sport, c_away, c_home = r
        if cid in processed_ids:
            continue
        sp = (c_sport or '').upper()
        if sp in ('MLB', 'BASEBALL'):
            norm_a = normalize_mlb_team(c_away)
            norm_h = normalize_mlb_team(c_home)
        else:
            norm_a = clean_team_name_fuzzy(c_away) if 'clean_team_name_fuzzy' in globals() else (c_away or '').strip().upper()
            norm_h = clean_team_name_fuzzy(c_home) if 'clean_team_name_fuzzy' in globals() else (c_home or '').strip().upper()
        gdate = c_date.date() if c_date else None
        if not norm_a or not norm_h or not gdate:
            continue
        key = (sp, norm_h, norm_a, gdate)
        team_groups.setdefault(key, []).append(r)

    for (sp, norm_h, norm_a, gdate), candidate_rows in team_groups.items():
        remaining_rows = [r for r in candidate_rows if r[0] not in processed_ids]
        if len(remaining_rows) < 2:
            continue

        # Cluster candidate IDs into distinct physical games (doubleheader differentiation)
        game_buckets = []

        for c_info in remaining_rows:
            c_id, c_dk, c_sbd, c_rot, c_date = c_info[:5]
            placed = False

            for bucket in game_buckets:
                m_id, m_dk, m_sbd, m_rot, m_date = bucket[0][:5]
                is_distinct_dh = False

                # Rule 1: Different non-empty dk_ids (e.g. MLB34500001 vs MLB34500002) -> Doubleheader
                if c_dk and m_dk and c_dk != m_dk:
                    is_distinct_dh = True

                # Rule 2: Different non-empty sbd_ids -> Doubleheader
                if c_sbd and m_sbd and c_sbd != m_sbd:
                    is_distinct_dh = True

                # Rule 3: Different rotation numbers rot -> Doubleheader
                if c_rot is not None and m_rot is not None and c_rot != m_rot:
                    is_distinct_dh = True

                # Rule 4: Both start times non-00:00:00 and separated by >= 120 minutes -> Doubleheader
                if c_date and m_date and c_date.time() != datetime.time(0, 0) and m_date.time() != datetime.time(0, 0):
                    time_diff_min = abs((c_date - m_date).total_seconds()) / 60.0
                    if time_diff_min >= 120:
                        is_distinct_dh = True

                if not is_distinct_dh:
                    bucket.append(c_info)
                    placed = True
                    break

            if not placed:
                game_buckets.append([c_info])

        # Process each physical game bucket
        for bucket in game_buckets:
            if len(bucket) < 2:
                continue

            master_id = bucket[0][0]
            dup_ids = [b[0] for b in bucket[1:]]

            c_away = norm_a if sp in ('MLB', 'BASEBALL') else None
            c_home = norm_h if sp in ('MLB', 'BASEBALL') else None

            p_trans, d_cnt = _merge_duplicate_batch(
                cur, master_id, dup_ids, dry_run=dry_run, canonical_away=c_away, canonical_home=c_home
            )
            picks_transferred += p_trans
            deleted_count += d_cnt
            merged_count += 1
            processed_ids.update([b[0] for b in bucket])

    if not dry_run:
        conn.commit()
    cur.close()
    if merged_count > 0 or deleted_count > 0:
        print(f"[Deduplication] Merged {merged_count} duplicate group(s), transferred {picks_transferred} pick(s), deleted {deleted_count} duplicate row(s).\n")


def update_game_start_times(sport="ALL", target_dates=None, force=False, dry_run=False, no_agy=False, conn=None, include_tomorrow=False):
    """
    Unified entrypoint: delegates to update_live_scores with sync_all=True.
    """
    from update_live_scores import update_live_scores
    return update_live_scores(
        sport=sport or "ALL",
        target_date=target_dates,
        dry_run=dry_run,
        force=force,
        sync_all=True,
        no_agy=no_agy,
        include_tomorrow=include_tomorrow,
        conn=conn,
    )


def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Update start times and scores of games in sports.data (Unified Wrapper)")
    parser.add_argument("--date", type=str, help="Target date YYYY-MM-DD")
    parser.add_argument("--sport", "-s", type=str, help="Filter by sport (e.g. CFL, TEN, SOC, MLB)")
    parser.add_argument("--today", action="store_true", help="Set target date to today only")
    parser.add_argument("--yesterday", action="store_true", help="Set target date to yesterday only")
    parser.add_argument("--days-ago", type=int, help="Days ago if --date not specified")
    parser.add_argument("--dry-run", action="store_true", help="Preview matches without modifying database")
    parser.add_argument("--force", action="store_true", help="Update games even if time is not 00:00:00")
    parser.add_argument("--no-agy", action="store_true", help="Disable agy CLI fallback")
    parser.add_argument("--agy-model", type=str, default="gemini-3.8-flash", help="Model for agy CLI fallback (default: gemini-3.8-flash)")
    parser.add_argument("--agy-effort", type=str, default="low", help="Reasoning effort for agy CLI fallback (default: low)")
    args = parser.parse_args()

    load_dotenv('.env.local')
    load_dotenv('.env')

    now_est = datetime.datetime.now(ZoneInfo('America/New_York'))
    today_est = now_est.date()

    include_tomorrow = False
    if args.date:
        target_dates = [datetime.datetime.strptime(d.strip(), "%Y-%m-%d").date() for d in args.date.split(",") if d.strip()]
    elif args.yesterday:
        target_dates = [today_est - datetime.timedelta(days=1)]
    elif args.today:
        target_dates = [today_est]
    elif args.days_ago is not None:
        target_dates = [today_est - datetime.timedelta(days=args.days_ago)]
    else:
        target_dates = [today_est]
        include_tomorrow = True

    from update_live_scores import update_live_scores
    update_live_scores(
        sport=args.sport or "ALL",
        target_date=target_dates,
        dry_run=args.dry_run,
        force=args.force,
        sync_all=True,
        no_agy=args.no_agy,
        include_tomorrow=include_tomorrow,
        agy_model=args.agy_model,
        agy_effort=args.agy_effort,
    )


if __name__ == "__main__":
    main()
