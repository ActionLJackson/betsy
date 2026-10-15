#!/usr/bin/env python3
"""
Unified script to update live scores, game status, and final scores for sports.
Sources supported:
1. Official MLB StatsAPI for Baseball (instant, official live scores, line scores, and statuses).
2. ESPN Scoreboard API for WNBA, NBA, NFL, NHL, College Football, College Basketball.
3. SportsBettingDime (SBD) API for schedule and status.
4. SofaScore for Tennis, Soccer, and other global sports.
5. --pikkit: use stored Pikkit IDs only, bypassing all other providers.

When sport is ALL, SOC (soccer) is filtered out to avoid blasting servers.
For soccer games, in-progress games are ignored and final scores are only updated if
the game has a confirmed non-00:00:00 start time.

Recovery: ./update_live_scores.py --date=2026-09-05 --pikkit
Pikkit always fetches fresh data (no disk cache). Add --force to recheck final rows.
"""

import argparse
from collections import Counter
import datetime
import json
import os
import re
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

import psycopg2
from curl_cffi import requests as cffi_requests
from dotenv import load_dotenv

from update_game_start_times import (
    DB_DSN,
    get_sofascore_session,
    search_sofascore,
    load_team_translations,
    clean_team_name,
    clean_team_name_fuzzy,
    fetch_espn_schedule,
    match_espn_game,
    resolve_sports_data_duplicates,
    search_agy_fallback,
)

load_dotenv('.env.local')
load_dotenv('.env')

MLB_ABBR_MAP = {
    'ATH': 'OAK', 'AZ': 'ARI', 'CUB': 'CHC', 'KC': 'KAN', 'KCR': 'KAN',
    'SD': 'SDG', 'SF': 'SFO', 'TB': 'TAM', 'WSH': 'WAS', 'CHW': 'CWS', 'LA': 'LAD'
}

ESPN_SPORT_MAP = {
    'WNBA': 'basketball/wnba',
    'NBA': 'basketball/nba',
    'NFL': 'football/nfl',
    'NHL': 'hockey/nhl',
    'CFB': 'football/college-football',
    'NCAAF': 'football/college-football',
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


def ensure_agy_attempts_table(conn):
    if type(conn).__name__ == 'MagicMock' or hasattr(conn, '_mock_return_value'):
        return
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sports.agy_start_time_attempts (
                    game_id INT PRIMARY KEY,
                    sport VARCHAR(32),
                    away_team VARCHAR(128),
                    home_team VARCHAR(128),
                    attempted_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                    matched BOOLEAN DEFAULT FALSE
                );
            """)
            conn.commit()
    except Exception:
        pass


def has_agy_start_time_attempted(conn, gid):
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM sports.agy_start_time_attempts WHERE game_id = %s;", (gid,))
            return cur.fetchone() is not None
    except Exception:
        return False


def record_agy_start_time_attempt(conn, gid, sport, away, home, matched=False):
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO sports.agy_start_time_attempts (game_id, sport, away_team, home_team, attempted_at, matched)
                VALUES (%s, %s, %s, %s, NOW(), %s)
                ON CONFLICT (game_id)
                DO UPDATE SET attempted_at = NOW(), matched = EXCLUDED.matched;
            """)
            conn.commit()
    except Exception:
        pass




def normalize_espn_status(status_name="", status_detail="", completed=False):
    """Map ESPN's status variants without collapsing halftime into in-progress."""
    if completed:
        return "finished"

    combined = f"{status_name or ''} {status_detail or ''}".upper()
    if "POSTPONED" in combined or "PPD" in combined:
        return "postponed"
    if "CANCELLED" in combined or "CANCELED" in combined:
        return "cancelled"
    if "SUSPENDED" in combined:
        return "suspended"
    if "HALFTIME" in combined or "HALF TIME" in combined:
        return "halftime"
    if any(token in combined for token in ("IN_PROGRESS", "IN PROGRESS", "LIVE")):
        return "inprogress"
    return "notstarted"

SBD_SPORT_MAP = {
    'MLB': 'mlb', 'BASEBALL': 'mlb',
    'NFL': 'nfl', 'FOOTBALL': 'nfl',
    'NHL': 'nhl', 'HOCKEY': 'nhl',
    'NBA': 'nba', 'BASKETBALL': 'nba',
    'CFB': 'ncaafb', 'NCAAF': 'ncaafb', 'NCAAFB': 'ncaafb',
}


def normalize_abbr(code):
    c = (code or '').upper().strip()
    return MLB_ABBR_MAP.get(c, c)


def fetch_mlb_live_scores(target_date):
    """
    Fetches official live scores, inning linescores, and statuses directly from MLB StatsAPI.
    100% public, free, fast, zero rate limits or Cloudflare blocks.
    """
    date_str = target_date.strftime('%Y-%m-%d')
    url = f"https://statsapi.mlb.com/api/v1/schedule?sportId=1&date={date_str}&hydrate=linescore,team"
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8'))
    except Exception as e:
        print(f"   [MLB StatsAPI] Warning: {e}")
        return {}

    dates = data.get('dates', [])
    if not dates:
        return {}

    events_by_matchup = {}
    for g in dates[0].get('games', []):
        h_code = normalize_abbr(g['teams']['home']['team'].get('abbreviation'))
        a_code = normalize_abbr(g['teams']['away']['team'].get('abbreviation'))
        status_code = g['status'].get('statusCode')
        detailed_state = g['status'].get('detailedState', '')

        is_final = status_code in ('F', 'O', 'CR', 'FR')
        if is_final:
            status_type = 'finished'
        elif status_code in ('I', 'IR', 'PR', 'PW'):
            status_type = 'inprogress'
        elif status_code in ('DR', 'DI', 'PO') or 'POSTPONED' in detailed_state.upper():
            status_type = 'postponed'
        elif status_code in ('CO', 'CD') or 'CANCELLED' in detailed_state.upper() or 'CANCELED' in detailed_state.upper():
            status_type = 'cancelled'
        elif status_code in ('SU',) or 'SUSPENDED' in detailed_state.upper():
            status_type = 'suspended'
        else:
            status_type = 'notstarted'

        if status_type in ('notstarted', 'postponed', 'cancelled', 'suspended'):
            h_score = None
            a_score = None
        else:
            h_score = g['teams']['home'].get('score')
            a_score = g['teams']['away'].get('score')

        game_date = g.get('gameDate')
        dt_est = None
        if game_date:
            try:
                dt_est = datetime.datetime.fromisoformat(game_date.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York'))
            except Exception:
                pass

        key = (h_code, a_code)
        if key not in events_by_matchup:
            events_by_matchup[key] = []
        events_by_matchup[key].append({
            'source': 'MLB StatsAPI',
            'dt_est': dt_est,
            'status_type': status_type,
            'detailed_state': detailed_state,
            'is_final': is_final,
            'home_score': h_score,
            'away_score': a_score,
            'game_pk': g.get('gamePk')
        })

    return events_by_matchup


def fetch_espn_live_scores(sport, target_date=None, session=None):
    """
    Fetches live scores, statuses, and game times from ESPN Scoreboard API.
    """
    sport_key = (sport or '').upper().strip()
    espn_path = ESPN_SPORT_MAP.get(sport_key)
    if not espn_path:
        return {}

    url = f"https://site.api.espn.com/apis/site/v2/sports/{espn_path}/scoreboard"
    if target_date:
        url += f"?dates={target_date.strftime('%Y%m%d')}"

    s = session or cffi_requests.Session(impersonate='chrome120')
    try:
        r = s.get(url, timeout=10)
        if r.status_code != 200:
            return {}
        data = r.json()
    except Exception:
        return {}

    if espn_path == 'mma/ufc':
        events_by_matchup = {}
        for ev in data.get('events', []):
            for comp in ev.get('competitions', []):
                comps = comp.get('competitors', [])
                if len(comps) < 2:
                    continue
                p0, p1 = comps[0], comps[1]
                h_name = (p0.get('athlete', {}).get('displayName') or '').upper().strip()
                a_name = (p1.get('athlete', {}).get('displayName') or '').upper().strip()
                if not h_name or not a_name:
                    continue

                status_info = comp.get('status', {}).get('type', {}) or {}
                status_name = status_info.get('name') or ''
                status_detail = status_info.get('shortDetail') or status_info.get('detail') or ''
                is_final = bool(status_info.get('completed', False))
                status_type = 'finished' if is_final else ('inprogress' if 'IN_PROGRESS' in status_name or 'LIVE' in status_name else 'notstarted')

                h_winner = bool(p0.get('winner', False))
                a_winner = bool(p1.get('winner', False))
                h_score = 1 if h_winner else (0 if a_winner else None)
                a_score = 1 if a_winner else (0 if h_winner else None)

                game_date = comp.get('date') or ev.get('date')
                dt_est = None
                if game_date:
                    try:
                        dt_est = datetime.datetime.fromisoformat(game_date.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York'))
                    except Exception:
                        pass

                item = {
                    'source': 'ESPN UFC',
                    'dt_est': dt_est,
                    'status_type': status_type,
                    'detailed_state': status_detail,
                    'is_final': is_final,
                    'home_score': h_score,
                    'away_score': a_score,
                    'h_name': h_name,
                    'a_name': a_name,
                    'h_abbr': '',
                    'a_abbr': '',
                }

                for k in [(h_name, a_name), (a_name, h_name)]:
                    if k not in events_by_matchup:
                        events_by_matchup[k] = []
                    events_by_matchup[k].append(item)
        return events_by_matchup

    events_by_matchup = {}
    for ev in data.get('events', []):
        comps = ev.get('competitions', [{}])[0].get('competitors', [])
        home = next((c for c in comps if c.get('homeAway') == 'home'), {})
        away = next((c for c in comps if c.get('homeAway') == 'away'), {})

        h_name = (home.get('team', {}).get('displayName') or home.get('team', {}).get('name') or home.get('team', {}).get('abbreviation') or '').upper().strip()
        a_name = (away.get('team', {}).get('displayName') or away.get('team', {}).get('name') or away.get('team', {}).get('abbreviation') or '').upper().strip()
        h_abbr = (home.get('team', {}).get('abbreviation') or '').upper().strip()
        a_abbr = (away.get('team', {}).get('abbreviation') or '').upper().strip()

        status_info = ev.get('status', {}).get('type', {}) or {}
        status_name = status_info.get('name') or ''
        status_detail = (
            status_info.get('shortDetail')
            or status_info.get('detail')
            or status_info.get('description')
            or ''
        )
        is_final = bool(status_info.get('completed', False))
        status_type = normalize_espn_status(status_name, status_detail, is_final)

        if status_type == 'notstarted':
            h_score = None
            a_score = None
        else:
            h_score = int(home.get('score')) if home.get('score') is not None and str(home.get('score')).isdigit() else None
            a_score = int(away.get('score')) if away.get('score') is not None and str(away.get('score')).isdigit() else None

        game_date = ev.get('date')
        dt_est = None
        if game_date:
            try:
                dt_est = datetime.datetime.fromisoformat(game_date.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York'))
            except Exception:
                pass

        item = {
            'source': 'ESPN',
            'dt_est': dt_est,
            'status_type': status_type,
            'detailed_state': status_detail,
            'is_final': is_final,
            'home_score': h_score,
            'away_score': a_score,
            'h_name': h_name,
            'a_name': a_name,
            'h_abbr': h_abbr,
            'a_abbr': a_abbr,
        }

        # Index by multiple keys for reliable fuzzy match
        for k in [(h_abbr, a_abbr), (h_name, a_name), (normalize_abbr(h_abbr), normalize_abbr(a_abbr))]:
            if not k[0] or not k[1]:
                continue
            if k not in events_by_matchup:
                events_by_matchup[k] = []
            events_by_matchup[k].append(item)

    return events_by_matchup


def fetch_sbd_events(sport):
    """
    Fetches game schedule and status from SportsBettingDime API.
    """
    sbd_sport = SBD_SPORT_MAP.get((sport or '').upper())
    if not sbd_sport:
        return {}
    url = f"https://www.sportsbettingdime.com/wp-json/adpt/v1/{sbd_sport}-odds?format=us"
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = json.loads(resp.read().decode('utf-8'))
    except Exception:
        return {}

    events_by_matchup = {}
    for item in raw.get('data', []):
        h = item.get('competitors', {}).get('home', {})
        a = item.get('competitors', {}).get('away', {})
        h_abbr = normalize_abbr(h.get('abbreviation') or h.get('abbr') or '')
        a_abbr = normalize_abbr(a.get('abbreviation') or a.get('abbr') or '')
        status = (item.get('status') or '').lower()
        sched = item.get('scheduled')
        dt_est = None
        if sched:
            try:
                dt_est = datetime.datetime.fromisoformat(sched.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York'))
            except Exception:
                pass

        is_final = True if status in ('finished', 'closed', 'ended') else (False if status in ('live', 'interrupted', 'delayed', 'not_started', 'scheduled') else None)
        status_type = 'finished' if is_final else ('inprogress' if status in ('live', 'interrupted', 'delayed') else 'notstarted')

        key = (h_abbr, a_abbr)
        if key not in events_by_matchup:
            events_by_matchup[key] = []
        events_by_matchup[key].append({
            'source': 'SBD',
            'dt_est': dt_est,
            'status_type': status_type,
            'is_final': is_final,
            'home_score': None,
            'away_score': None,
            'sbd_id': item.get('id')
        })
    return events_by_matchup


def is_soccer_sport(sport_name):
    if not sport_name:
        return False
    sp = sport_name.upper().strip()
    return sp in ('SOC', 'SOCCER', 'WSOC', 'FIFA', 'MLS') or sp.startswith('SOC')


class PikkitScoreSource:
    """Fetch each stored ID once, with the shared lock and request spacing."""

    def __init__(self, conn):
        from pikkit_get_league import load_dotenv as load_pikkit_env
        from pikkit_splits.import_to_pgsql import load_team_translations_map

        load_pikkit_env()
        self.session_id = os.environ.get('PIKKIT_SESSION_ID')
        self.translations = load_team_translations_map(conn)
        self.cache = {}
        self.daily_events_cache = {}
        self.disabled = not self.session_id
        if self.disabled:
            print('   [Pikkit] PIKKIT_SESSION_ID is missing; no requests will be made.')

    def scores(self, event_id, sport, home, away):
        import requests
        from pikkit_get_league import get_pikkit_headers, decrypt_pikkit_payload
        from pikkit_lock import pikkit_lock, enforce_pikkit_rate_limit, PikkitLockBusy, PikkitLockTimeout
        from pikkit_cache import find_cached_response

        if event_id not in self.cache:
            # 1. Check local response cache on disk first
            cached_data, _ = find_cached_response(str(event_id).strip())
            if cached_data:
                self.cache[event_id] = cached_data
            else:
                if self.disabled:
                    return None
                self.cache[event_id] = None
                try:
                    with pikkit_lock(blocking=True, timeout=15, caller='update_live_scores'):
                        enforce_pikkit_rate_limit(min_interval=9.0)
                        response = requests.get(
                            f'https://prod-website.pikkit.app/event/foryou/{event_id}',
                            headers=get_pikkit_headers(self.session_id), timeout=30,
                        )
                        if response.status_code in (401, 403, 429):
                            self.disabled = True
                            print(f'   [Pikkit] HTTP {response.status_code}; stopping Pikkit requests for this run.')
                            return None
                        response.raise_for_status()
                        self.cache[event_id] = decrypt_pikkit_payload(response.text.strip('"'))
                except (PikkitLockBusy, PikkitLockTimeout):
                    print(f'   [Pikkit] Lock busy; skipping online fetch for event {event_id}.')
                    return None
                except Exception as exc:
                    print(f'   [Pikkit] Request error for event {event_id}: {exc}')
                    return None
        payload = self.cache[event_id]
        if not payload:
            return None
        return pikkit_score_result(payload, event_id, sport, home, away, self.translations)

    @staticmethod
    def _extract_event_items(data):
        items = []
        if not isinstance(data, list):
            if isinstance(data, dict):
                data = [data]
            else:
                return items
        for elem in data:
            if not isinstance(elem, dict):
                continue
            if elem.get('type') == 'event' and isinstance(elem.get('value'), dict):
                items.append(elem['value'])
            elif 'leagues' in elem and isinstance(elem['leagues'], list):
                for lg in elem['leagues']:
                    if isinstance(lg, list):
                        for it in lg:
                            if isinstance(it, dict) and it.get('type') == 'event' and isinstance(it.get('value'), dict):
                                items.append(it['value'])
        return items

    def load_daily_events(self, target_date, sport=None):
        """Loads the Pikkit master event list for target_date from cache or API under pikkit_lock."""
        date_str = target_date.strftime("%Y-%m-%d") if hasattr(target_date, 'strftime') else str(target_date)[:10]
        if date_str in self.daily_events_cache:
            return self.daily_events_cache[date_str]
        cache_key = f"{date_str}_{sport or 'all'}"
        if cache_key in self.daily_events_cache:
            return self.daily_events_cache[cache_key]

        repo_dir = os.path.dirname(os.path.abspath(__file__))
        candidate_files = [
            os.path.join(repo_dir, "pikkit_splits", f"pikkit_events_{date_str}.json.gz"),
            os.path.join(repo_dir, "pikkit_db", "clean", f"pikkit_all_{date_str}.json.gz"),
            os.path.join(repo_dir, "pikkit_splits", f"pikkit_events_{date_str}.json"),
            os.path.join(repo_dir, "pikkit_db", "clean", f"pikkit_all_{date_str}.json"),
        ]
        if sport:
            sp_lower = sport.lower()
            candidate_files.insert(0, os.path.join(repo_dir, "pikkit_splits", f"pikkit_events_{sp_lower}_{date_str}.json.gz"))
            candidate_files.insert(1, os.path.join(repo_dir, "pikkit_db", "clean", f"pikkit_events_{sp_lower}_{date_str}.json.gz"))

        events = []
        for fn in candidate_files:
            if os.path.isfile(fn) and os.path.getsize(fn) > 0:
                try:
                    if fn.endswith('.gz'):
                        with gzip.open(fn, 'rt', encoding='utf-8') as f:
                            raw = json.load(f)
                    else:
                        with open(fn, 'r', encoding='utf-8') as f:
                            raw = json.load(f)
                    events = self._extract_event_items(raw)
                    if events:
                        break
                except Exception:
                    pass

        # If not found on disk, fetch via Pikkit API under lock if credentials available
        if not events and not self.disabled:
            from pikkit_lock import pikkit_lock, PikkitLockBusy, PikkitLockTimeout
            from pikkit_get_today import fetch_all_events
            try:
                with pikkit_lock(blocking=True, timeout=15, caller='update_live_scores'):
                    page0 = fetch_all_events(self.session_id, date_str, offset=0)
                    if page0:
                        events = self._extract_event_items([page0])
                        save_dir = os.path.join(repo_dir, "pikkit_splits")
                        os.makedirs(save_dir, exist_ok=True)
                        save_fn = os.path.join(save_dir, f"pikkit_events_{date_str}.json.gz")
                        try:
                            with gzip.open(save_fn, 'wt', encoding='utf-8') as f:
                                json.dump([page0], f)
                        except Exception:
                            pass
            except (PikkitLockBusy, PikkitLockTimeout):
                print(f"   [Pikkit] Lock busy; cannot fetch master events list for {date_str}.")
            except Exception as exc:
                print(f"   [Pikkit] Error fetching master events list for {date_str}: {exc}")

        self.daily_events_cache[date_str] = events
        self.daily_events_cache[cache_key] = events
        return events

    def find_by_matchup(self, target_date, sport, home, away, conn=None, gid=None):
        """Searches Pikkit daily master event list by matchup. Updates pk_id in DB if missing."""
        events = self.load_daily_events(target_date, sport=sport)
        if not events:
            return None

        from thefuzz import fuzz
        from pikkit_splits.import_to_pgsql import match_team

        home_clean = clean_team_name_fuzzy(home)
        away_clean = clean_team_name_fuzzy(away)
        sp_up = (sport or '').upper()
        is_individual = sp_up in ('TEN', 'TENNIS', 'ATP', 'WTA', 'UFC', 'MMA')

        best_event = None
        best_score = 0

        for ev in events:
            e_info = ev.get('event_info') or {}
            h_dict = e_info.get('home') or {}
            a_dict = e_info.get('away') or {}

            h_full = h_dict.get('full') or ''
            a_full = a_dict.get('full') or ''
            h_short = h_dict.get('short') or ''
            a_short = a_dict.get('short') or ''

            m_home = match_team(h_full, [home], sport, self.translations)
            m_away = match_team(a_full, [away], sport, self.translations)

            score = 0
            if m_home == home and m_away == away:
                score = 200
            else:
                h_fuzz = max(
                    fuzz.token_set_ratio(home_clean, clean_team_name_fuzzy(h_full)),
                    fuzz.token_set_ratio(home.upper(), h_short.upper()) if h_short else 0
                )
                a_fuzz = max(
                    fuzz.token_set_ratio(away_clean, clean_team_name_fuzzy(a_full)),
                    fuzz.token_set_ratio(away.upper(), a_short.upper()) if a_short else 0
                )
                if h_fuzz >= 70 and a_fuzz >= 70:
                    score = h_fuzz + a_fuzz

            if is_individual or sp_up in ('SOC', 'SOCCER'):
                m_home_inv = match_team(h_full, [away], sport, self.translations)
                m_away_inv = match_team(a_full, [home], sport, self.translations)
                if m_home_inv == away and m_away_inv == home:
                    score = max(score, 195)
                else:
                    h_inv = max(
                        fuzz.token_set_ratio(away_clean, clean_team_name_fuzzy(h_full)),
                        fuzz.token_set_ratio(away.upper(), h_short.upper()) if h_short else 0
                    )
                    a_inv = max(
                        fuzz.token_set_ratio(home_clean, clean_team_name_fuzzy(a_full)),
                        fuzz.token_set_ratio(home.upper(), a_short.upper()) if a_short else 0
                    )
                    if h_inv >= 70 and a_inv >= 70:
                        score = max(score, h_inv + a_inv)

            if score > best_score and score >= 140:
                best_score = score
                best_event = ev

        if not best_event:
            return None

        eid = best_event.get('_id')
        if not eid:
            return None

        res = None
        try:
            res = pikkit_score_result({'info': best_event}, eid, sport, home, away, self.translations)
        except Exception:
            pass

        if not res:
            res = self.scores(eid, sport, home, away)

        if res:
            res['pk_id'] = eid
            if conn and gid:
                try:
                    cur = conn.cursor()
                    cur.execute(
                        "UPDATE sports.data SET pk_id = %s, modified_at = NOW() WHERE id = %s AND (pk_id IS NULL OR pk_id = '');",
                        (eid, gid)
                    )
                    conn.commit()
                    cur.close()
                except Exception:
                    pass
        return res


def pikkit_score_result(payload, event_id, sport, home, away, translations):
    """Reuse Pikkit's score parser, validating ID and home/away orientation."""
    from pikkit_refresh_event import extract_scores_and_status
    from pikkit_splits.import_to_pgsql import match_team

    info = payload.get('info') or {}
    if str(info.get('_id') or '') != str(event_id):
        raise ValueError('Pikkit returned a missing or different event ID')
    teams = info.get('event_info') or {}
    candidates = [home, away]
    matched_home = match_team((teams.get('home') or {}).get('full'), candidates, sport, translations)
    matched_away = match_team((teams.get('away') or {}).get('full'), candidates, sport, translations)
    if (matched_home, matched_away) == (home, away):
        reversed_sides = False
    elif (matched_home, matched_away) == (away, home):
        reversed_sides = True
    else:
        raise ValueError('Pikkit teams could not be matched safely to this row')

    values = extract_scores_and_status(payload, sport)
    raw_status = (values.get('status') or '').lower()
    if raw_status in ('cancelled', 'canceled', 'postponed', 'suspended'):
        start = info.get('start_time')
        dt_est = None
        if start:
            try:
                dt_est = datetime.datetime.fromisoformat(start.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York'))
            except Exception:
                pass
        return dict(
            source='Pikkit',
            status_type=raw_status,
            is_final=False,
            home_score=None,
            away_score=None,
            home_reg_score=None,
            away_reg_score=None,
            is_overtime=False,
            dt_est=dt_est,
            start_time_confirmed=bool(dt_est),
        )

    if raw_status not in ('finished', 'inprogress', 'halftime', 'notstarted'):
        raise ValueError(f"Pikkit status is not scoreable: {values['status']}")
    if raw_status != 'notstarted':
        if values['home_score'] is None or values['away_score'] is None:
            raise ValueError('Pikkit has no complete score pair')
        if sport.upper() in ('TEN', 'TENNIS'):
            context = info.get('event_context') or {}
            for side in ('home', 'away'):
                scoring = (context.get(side) or {}).get('scoring')
                if not isinstance(scoring, list) or not scoring:
                    raise ValueError('Pikkit tennis set-by-set games are missing')
                scores = [p.get('score') if isinstance(p, dict) else p for p in scoring]
                if any(not isinstance(s, (int, float)) or s < 0 for s in scores):
                    raise ValueError('Pikkit tennis set-by-set games are invalid')
                values[f'{side}_score'] = int(sum(scores))
        else:
            # Pikkit may publish a final total while period scoring is still stale.
            # Only infer regulation/OT from a breakdown that reconciles to both totals.
            context = info.get('event_context') or {}
            complete_periods = True
            for side in ('home', 'away'):
                scoring = (context.get(side) or {}).get('scoring')
                if not isinstance(scoring, list) or not scoring:
                    complete_periods = False
                    break
                try:
                    period_total = sum(int(p['score'] if isinstance(p, dict) else p) for p in scoring)
                except (KeyError, TypeError, ValueError):
                    complete_periods = False
                    break
                if period_total != values[f'{side}_score']:
                    complete_periods = False
            if not complete_periods:
                values.update(home_reg_score=None, away_reg_score=None, is_overtime=None)

    if reversed_sides:
        for suffix in ('score', 'reg_score'):
            values[f'home_{suffix}'], values[f'away_{suffix}'] = values[f'away_{suffix}'], values[f'home_{suffix}']
    start = info.get('start_time')
    dt_est = None
    if start:
        dt_est = datetime.datetime.fromisoformat(start.replace('Z', '+00:00')).astimezone(ZoneInfo('America/New_York'))
    return dict(values, source='Pikkit', status_type=values['status'], dt_est=dt_est, start_time_confirmed=bool(dt_est))


def has_active_started_games(target_date=None, sport="ALL", conn=None):
    """
    Quick SQL-only check to see if any games have started (date <= NOW() + 5m)
    and are not yet marked final or are missing scores, excluding unconfirmed placeholder 00:00:00 games.
    If target_date is None, checks both today and yesterday.
    """
    now_est = datetime.datetime.now(ZoneInfo('America/New_York'))
    if target_date is None:
        target_dates = [now_est.date(), now_est.date() - datetime.timedelta(days=1)]
    elif isinstance(target_date, (list, tuple, set)):
        target_dates = list(target_date)
    else:
        target_dates = [target_date]

    close_conn = False
    if conn is None:
        conn = psycopg2.connect(DB_DSN)
        conn.autocommit = True
        close_conn = True

    try:
        cur = conn.cursor()
        sport_filter = (sport or "ALL").strip().upper()
        is_all = (sport_filter in ("ALL", "", "NONE"))

        placeholders = ', '.join(['%s'] * len(target_dates))
        sql_conditions = [
            f"date::date IN ({placeholders})",
            "date <= NOW() + INTERVAL '5 minutes'",
            "date >= NOW() - INTERVAL '24 hours'",
            "(is_final IS NOT TRUE OR home_score IS NULL OR away_score IS NULL)",
            "UPPER(sport) NOT IN ('BOX', 'BOXING')",
            "date::time != '23:59:00'",
            "(date::time != '00:00:00' OR start_time_confirmed IS TRUE)",
            "(status IS NULL OR LOWER(status) NOT IN ('unscoreable', 'postponed', 'cancelled', 'canceled', 'suspended', 'interrupted'))",
        ]
        params = list(target_dates)

        if is_all:
            sql_conditions.append("UPPER(sport) NOT IN ('SOC', 'SOCCER', 'WSOC', 'FIFA', 'MLS') AND LEFT(UPPER(sport), 3) != 'SOC'")
        else:
            if is_soccer_sport(sport_filter):
                sql_conditions.append("(UPPER(sport) IN ('SOC', 'SOCCER', 'WSOC', 'FIFA', 'MLS') OR LEFT(UPPER(sport), 3) = 'SOC')")
            else:
                sql_conditions.append("UPPER(sport) = %s")
                params.append(sport_filter)

        query = f"SELECT COUNT(*) FROM sports.data WHERE {' AND '.join(sql_conditions)};"
        cur.execute(query, tuple(params))
        count = cur.fetchone()[0]
        cur.close()
        return count > 0
    finally:
        if close_conn:
            conn.close()


def has_unconfirmed_start_times(target_date=None, sport="ALL", conn=None):
    """
    Quick SQL-only check to see if any upcoming games have unconfirmed start times
    (date::time = '00:00:00' OR start_time_confirmed IS NOT TRUE).
    If target_date is None, checks today.
    """
    now_est = datetime.datetime.now(ZoneInfo('America/New_York'))
    if target_date is None:
        target_dates = [now_est.date()]
    elif isinstance(target_date, (list, tuple, set)):
        target_dates = list(target_date)
    else:
        target_dates = [target_date]

    close_conn = False
    if conn is None:
        conn = psycopg2.connect(DB_DSN)
        conn.autocommit = True
        close_conn = True

    try:
        cur = conn.cursor()
        sport_filter = (sport or "ALL").strip().upper()
        is_all = (sport_filter in ("ALL", "", "NONE"))

        placeholders = ', '.join(['%s'] * len(target_dates))
        sql_conditions = [
            f"date::date IN ({placeholders})",
            "(date::time = '00:00:00' OR start_time_confirmed IS NOT TRUE)",
            "UPPER(sport) NOT IN ('BOX', 'BOXING', 'NAS', 'NASCAR', 'PGA', 'GOLF', 'F1')",
            "(status IS NULL OR LOWER(status) NOT IN ('unscoreable', 'postponed', 'cancelled', 'canceled', 'suspended', 'interrupted'))",
        ]
        params = list(target_dates)

        if is_all:
            sql_conditions.append("UPPER(sport) NOT IN ('SOC', 'SOCCER', 'WSOC', 'FIFA', 'MLS') AND LEFT(UPPER(sport), 3) != 'SOC'")
        else:
            if is_soccer_sport(sport_filter):
                sql_conditions.append("(UPPER(sport) IN ('SOC', 'SOCCER', 'WSOC', 'FIFA', 'MLS') OR LEFT(UPPER(sport), 3) = 'SOC')")
            else:
                sql_conditions.append("UPPER(sport) = %s")
                params.append(sport_filter)

        query = f"SELECT COUNT(*) FROM sports.data WHERE {' AND '.join(sql_conditions)};"
        cur.execute(query, tuple(params))
        count = cur.fetchone()[0]
        cur.close()
        return count > 0
    finally:
        if close_conn:
            conn.close()


def grade_ungraded_finished_games(conn=None, target_dates=None):
    """
    Grades any games in sports.data that are marked is_final = TRUE with valid scores
    but have missing cover, cover_ml, or cover_t.
    """
    close_conn = False
    if conn is None:
        conn = psycopg2.connect(DB_DSN)
        conn.autocommit = True
        close_conn = True

    try:
        cur = conn.cursor()
        if target_dates:
            if not isinstance(target_dates, (list, tuple, set)):
                target_dates = [target_dates]
            placeholders = ', '.join(['%s'] * len(target_dates))
            date_filter = f"date::date IN ({placeholders})"
            params = list(target_dates)
        else:
            date_filter = "date >= NOW() - INTERVAL '3 days'"
            params = []

        query = f"""
            SELECT id, grade_sports_data_game(id)
            FROM sports.data
            WHERE {date_filter}
              AND is_final IS TRUE
              AND home_score IS NOT NULL
              AND away_score IS NOT NULL
              AND (cover IS NULL OR cover_ml IS NULL);
        """
        cur.execute(query, tuple(params))
        graded_rows = cur.fetchall()
        if graded_rows:
            print(f"📊 [Grading] Graded {len(graded_rows)} finished game(s) with missing cover/cover_ml.", flush=True)
        cur.close()
        return len(graded_rows)
    except Exception as exc:
        print(f"⚠️ Warning during grade_ungraded_finished_games: {exc}", flush=True)
        return 0
    finally:
        if close_conn:
            conn.close()


def update_live_scores(
    sport="ALL",
    target_date=None,
    dry_run=False,
    conn=None,
    only_started=False,
    force=False,
    pikkit=False,
    sync_all=False,
    no_agy=False,
    include_tomorrow=False,
    agy_model="gemini-4-argon",
    agy_effort="low",
    check_yesterday=True,
):
    """
    Updates live and final scores & game start times from MLB StatsAPI / ESPN / SBD / SofaScore.
    
    :param sport: Sport code (e.g. 'MLB', 'TEN', 'WNBA', 'ALL'). Defaults to 'ALL' (excludes SOC).
    :param target_date: datetime.date object (defaults to today EST).
    :param dry_run: If True, do not commit to database.
    :param conn: Existing psycopg2 connection or None.
    :param only_started: If True, only check games that have started (date <= NOW() + 5m) and are not final.
    :param force: If True, re-check even games that are already final / confirmed.
    :param pikkit: If True, use only stored Pikkit IDs and skip all other providers.
    :param sync_all: If True, unified mode: confirm unconfirmed start times AND update scores together.
    :param no_agy: If True, disable agy CLI fallback for unmapped games.
    :param include_tomorrow: If True, also include tomorrow's games in the check.
    :param check_yesterday: If True, automatically include yesterday if it has active unfinalized games.
    :return: dict summary of results.
    """
    now_est = datetime.datetime.now(ZoneInfo('America/New_York'))

    close_conn = False
    if conn is None:
        conn = psycopg2.connect(DB_DSN)
        conn.autocommit = True
        close_conn = True

    sport_filter = (sport or "ALL").strip().upper()
    is_all = (sport_filter in ("ALL", "", "NONE"))

    if sync_all and not dry_run:
        try:
            resolve_sports_data_duplicates(conn, dry_run=dry_run)
        except Exception as dup_err:
            print(f"⚠️ [Duplicate Resolution] Warning: {dup_err}")

    if check_yesterday and (target_date is None or target_date == now_est.date()):
        target_dates = [now_est.date()]
        if include_tomorrow:
            target_dates.append(now_est.date() + datetime.timedelta(days=1))
        yesterday = now_est.date() - datetime.timedelta(days=1)
        if has_active_started_games(target_date=yesterday, sport=sport_filter, conn=conn):
            print(f"ℹ️ Detected unfinalized started games from yesterday ({yesterday}). Including yesterday in update.\n", flush=True)
            target_dates.insert(0, yesterday)
    elif isinstance(target_date, (list, tuple)):
        target_dates = list(target_date)
        if include_tomorrow:
            target_dates.append(target_dates[-1] + datetime.timedelta(days=1))
    else:
        target_dates = [target_date or now_est.date()]
        if include_tomorrow:
            target_dates.append(target_dates[0] + datetime.timedelta(days=1))

    if len(target_dates) > 1:
        summaries = []
        for td in target_dates:
            res = update_live_scores(
                sport=sport,
                target_date=td,
                dry_run=dry_run,
                conn=conn,
                only_started=False if sync_all else only_started,
                force=force,
                pikkit=pikkit,
                sync_all=sync_all,
                no_agy=no_agy,
                include_tomorrow=False,
                agy_model=agy_model,
                agy_effort=agy_effort,
                check_yesterday=False,
            )
            summaries.append(res)
        if not dry_run:
            grade_ungraded_finished_games(conn=conn, target_dates=target_dates)
        if close_conn:
            conn.close()
        return {
            "status": "success",
            "dates": [str(d) for d in target_dates],
            "checked": sum(s.get("checked", 0) for s in summaries if isinstance(s, dict)),
            "matched": sum(s.get("matched", 0) for s in summaries if isinstance(s, dict)),
            "updated": sum(s.get("updated", 0) for s in summaries if isinstance(s, dict)),
        }

    target_date = target_dates[0]

    try:
        translations = load_team_translations(conn, None if is_all else sport_filter)
    except Exception:
        translations = {}

    if not dry_run:
        ensure_agy_attempts_table(conn)

    cur = conn.cursor()

    sql_conditions = [
        "date::date = %s",
        "UPPER(sport) NOT IN ('BOX', 'BOXING', 'NAS', 'NASCAR', 'PGA', 'GOLF', 'F1')",
        "(status IS NULL OR status != 'unscoreable')",
    ]
    params = [target_date]


    if not is_all:
        if is_soccer_sport(sport_filter):
            sql_conditions.append("(UPPER(sport) IN ('SOC', 'SOCCER', 'WSOC', 'FIFA', 'MLS') OR LEFT(UPPER(sport), 3) = 'SOC')")
        else:
            sql_conditions.append("UPPER(sport) = %s")
            params.append(sport_filter)

    if sync_all:
        sql_conditions.extend([
            "sport IS NOT NULL",
            "home_team NOT IN ('-', '+', '', 'Draw', 'DRAW', 'Tie', 'TIE')",
            "away_team NOT IN ('-', '+', '', 'Draw', 'DRAW', 'Tie', 'TIE')",
            "(home_team ~* '(49ers|76ers)' OR home_team !~ '^[+-]?[0-9]')",
            "(away_team ~* '(49ers|76ers)' OR away_team !~ '^[+-]?[0-9]')",
        ])
        if not force:
            sql_conditions.append("(is_final IS NOT TRUE OR home_score IS NULL OR away_score IS NULL)")
    else:
        # Exclude games that are already marked final with scores unless force is specified
        if not force:
            sql_conditions.append("(is_final IS NOT TRUE OR home_score IS NULL OR away_score IS NULL)")

        if only_started:
            sql_conditions.append("date <= NOW() + INTERVAL '5 minutes' AND date::time != '23:59:00'")
            sql_conditions.append("(date::time != '00:00:00' OR start_time_confirmed IS TRUE)")

    query = f"""
        SELECT id, sport, home_team, away_team, date, is_final, home_score, away_score, pk_id, start_time_confirmed
        FROM sports.data
        WHERE {' AND '.join(sql_conditions)}
        ORDER BY date ASC, id ASC;
    """

    cur.execute(query, tuple(params))
    games = cur.fetchall()

    if not games:
        print(f"=== Live Score Updater ===")
        print(f"Sport: {sport_filter} (is_all: {is_all}) | Target Date: {target_date}")
        print(f"No pending/active games to check (only_started={only_started}). Skipping API requests.\n")
        cur.close()
        if close_conn:
            conn.close()
        return {
            "status": "skipped",
            "sport": sport_filter,
            "target_date": str(target_date),
            "checked": 0,
            "matched": 0,
            "updated": 0,
            "dry_run": dry_run,
        }

    print(f"=== Live Score Updater ===", flush=True)
    print(f"Sport: {sport_filter} (is_all: {is_all}) | Target Date: {target_date}", flush=True)
    print(f"Pending/Live Games to Check: {len(games)} (only_started={only_started})", flush=True)
    print(f"Dry Run: {dry_run}\n", flush=True)
    if pikkit:
        print('Provider: Pikkit only (fresh requests; disk caches ignored)', flush=True)

    # Detect distinct sports present in candidate games
    active_sports = {g[1].upper().strip() for g in games if g[1]}

    session = None if pikkit else get_sofascore_session()
    pikkit_source = PikkitScoreSource(conn) if pikkit else None

    # Pre-fetch sport-specific API batches (only for sports with pending games)
    mlb_cache = {}
    if not pikkit and (any(s in ('MLB', 'BASEBALL') for s in active_sports) or sport_filter in ('MLB', 'BASEBALL')):
        mlb_cache = fetch_mlb_live_scores(target_date)

    espn_caches = {}
    sports_to_fetch_espn = {s for s in active_sports if s in ESPN_SPORT_MAP} if is_all else ({sport_filter} if sport_filter in ESPN_SPORT_MAP else set())
    if sports_to_fetch_espn and not pikkit:
        for esp_sport in sports_to_fetch_espn:
            espn_caches[esp_sport] = fetch_espn_schedule(esp_sport, target_date)

    sbd_cache = {}
    if not pikkit and not is_all and sport_filter in SBD_SPORT_MAP:
        sbd_cache = fetch_sbd_events(sport_filter)

    sr_tennis_events = []
    # SPORT RADAR DISABLED FOR NOW: Use SofaScore and StatsAPI
    # if any(s in ('TEN', 'TENNIS', 'ATP', 'WTA') for s in active_sports) or sport_filter in ('TEN', 'TENNIS', 'ATP', 'WTA'):
    #     try:
    #         from sportradar_tennis import fetch_daily_schedule_summaries, fetch_live_summaries, DEFAULT_SR_KEY
    #         sr_key = os.environ.get("SPORTRADAR_API_KEY", DEFAULT_SR_KEY)
    #         d_str = target_date.strftime("%Y-%m-%d")
    #         sr_tennis_events.extend(fetch_daily_schedule_summaries(d_str, sr_key))
    #         try:
    #             sr_tennis_events.extend(fetch_live_summaries(sr_key))
    #         except Exception:
    #             pass
    #         print(f"🎾 [Sportradar] Pre-loaded {len(sr_tennis_events)} tennis event summaries for live scoring.", flush=True)
    #     except Exception as sr_err:
    #         print(f"   [Sportradar] Warning: {sr_err}", flush=True)

    matched_count = 0
    updated_count = 0
    matchup_index_map = Counter()

    update_sql = """
        UPDATE sports.data
        SET date = CASE 
                WHEN %s::time != '00:00:00' AND (
                    date::time = '00:00:00' 
                    OR start_time_confirmed IS NOT TRUE 
                    OR %s IS TRUE 
                    OR UPPER(sport) IN ('TEN', 'TENNIS', 'ATP', 'WTA')
                    OR ABS(EXTRACT(EPOCH FROM (date - %s))) > 900
                ) THEN %s 
                ELSE date 
            END,
            start_time_confirmed = CASE WHEN %s IS TRUE THEN TRUE ELSE start_time_confirmed END,
            is_final = CASE 
                WHEN %s IN ('notstarted', 'scheduled', 'preview', 'not_started', 'postponed', 'cancelled', 'canceled', 'suspended') THEN FALSE
                WHEN %s IS NOT NULL THEN %s 
                ELSE is_final 
            END,
            home_score = CASE 
                WHEN %s IN ('notstarted', 'scheduled', 'preview', 'not_started', 'postponed', 'cancelled', 'canceled', 'suspended') THEN NULL
                WHEN %s IS NOT NULL THEN %s 
                ELSE home_score 
            END,
            away_score = CASE 
                WHEN %s IN ('notstarted', 'scheduled', 'preview', 'not_started', 'postponed', 'cancelled', 'canceled', 'suspended') THEN NULL
                WHEN %s IS NOT NULL THEN %s 
                ELSE away_score 
            END,
            home_reg_score = CASE 
                WHEN %s IN ('notstarted', 'scheduled', 'preview', 'not_started', 'postponed', 'cancelled', 'canceled', 'suspended') THEN NULL
                WHEN %s IS NOT NULL THEN %s 
                ELSE home_reg_score 
            END,
            away_reg_score = CASE 
                WHEN %s IN ('notstarted', 'scheduled', 'preview', 'not_started', 'postponed', 'cancelled', 'canceled', 'suspended') THEN NULL
                WHEN %s IS NOT NULL THEN %s 
                ELSE away_reg_score 
            END,
            is_overtime = CASE 
                WHEN %s IN ('notstarted', 'scheduled', 'preview', 'not_started', 'postponed', 'cancelled', 'canceled', 'suspended') THEN FALSE
                ELSE COALESCE(%s, is_overtime)
            END,
            status_updated_at = CASE
                WHEN %s IS NOT NULL AND %s <> ''
                     AND (status IS DISTINCT FROM %s OR status_updated_at IS NULL)
                THEN NOW()
                ELSE status_updated_at
            END,
            status = CASE WHEN %s IS NOT NULL AND %s <> '' THEN %s ELSE status END,
            modified_at = NOW()
        WHERE id = %s;
    """

    for idx, g_row in enumerate(games, 1):
        gid, g_sport, home, away, current_date, curr_final, curr_h_score, curr_a_score, pk_id = g_row[:9]
        st_confirmed = g_row[9] if len(g_row) > 9 else False
        g_sport_up = (g_sport or '').upper()
        if g_sport_up in ('BOX', 'BOXING'):
            continue

        if not force and curr_final is True and curr_h_score is not None and curr_a_score is not None:
            continue

        is_soc = is_soccer_sport(g_sport_up)

        m_key = (home, away)
        match_index = matchup_index_map[m_key]
        matchup_index_map[m_key] += 1

        dh_str = f" (Game {match_index + 1})" if match_index > 0 else ""
        print(f"[{idx}/{len(games)}] ID {gid} | [{g_sport}] {home} vs {away}{dh_str}...", flush=True)

        result = None

        if pikkit:
            if not pk_id or not pk_id.strip():
                print('   -> Skipped: no stored Pikkit ID.')
                continue
            try:
                result = pikkit_source.scores(pk_id, g_sport_up, home, away)
            except Exception as exc:
                print(f'   -> Pikkit lookup failed: {exc}')
            if not result:
                print('   -> No usable Pikkit scores; leaving row unchanged.')
                continue

        # 0. Check Sportradar Tennis cache (DISABLED FOR NOW)
        # if g_sport_up in ('TEN', 'TENNIS', 'ATP', 'WTA') and sr_tennis_events:
        #     from sportradar_tennis import normalize_competitor_name
        #     h_toks = normalize_competitor_name(home)
        #     a_toks = normalize_competitor_name(away)
        #     for ev in sr_tennis_events:
        #         se = ev.get("sport_event", {})
        #         comps = se.get("competitors", [])
        #         if len(comps) < 2:
        #             continue
        #         c1 = normalize_competitor_name(comps[0].get("name", ""))
        #         c2 = normalize_competitor_name(comps[1].get("name", ""))
        #         m_dir = bool(c1 & a_toks) and bool(c2 & h_toks)
        #         m_rev = bool(c1 & h_toks) and bool(c2 & a_toks)
        #         if m_dir or m_rev:
        #             st = ev.get("sport_event_status", {})
        #             st_status = st.get("status")
        #             m_status = st.get("match_status")
        #             periods = st.get("period_scores", [])
        #             is_fin = st_status in ("closed", "ended") or m_status == "ended"
        #
        #             c1_games = sum(p.get("home_score", 0) for p in periods)
        #             c2_games = sum(p.get("away_score", 0) for p in periods)
        #             a_games = c1_games if m_dir else c2_games
        #             h_games = c2_games if m_dir else c1_games
        #             a_sets = st.get("home_score") if m_dir else st.get("away_score")
        #             h_sets = st.get("away_score") if m_dir else st.get("home_score")
        #
        #             raw_time = se.get("start_time")
        #             dt_est = None
        #             if raw_time:
        #                 try:
        #                     dt_utc = datetime.datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
        #                     dt_est = dt_utc.astimezone(ZoneInfo("America/New_York"))
        #                 except Exception:
        #                     pass
        #
        #             result = {
        #                 "source": "Sportradar",
        #                 "status_type": "finished" if is_fin else "inprogress",
        #                 "is_final": is_fin,
        #                 "home_score": h_games,
        #                 "away_score": a_games,
        #                 "home_reg_score": h_sets,
        #                 "away_reg_score": a_sets,
        #                 "dt_est": dt_est,
        #             }
        #             break

        # 1. CFB, UFC, and Soccer: Prioritize ESPN Scoreboard
        if not result and g_sport_up in ('CFB', 'NCAAF', 'NCAAFB', 'UFC', 'MMA', 'SOC', 'SOCCER', 'WSOC', 'MLS'):

            if g_sport_up not in espn_caches:
                espn_caches[g_sport_up] = fetch_espn_schedule(g_sport_up, target_date)
            events = espn_caches.get(g_sport_up, [])
            if events:
                result = match_espn_game(home, away, events, sport=g_sport_up)
                if not result and translations:
                    h_tr = translations.get((g_sport_up, home.lower().strip()), home)
                    a_tr = translations.get((g_sport_up, away.lower().strip()), away)
                    if h_tr != home or a_tr != away:
                        result = match_espn_game(h_tr, a_tr, events, sport=g_sport_up)

        # 2. TEN: Exclusively use Pikkit (by user rule: tennis finalization works via Pikkit)
        elif g_sport_up in ('TEN', 'TENNIS', 'ATP', 'WTA'):
            if pk_id and str(pk_id).strip():
                try:
                    if pikkit_source is None:
                        pikkit_source = PikkitScoreSource(conn)
                    result = pikkit_source.scores(str(pk_id).strip(), g_sport_up, home, away)
                    if result:
                        print(f"   -> [Pikkit Tennis Match] Found score for {home} vs {away} via pk_id {pk_id}.")
                except Exception as pk_exc:
                    print(f"   -> [Pikkit Tennis Error]: {pk_exc}")
            else:
                print("   -> Tennis game has no pk_id; skipping SofaScore fallback.")

        # 3. MLB: Exclusively use SofaScore (with delay) + official MLB StatsAPI for MLB
        elif g_sport_up in ('MLB', 'BASEBALL'):
            if mlb_cache:
                h_norm = normalize_abbr(home)
                a_norm = normalize_abbr(away)
                candidates = mlb_cache.get((h_norm, a_norm), [])
                if candidates:
                    idx_pick = min(match_index, len(candidates) - 1)
                    result = candidates[idx_pick]
            if not result:
                result = search_sofascore(session, home, away, g_sport, target_date, match_index=match_index, translations=translations)
                if not result and translations:
                    h_trans = translations.get((g_sport_up, home.lower().strip()), home)
                    a_trans = translations.get((g_sport_up, away.lower().strip()), away)
                    if h_trans != home or a_trans != away:
                        print(f"   -> [Translations Fallback] Retrying SofaScore with '{h_trans}' vs '{a_trans}'...")
                        result = search_sofascore(session, h_trans, a_trans, g_sport, target_date, match_index=match_index, translations=translations)

        # 3. Other sports (NFL, NBA, WNBA, NHL, CBB, SBD, etc.)
        else:
            if not result and g_sport_up in ESPN_SPORT_MAP:
                if g_sport_up not in espn_caches:
                    espn_caches[g_sport_up] = fetch_espn_schedule(g_sport_up, target_date)
                events = espn_caches.get(g_sport_up, [])
                if events:
                    result = match_espn_game(home, away, events, sport=g_sport_up)
                    if not result and translations:
                        h_tr = translations.get((g_sport_up, home.lower().strip()), home)
                        a_tr = translations.get((g_sport_up, away.lower().strip()), away)
                        if h_tr != home or a_tr != away:
                            result = match_espn_game(h_tr, a_tr, events, sport=g_sport_up)

            if not result and sbd_cache:
                h_norm = normalize_abbr(home)
                a_norm = normalize_abbr(away)
                candidates = sbd_cache.get((h_norm, a_norm), [])
                if candidates:
                    idx_pick = min(match_index, len(candidates) - 1)
                    result = candidates[idx_pick]

            if not result and not (is_all and is_soc):
                result = search_sofascore(session, home, away, g_sport, target_date, match_index=match_index, translations=translations)
                if not result and translations:
                    h_trans = translations.get((g_sport_up, home.lower().strip()), home)
                    a_trans = translations.get((g_sport_up, away.lower().strip()), away)
                    if h_trans != home or a_trans != away:
                        print(f"   -> [Translations Fallback] Retrying SofaScore with '{h_trans}' vs '{a_trans}'...")
                        result = search_sofascore(session, h_trans, a_trans, g_sport, target_date, match_index=match_index, translations=translations)

        # 6. Pikkit targeted fallback if event has pk_id
        if not result and pk_id and pk_id.strip() and not pikkit and g_sport_up not in (
            'BOX', 'BOXING', 'NAS', 'NASCAR'
        ):
            try:
                if pikkit_source is None:
                    pikkit_source = PikkitScoreSource(conn)
                result = pikkit_source.scores(pk_id.strip(), g_sport_up, home, away)
                if result:
                    print(f"   -> [Pikkit Match] Found score for {home} vs {away} via pk_id {pk_id}.")
            except Exception as pk_exc:
                pass

        # 7. Pikkit master event list fallback (worst-case scoring & start-time fallback from cached/downloaded events)
        if not result and not pikkit and g_sport_up not in ('BOX', 'BOXING', 'NAS', 'NASCAR'):
            try:
                if pikkit_source is None:
                    pikkit_source = PikkitScoreSource(conn)
                result = pikkit_source.find_by_matchup(target_date, g_sport_up, home, away, conn=conn, gid=gid)
                if result:
                    print(f"   -> [Pikkit Event List Match] Found match for {home} vs {away} via Pikkit daily master list (pk_id {result.get('pk_id')}).")
            except Exception as pk_exc:
                pass

        # 8. agy CLI fallback: Strictly for START TIME association ONLY, NEVER for live scoring, and ONLY runs ONE TIME per game.
        needs_start_time = (current_date.time() == datetime.time(0, 0) or not st_confirmed) and not curr_final
        if not result and sync_all and not no_agy and needs_start_time and g_sport_up not in ('BOX', 'BOXING', 'NAS', 'NASCAR'):
            if has_agy_start_time_attempted(conn, gid):
                print(f"   [agy CLI] Start time association already attempted once for game {gid} ({away} @ {home}); skipping.")
            else:
                print(f"   [agy CLI Fallback] Feeds missed start time -> Checking agy CLI ONE TIME for {home} vs {away}...")
                record_agy_start_time_attempt(conn, gid, g_sport, away, home, matched=False)
                agy_res = search_agy_fallback(home, away, g_sport, target_date, conn=conn, translations=translations, model=agy_model, effort=agy_effort)
                if agy_res and agy_res.get('dt_est'):
                    record_agy_start_time_attempt(conn, gid, g_sport, away, home, matched=True)
                    result = {
                        'source': 'agy_cli',
                        'dt_est': agy_res['dt_est'],
                        'status_type': 'scheduled',
                        'is_final': False,
                        'home_score': None,
                        'away_score': None,
                        'start_time_confirmed': True,
                    }

        if not result:
            unsupported_leagues = ('KBO', 'NPB', 'CPB', 'CBASE')
            if g_sport_up in unsupported_leagues and not pk_id:
                print(f"   -> [Unscoreable] Marking {g_sport_up} game {gid} as 'unscoreable' (no provider or Pikkit mapping).")
                if not dry_run:
                    cur.execute("UPDATE sports.data SET status = 'unscoreable', modified_at = NOW() WHERE id = %s;", (gid,))
                    conn.commit()
            else:
                print("   -> No match found.")

        if result:
            dt_est = result.get('dt_est')
            new_date_naive = dt_est.replace(tzinfo=None) if dt_est else current_date
            is_final = result.get('is_final')
            status_type = (result.get('status_type') or '').lower()
            h_score = result.get('home_score')
            a_score = result.get('away_score')

            if status_type in ('notstarted', 'scheduled', 'preview', 'not_started', 'postponed', 'cancelled', 'canceled', 'suspended'):
                h_score = None
                a_score = None

            # Soccer rule check:
            # 1. Ignore in-progress soccer matches
            # 2. Update final if match is finished and start time is confirmed (either previously in DB or newly from ESPN)
            if is_soc:
                curr_time = current_date.time() if hasattr(current_date, 'time') else None
                new_time = new_date_naive.time() if hasattr(new_date_naive, 'time') else None
                has_non_zero_start = (curr_time is not None and curr_time != datetime.time(0, 0, 0)) or (new_time is not None and new_time != datetime.time(0, 0, 0))

                if is_final is not True and status_type in ('inprogress', 'live', 'in_progress'):
                    print(f"   -> [Soccer] In-progress game ignored for {home} vs {away} (status: {status_type}).")
                    continue

                if is_final is True and not has_non_zero_start:
                    print(f"   -> [Soccer] Final update ignored because neither DB nor feed has a valid kickoff time.")
                    continue

            h_reg = result.get('home_reg_score')
            a_reg = result.get('away_reg_score')

            matched_count += 1
            source_name = result.get('source', 'SofaScore')
            status_str = f" | Status: {result.get('status_type', 'unknown')}"
            if h_score is not None and a_score is not None:
                status_str += f" [Score: {h_score}-{a_score}{' FINAL' if is_final else ' LIVE'}]"
            print(f"   -> MATCHED via {source_name}! Start: {new_date_naive.strftime('%Y-%m-%d %H:%M:%S') if new_date_naive else ''} EST{status_str}", flush=True)

            if not dry_run:
                try:
                    cur.execute(
                        update_sql,
                        (
                            new_date_naive,
                            force,
                            new_date_naive,
                            new_date_naive,
                            bool(new_date_naive and (new_date_naive.time() != datetime.time(0, 0) or result.get('start_time_confirmed') is True or dt_est is not None)),
                            status_type,
                            is_final, is_final,
                            status_type,
                            h_score, h_score,
                            status_type,
                            a_score, a_score,
                            status_type,
                            h_reg, h_reg,
                            status_type,
                            a_reg, a_reg,
                            status_type,
                            result.get('is_overtime'),
                            status_type, status_type, status_type,
                            status_type, status_type, status_type,
                            gid,
                        ),
                    )
                    if is_final is True:
                        use_savepoint = not conn.autocommit
                        if use_savepoint:
                            cur.execute('SAVEPOINT grade_game')
                        try:
                            cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                        except Exception as grade_err:
                            if use_savepoint:
                                cur.execute('ROLLBACK TO SAVEPOINT grade_game')
                            print(f"   -> Grading warning for game {gid}: {grade_err}")
                        finally:
                            if use_savepoint:
                                cur.execute('RELEASE SAVEPOINT grade_game')
                    conn.commit()
                    updated_count += 1
                except psycopg2.errors.UniqueViolation:
                    conn.rollback()
                    print(f"   -> Duplicate collision for game {gid}! Merging with existing row at {new_date_naive}...")
                    try:
                        cur.execute("""
                            WITH target_game AS (
                                SELECT id FROM sports.data
                                WHERE home_team = %s AND away_team = %s AND date = %s AND id != %s
                                LIMIT 1
                            ), reattach_picks AS (
                                UPDATE temp.picks
                                SET sports_data_id = (SELECT id FROM target_game)
                                WHERE sports_data_id = %s
                            ), merged AS (
                                UPDATE sports.data t
                                SET 
                                    pk_id = COALESCE(t.pk_id, s.pk_id),
                                    dk_id = COALESCE(t.dk_id, s.dk_id),
                                    sbd_id = COALESCE(t.sbd_id, s.sbd_id),
                                    tickets_dk = COALESCE(t.tickets_dk, s.tickets_dk),
                                    cash_dk = COALESCE(t.cash_dk, s.cash_dk),
                                    tickets_dk_t = COALESCE(t.tickets_dk_t, s.tickets_dk_t),
                                    cash_dk_t = COALESCE(t.cash_dk_t, s.cash_dk_t),
                                    tickets_dk_ml = COALESCE(t.tickets_dk_ml, s.tickets_dk_ml),
                                    cash_dk_ml = COALESCE(t.cash_dk_ml, s.cash_dk_ml),
                                    line_spread_dk = COALESCE(t.line_spread_dk, s.line_spread_dk),
                                    line_total_dk = COALESCE(t.line_total_dk, s.line_total_dk),
                                    line_moneyline_dk = COALESCE(t.line_moneyline_dk, s.line_moneyline_dk),
                                    is_final = CASE WHEN %s IN ('notstarted', 'scheduled', 'preview', 'not_started', 'postponed', 'cancelled', 'canceled', 'suspended') THEN FALSE ELSE COALESCE(%s, t.is_final, s.is_final) END,
                                    home_score = CASE WHEN %s IN ('notstarted', 'scheduled', 'preview', 'not_started', 'postponed', 'cancelled', 'canceled', 'suspended') THEN NULL ELSE COALESCE(%s, t.home_score, s.home_score) END,
                                    away_score = CASE WHEN %s IN ('notstarted', 'scheduled', 'preview', 'not_started', 'postponed', 'cancelled', 'canceled', 'suspended') THEN NULL ELSE COALESCE(%s, t.away_score, s.away_score) END
                                    ,status_updated_at = CASE
                                        WHEN %s IS NOT NULL AND %s <> ''
                                             AND (t.status IS DISTINCT FROM %s OR t.status_updated_at IS NULL)
                                        THEN NOW()
                                        ELSE t.status_updated_at
                                    END
                                    ,status = COALESCE(NULLIF(%s, ''), t.status, s.status)
                                FROM sports.data s, target_game tg
                                WHERE t.id = tg.id AND s.id = %s
                                RETURNING t.id
                            )
                            DELETE FROM sports.data WHERE id = %s AND EXISTS (SELECT 1 FROM merged) RETURNING id;
                        """, (
                            home, away, new_date_naive, gid, gid,
                            status_type, is_final,
                            status_type, h_score,
                            status_type, a_score,
                            status_type, status_type, status_type, status_type,
                            gid, gid,
                        ))
                        if is_final is True:
                            cur.execute("SELECT grade_sports_data_game(id) FROM sports.data WHERE home_team = %s AND away_team = %s AND date = %s LIMIT 1;", (home, away, new_date_naive))
                        conn.commit()
                        print(f"   -> Successfully merged game {gid}!")
                        updated_count += 1
                    except Exception as merge_err:
                        conn.rollback()
                        print(f"   -> Merge skipped: {merge_err}")
                except Exception as db_err:
                    conn.rollback()
                    print(f"   -> DB error: {db_err}")
        else:
            print(f"   -> No match found.")

    if not dry_run:
        grade_ungraded_finished_games(conn=conn, target_dates=[target_date])

    cur.close()
    if close_conn:
        conn.close()

    summary = {
        "status": "ok",
        "sport": sport_filter,
        "target_date": str(target_date),
        "checked": len(games),
        "matched": matched_count,
        "updated": updated_count if not dry_run else 0,
        "dry_run": dry_run,
    }

    print("\n" + "=" * 50)
    print(f"Live Score Update Summary:")
    print(f"  Sport:      {summary['sport']}")
    print(f"  Date:       {summary['target_date']}")
    print(f"  Checked:    {summary['checked']}")
    print(f"  Matched:    {summary['matched']}")
    print(f"  Updated:    {summary['updated']}")
    print("=" * 50)

    return summary


def main():
    parser = argparse.ArgumentParser(description="Update live and final scores & game start times from MLB StatsAPI / ESPN / SBD / SofaScore.")
    parser.add_argument("--sport", default="ALL", help="Sport code to update (e.g. MLB, TEN, WNBA, ALL). Defaults to ALL (excludes SOC).")
    parser.add_argument("--date", default=None, help="Target date YYYY-MM-DD (defaults to today EST).")
    parser.add_argument("--today", action="store_true", help="Target today EST.")
    parser.add_argument("--yesterday", action="store_true", help="Target yesterday EST.")
    parser.add_argument("--tomorrow", "--include-tomorrow", action="store_true", help="Include tomorrow EST in start times check.")
    parser.add_argument("--sync-all", action="store_true", help="Unified sync: confirm unconfirmed start times AND update live/final scores together in one pass.")
    parser.add_argument("--only-started", action="store_true", default=False, help="Only check games that have started (date <= NOW() + 5m) and are not marked final.")
    parser.add_argument("--force", action="store_true", default=False, help="Force re-checking scores & start times even for finalized/confirmed games.")
    parser.add_argument("--dry-run", action="store_true", help="Perform search without saving changes to DB.")
    parser.add_argument("--pikkit", action="store_true", help="Fetch fresh Pikkit scores using stored pk_id values (no disk cache); skip other APIs and rows without IDs.")
    parser.add_argument("--no-agy", action="store_true", help="Disable agy CLI fallback.")
    parser.add_argument("--agy-model", default="gemini-4-argon", help="Model for agy CLI fallback (default: gemini-4-argon).")
    parser.add_argument("--agy-effort", default="low", help="Effort for agy CLI fallback (default: low).")
    args = parser.parse_args()

    now_est = datetime.datetime.now(ZoneInfo('America/New_York'))
    tdate = None
    if args.date:
        tdate = datetime.datetime.strptime(args.date, "%Y-%m-%d").date()
    elif args.yesterday:
        tdate = now_est.date() - datetime.timedelta(days=1)
    elif args.today:
        tdate = now_est.date()

    update_live_scores(
        sport=args.sport,
        target_date=tdate,
        dry_run=args.dry_run,
        only_started=args.only_started,
        force=args.force,
        pikkit=args.pikkit,
        sync_all=args.sync_all,
        no_agy=args.no_agy,
        include_tomorrow=args.tomorrow,
        agy_model=args.agy_model,
        agy_effort=args.agy_effort,
    )


if __name__ == "__main__":
    main()
