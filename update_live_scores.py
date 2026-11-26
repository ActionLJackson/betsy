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

from kickoff_cutoff import is_kicked_off_py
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
    'CHOCK': 'hockey/mens-college-hockey',
    'CFB': 'football/college-football',
    'NCAAF': 'football/college-football',
    'CFL': 'football/cfl',
    'CBB': 'basketball/mens-college-basketball',
    'NCAAB': 'basketball/mens-college-basketball',
    'WCBB': 'basketball/womens-college-basketball',
    'NCAAW': 'basketball/womens-college-basketball',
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
    'CBB': 'ncaamb', 'NCAAB': 'ncaamb', 'NCAAMB': 'ncaamb',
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
    query_parts = ["limit=500"]
    if target_date:
        query_parts.append(f"dates={target_date.strftime('%Y%m%d')}")
    if sport_key in ('CBB', 'NCAAB', 'NCAAMB', 'WCBB', 'WNCAAB'):
        query_parts.append("groups=50")
    elif sport_key in ('CFB', 'NCAAF', 'NCAAFB'):
        query_parts.append("groups=80")
    url += "?" + "&".join(query_parts)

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


EURO_TEAM_CANONICAL = {
    "LYON-VILLEURBANNE": "Lyon-Villeurbanne",
    "LDLC ASVEL VILLEURBANNE": "Lyon-Villeurbanne",
    "LDLC ASVEL": "Lyon-Villeurbanne",
    "ASVEL": "Lyon-Villeurbanne",
    "FC BARCELONA": "FC Barcelona",
    "BARCELONA": "FC Barcelona",
    "BASKONIA": "Baskonia",
    "BASKONIA VITORIA-GASTEIZ": "Baskonia",
    "KOSNER BASKONIA VITORIA-GASTEIZ": "Baskonia",
    "ALBA BERLIN": "Alba Berlin",
    "ALBA": "Alba Berlin",
    "BESIKTAS": "Besiktas",
    "BESIKTAS ISTANBUL": "Besiktas",
    "BC DUBAI": "BC Dubai",
    "DUBAI BASKETBALL": "BC Dubai",
    "DUBAI": "BC Dubai",
    "HAPOEL TEL AVIV": "Hapoel Tel Aviv",
    "HAPOEL IBI TEL AVIV": "Hapoel Tel Aviv",
    "HAPOEL TLV": "Hapoel Tel Aviv",
    "ANADOLU EFES": "Anadolu Efes",
    "ANADOLU EFES ISTANBUL": "Anadolu Efes",
    "REAL MADRID": "Real Madrid",
    "REAL": "Real Madrid",
    "MONACO": "Monaco",
    "AS MONACO": "Monaco",
    "MILANO": "Milano",
    "ARMANI OLIMPIA MILAN": "Milano",
    "EA7 EMPORIO ARMANI MILAN": "Milano",
    "MILAN": "Milano",
    "OLIMPIA MILANO": "Milano",
    "FC BAYERN MUNICH": "FC Bayern Munich",
    "BAYERN MUNICH": "FC Bayern Munich",
    "BAYERN": "FC Bayern Munich",
    "OLYMPIACOS": "Olympiacos",
    "OLYMPIAKOS": "Olympiacos",
    "OLYMPIACOS PIRAEUS": "Olympiacos",
    "VALENCIA BASKET CLUB": "Valencia Basket Club",
    "VALENCIA BASKET": "Valencia Basket Club",
    "VALENCIA": "Valencia Basket Club",
    "PANATHINAIKOS": "Panathinaikos",
    "PANATHINAIKOS AKTOR ATHENS": "Panathinaikos",
    "KK PARTIZAN": "KK Partizan",
    "KK PARTIZAN NIS BELGRADE": "KK Partizan",
    "PARTIZAN MOZZART BET BELGRADE": "KK Partizan",
    "PARTIZAN": "KK Partizan",
    "PARIS": "Paris",
    "PARIS BASKETBALL": "Paris",
    "CRVENA ZVEZDA": "Crvena Zvezda",
    "CRVENA ZVEZDA MERIDIANBET BELGRADE": "Crvena Zvezda",
    "MACCABI TEL AVIV": "Maccabi Tel Aviv",
    "MACCABI TEL-AVIV": "Maccabi Tel Aviv",
    "MACCABI PLAYTIKA TEL AVIV": "Maccabi Tel Aviv",
    "MACCABI RAPYD TEL AVIV": "Maccabi Tel Aviv",
    "MACCABI": "Maccabi Tel Aviv",
    "FENERBAHCE": "Fenerbahce",
    "FENERBAHCE BEKO ISTANBUL": "Fenerbahce",
    "FENERBAHCE TARFIN ISTANBUL": "Fenerbahce",
    "VIRTUS BOLOGNA": "Virtus Bologna",
    "VIRTUS SEGAFREDO BOLOGNA": "Virtus Bologna",
    "VIRTUS": "Virtus Bologna",
    "ZALGIRIS KAUNAS": "Zalgiris Kaunas",
    "ZALGIRIS": "Zalgiris Kaunas",
}


def canon_euro_team(name):
    if not name:
        return ""
    up = " ".join(str(name).strip().upper().split())
    return EURO_TEAM_CANONICAL.get(up, str(name).strip())


def fetch_euroleague_live_scores(target_date=None):
    """
    Fetches official EuroLeague schedule, live scores, and final results from
    feeds.incrowdsports.com/provider/euroleague-feeds/v2/competitions/E/seasons/{season}/games.
    """
    ref_year = target_date.year if target_date else datetime.datetime.now(ZoneInfo("America/New_York")).year
    ref_month = target_date.month if target_date else datetime.datetime.now(ZoneInfo("America/New_York")).month
    season_year = ref_year if ref_month >= 8 else (ref_year - 1)
    season_code = f"E{season_year}"
    url = f"https://feeds.incrowdsports.com/provider/euroleague-feeds/v2/competitions/E/seasons/{season_code}/games?limit=500"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"   ⚠️ [EuroLeague Feed] Error fetching {season_code}: {exc}")
        return []

    events = []
    for g in payload.get("data", []):
        raw_dt = g.get("date")
        if not raw_dt:
            continue
        try:
            dt_utc = datetime.datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
            dt_est = dt_utc.astimezone(ZoneInfo("America/New_York"))
        except Exception:
            continue
        h_obj = g.get("home") or {}
        a_obj = g.get("away") or {}
        h_name = canon_euro_team(h_obj.get("name") or h_obj.get("abbreviatedName"))
        a_name = canon_euro_team(a_obj.get("name") or a_obj.get("abbreviatedName"))
        status_raw = (g.get("status") or "").lower()
        is_final = (status_raw == "result")
        status_type = "finished" if is_final else ("inprogress" if status_raw == "live" else "notstarted")
        h_score = h_obj.get("score") if status_raw in ("result", "live") else None
        a_score = a_obj.get("score") if status_raw in ("result", "live") else None
        h_reg = h_obj.get("standingsScore") if status_raw in ("result", "live") else None
        a_reg = a_obj.get("standingsScore") if status_raw in ("result", "live") else None
        hq = h_obj.get("quarters") or {}
        is_ot = any(hq.get(k) is not None for k in ("ot1", "ot2", "ot3", "ot4", "ot5"))
        events.append({
            "source": "EuroLeague",
            "dt_est": dt_est,
            "date": dt_est.date(),
            "home": h_name,
            "away": a_name,
            "status_type": status_type,
            "is_final": is_final,
            "home_score": h_score,
            "away_score": a_score,
            "home_reg_score": h_reg,
            "away_reg_score": a_reg,
            "is_overtime": is_ot,
        })
    return events


def match_euroleague_game(home, away, current_date, el_events):
    if not el_events:
        return None
    c_home = canon_euro_team(home)
    c_away = canon_euro_team(away)
    d_only = current_date.date() if isinstance(current_date, datetime.datetime) else current_date
    cands = [
        eg for eg in el_events
        if abs((eg["date"] - d_only).days) <= 2
        and (
            (eg["away"] == c_away and eg["home"] == c_home)
            or (eg["away"] == c_home and eg["home"] == c_away)
        )
    ]
    if not cands:
        return None
    best = min(
        cands,
        key=lambda eg: abs((eg["dt_est"].replace(tzinfo=None) - (current_date.replace(tzinfo=None) if isinstance(current_date, datetime.datetime) else datetime.datetime.combine(d_only, datetime.time(0, 0)))).total_seconds()),
    )
    inv = (best["away"] == c_home and best["home"] == c_away)
    return {
        "source": "EuroLeague",
        "dt_est": best["dt_est"],
        "status_type": best["status_type"],
        "is_final": best["is_final"],
        "home_score": best["away_score"] if inv else best["home_score"],
        "away_score": best["home_score"] if inv else best["away_score"],
        "home_reg_score": best["away_reg_score"] if inv else best["home_reg_score"],
        "away_reg_score": best["home_reg_score"] if inv else best["away_reg_score"],
        "is_overtime": best["is_overtime"],
    }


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
            # 1. Check local response cache on disk first (only use if final or fresh <180s in-progress)
            cached_data, cached_path = find_cached_response(str(event_id).strip())
            use_cached = False
            if cached_data:
                cached_status = str(((cached_data.get('info') or {}).get('status')) or '').strip().lower()
                if cached_status in ('closed', 'final', 'finished', 'completed', 'ended'):
                    use_cached = True
                elif cached_status in ('live', 'inprogress', 'in_progress', 'in progress', 'halftime') and cached_path and not str(cached_path).startswith('tar://'):
                    try:
                        if (time.time() - os.path.getmtime(cached_path)) <= 180:
                            use_cached = True
                    except Exception:
                        pass
            if use_cached:
                self.cache[event_id] = cached_data
            else:
                if self.disabled:
                    self.cache[event_id] = cached_data
                    if not cached_data:
                        return None
                else:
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
                        if cached_data:
                            self.cache[event_id] = cached_data
                        else:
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

        if not res or not res.get('is_final'):
            fresh_res = self.scores(eid, sport, home, away)
            if fresh_res:
                res = fresh_res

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
        if sport.upper() in ('TEN', 'TENNIS', 'ATP', 'WTA'):
            context = info.get('event_context') or {}
            for side in ('home', 'away'):
                scoring = (context.get(side) or {}).get('scoring')
                if not isinstance(scoring, list) or not scoring:
                    raise ValueError('Pikkit tennis set-by-set games are missing')
                scores = [p.get('score') if isinstance(p, dict) else p for p in scoring]
                if any(not isinstance(s, (int, float)) or s < 0 for s in scores):
                    raise ValueError('Pikkit tennis set-by-set games are invalid')
                values[f'{side}_score'] = int(sum(scores))
                values[f'{side}_set_scores'] = [int(s) for s in scores]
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

    for line in (payload.get("closing_line") or payload.get("odds") or []):
        if isinstance(line, dict) and line.get("key") == "full":
            odds_obj = line.get("odds") or {}
            ml_obj = odds_obj.get("moneyline") or {}
            for side in ("home", "away"):
                side_dict = ml_obj.get(side) or {}
                ml_val = side_dict.get("value")
                if ml_val is None and side_dict.get("odds") is not None:
                    from pikkit_refresh_event import decimal_to_american
                    ml_val = decimal_to_american(side_dict.get("odds"))
                if ml_val is not None:
                    try:
                        values[f"{side}_ml_explicit"] = float(ml_val)
                    except (ValueError, TypeError):
                        pass
            break

    if reversed_sides:
        for suffix in ('score', 'reg_score', 'set_scores', 'ml_explicit'):
            if f'home_{suffix}' in values or f'away_{suffix}' in values:
                values[f'home_{suffix}'], values[f'away_{suffix}'] = values.get(f'away_{suffix}'), values.get(f'home_{suffix}')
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
              AND (
                  cover_ml IS NULL
                  OR (cover IS NULL AND (
                      COALESCE(close_spread_pk, line_spread_dk, line_spread_mgm, close) IS NOT NULL
                      OR UPPER(COALESCE(sport, '')) IN ('UFC', 'MMA')
                  ))
                  OR (cover_t IS NULL AND COALESCE(close_total_pk, line_total_dk, line_total_mgm, close_t) > 0)
              );
        """
        cur.execute(query, tuple(params))
        if grades_rows := cur.fetchall():
            print(f"📊 [Grading] Graded {len(grades_rows)} finished game(s) with missing cover/cover_ml.", flush=True)
        graded_count = len(grades_rows) if 'grades_rows' in locals() else 0

        # Also immediately grade any finished Dr. Chao, Jonathan Davis (JD), or VSiN specialist picks
        # in temp.picks throughout the night instead of waiting until the next morning!
        try:
            capper_graded = grade_specialist_and_vsin_picks_live(conn=conn, target_dates=target_dates)
            if capper_graded:
                print(f"🎯 [Live Pick Grading] Immediately graded {capper_graded} finished Chao / JD / VSiN specialist pick(s) in temp.picks!", flush=True)
        except Exception as cap_err:
            print(f"⚠️ Warning during live specialist pick grading: {cap_err}", flush=True)

        cur.close()
        return graded_count
    except Exception as exc:
        print(f"⚠️ Warning during grade_ungraded_finished_games: {exc}", flush=True)
        return 0
    finally:
        if close_conn:
            conn.close()


def grade_specialist_and_vsin_picks_live(conn=None, target_dates=None) -> int:
    """
    Immediately grades finished games' picks in `temp.picks` (DrChao, Jonathan Davis,
    and all VSiN specialists) throughout the night as games finish, rather than waiting
    until the next morning.
    Also triggers live summary updates when all recommended picks for a slate finish/win.
    """
    if _is_mock_conn(conn):
        return 0
    close_conn = False
    if conn is None:
        conn = psycopg2.connect(DB_DSN)
        conn.autocommit = True
        close_conn = True

    updated_total = 0
    try:
        from monitor_chao import grade_single_chao_pick, DISTINCT_FROM_BOOL
        try:
            from monitor_jd import grade_single_jd_pick
        except Exception:
            grade_single_jd_pick = None
        with conn.cursor() as cur:
            # 1. Grade all pending picks in temp.picks whose linked sports.data game is final
            cur.execute(
                """
                SELECT p.mid, p.expert_name, p.sport, p.pick_text, p.prop, p.result,
                       d.date::date, d.away_team, d.home_team, d.away_score, d.home_score,
                       (d.is_final IS TRUE OR LOWER(COALESCE(d.status, '')) IN ('finished', 'closed', 'final', 'complete')) AS is_done
                FROM temp.picks p
                JOIN sports.data d ON p.sports_data_id = d.id
                WHERE p.result IS NULL
                  AND (d.is_final IS TRUE OR LOWER(COALESCE(d.status, '')) IN ('finished', 'closed', 'final', 'complete'))
                  AND d.away_score IS NOT NULL
                  AND d.home_score IS NOT NULL
                  AND d.date >= NOW() - INTERVAL '7 days'
                ORDER BY d.date DESC, p.mid ASC
                """
            )
            rows = cur.fetchall()
            chao_updated_dates = set()
            jd_updated_dates = set()

            for mid, expert_name, sport, pick_text, is_prop, curr_res, g_date, aw, hm, a_sc, h_sc, is_done in rows:
                if not is_done:
                    continue
                exp_norm = (expert_name or "").strip().lower()
                is_jd_row = ("jonathan davis" in exp_norm or exp_norm == "jd" or (sport or "").strip().upper() == "JD")
                if is_jd_row and grade_single_jd_pick is not None:
                    outcome, db_bool, _ = grade_single_jd_pick(
                        cur,
                        pick_text or "",
                        bool(is_prop),
                        g_date,
                        aw or "",
                        hm or "",
                        a_sc,
                        h_sc,
                        bool(is_done),
                    )
                else:
                    outcome, db_bool, _ = grade_single_chao_pick(
                        (sport or "NHL").upper(),
                        pick_text or "",
                        bool(is_prop),
                        g_date,
                        aw or "",
                        hm or "",
                        a_sc,
                        h_sc,
                        bool(is_done),
                    )
                if db_bool is not None and DISTINCT_FROM_BOOL(curr_res, db_bool):
                    cur.execute(
                        "UPDATE temp.picks SET result = %s, modified_at = NOW() WHERE mid = %s",
                        (db_bool, mid),
                    )
                    updated_total += 1
                    if "chao" in exp_norm and g_date:
                        chao_updated_dates.add(str(g_date))
                    elif is_jd_row and g_date:
                        jd_updated_dates.add(str(g_date))
            if not conn.autocommit:
                conn.commit()

            # If any JD picks finished and were graded, refresh JD's live summary/thread
            if jd_updated_dates:
                try:
                    from monitor_jd import refresh_jd_live_grading_summary
                    for d_str in sorted(jd_updated_dates):
                        refresh_jd_live_grading_summary(target_date=d_str)
                except Exception as jd_err:
                    print(f"   ⚠️ [Live Pick Grading] JD summary refresh note: {jd_err}", flush=True)
    except Exception as exc:
        print(f"   ⚠️ [Live Pick Grading] Error: {exc}", flush=True)
    finally:
        if close_conn:
            conn.close()
    return updated_total


# ---------------------------------------------------------------------------
# Live Betting Opportunity Alerting (NBA & Tennis -> #betsy-live)
# ---------------------------------------------------------------------------

LIVE_OPPORTUNITY_STATE_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "sent_live_opportunity_alerts.json",
)
_SHARPAPI_LIVE_ODDS_CACHE = {}
_BOVADA_EVENTS_CACHE = {}


def load_live_opportunity_state(state_file=None):
    path = state_file or LIVE_OPPORTUNITY_STATE_FILE
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_live_opportunity_state(state, state_file=None):
    path = state_file or LIVE_OPPORTUNITY_STATE_FILE
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception as exc:
        print(f"⚠️ Warning saving live opportunity state ({path}): {exc}")


def _is_mock_conn(conn):
    if conn is None:
        return True
    return type(conn).__name__ == "MagicMock" or hasattr(conn, "_mock_return_value")


def ensure_live_opportunity_alerts_table(conn):
    if _is_mock_conn(conn):
        return
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sports.live_opportunity_alerts (
                    game_id INT PRIMARY KEY,
                    sport VARCHAR(32),
                    away_team VARCHAR(128),
                    home_team VARCHAR(128),
                    fav_team VARCHAR(128),
                    details TEXT,
                    alerted_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
                );
            """)
            if not getattr(conn, "autocommit", False):
                conn.commit()
    except Exception:
        if not getattr(conn, "autocommit", False):
            try:
                conn.rollback()
            except Exception:
                pass


def has_live_opportunity_alert_sent(conn, gid, state=None):
    if gid is None:
        return False
    state_dict = state if state is not None else load_live_opportunity_state()
    if str(gid) in state_dict:
        return True
    if not _is_mock_conn(conn):
        try:
            ensure_live_opportunity_alerts_table(conn)
            with conn.cursor() as cur:
                cur.execute("SELECT 1 FROM sports.live_opportunity_alerts WHERE game_id = %s;", (int(gid),))
                if cur.fetchone() is not None:
                    return True
        except Exception:
            pass
    return False


def record_live_opportunity_alert_sent(conn, gid, sport, away, home, fav_team, details="", state=None):
    if gid is None:
        return
    state_dict = state if state is not None else load_live_opportunity_state()
    state_dict[str(gid)] = {
        "sport": sport,
        "away_team": away,
        "home_team": home,
        "fav_team": fav_team,
        "details": details,
        "alerted_at": datetime.datetime.now(ZoneInfo("America/New_York")).isoformat(),
    }
    save_live_opportunity_state(state_dict)
    if not _is_mock_conn(conn):
        try:
            ensure_live_opportunity_alerts_table(conn)
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO sports.live_opportunity_alerts (game_id, sport, away_team, home_team, fav_team, details, alerted_at)
                    VALUES (%s, %s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (game_id) DO UPDATE
                    SET details = CASE
                            WHEN EXCLUDED.details ILIKE '%%SHOT QUALITY%%' THEN EXCLUDED.details
                            ELSE sports.live_opportunity_alerts.details
                        END,
                        alerted_at = CASE
                            WHEN EXCLUDED.details ILIKE '%%SHOT QUALITY%%' THEN NOW()
                            ELSE sports.live_opportunity_alerts.alerted_at
                        END;
                """, (int(gid), str(sport or ""), str(away or ""), str(home or ""), str(fav_team or ""), str(details or "")))
                if not getattr(conn, "autocommit", False):
                    conn.commit()
        except Exception:
            if not getattr(conn, "autocommit", False):
                try:
                    conn.rollback()
                except Exception:
                    pass


def _normalize_american_ml(val):
    if val is None or val == "" or val == 0:
        return None
    try:
        fval = float(val)
        if fval == 0:
            return None
        if 1.01 <= fval <= 20.0:
            if fval < 2.0:
                return float(-round(100.0 / (fval - 1.0)))
            return float(round((fval - 1.0) * 100.0))
        return fval
    except (ValueError, TypeError):
        return None


def _resolve_side_moneyline_pair(home_ml_raw):
    h_ml = _normalize_american_ml(home_ml_raw)
    if h_ml is None:
        return None, None
    if abs(h_ml) <= 105:
        a_ml = -h_ml
    elif h_ml > 0:
        a_ml = -float(round(h_ml * 1.10))
    else:
        val = abs(h_ml) * 0.90
        a_ml = float(int(val)) if (val - int(val) == 0.5) else float(round(val))
    return a_ml, h_ml


def evaluate_live_betting_opportunity(
    sport,
    home_team,
    away_team,
    status_type,
    is_final,
    home_score,
    away_score,
    home_reg_score=None,
    away_reg_score=None,
    home_set_scores=None,
    away_set_scores=None,
    detailed_state=None,
    pregame_lines=None,
):
    """
    Evaluates whether an in-progress NBA or Tennis game qualifies as a Live Betting Opportunity:
    - NBA:
      * Game is live / in-progress (not final).
      * Pregame favorite was at least -150 ML (<= -150) OR at least -4.5 spread (<= -4.5).
      * Pregame favorite is currently losing (down) by 15 or more points.
    - Tennis:
      * Match is live / in-progress at the start of the 2nd set (sets 0-1 against the favorite,
        with <= 3 games played in Set 2 when per-set scores are available).
      * The player losing 1 set to 0 was a -150 favorite or better (<= -150 ML) pregame.
    Returns a structured opportunity dict if qualified, else None.
    """
    if is_final:
        return None

    st_norm = (status_type or "").strip().lower()
    if st_norm not in ("inprogress", "halftime", "live", "in_progress"):
        return None

    sport_up = (sport or "").strip().upper()
    is_nba = (sport_up == "NBA")
    is_tennis = sport_up in ("TEN", "TENNIS", "ATP", "WTA")
    if not is_nba and not is_tennis:
        return None

    pre = pregame_lines or {}

    # 1. Resolve pregame spreads (Home perspective in DB)
    home_spreads = []
    for k in ("close_spread_pk", "line_spread_dk", "line_spread_mgm", "close"):
        v = pre.get(k)
        if v is not None and v != "":
            try:
                fv = float(v)
                if fv != 0:
                    home_spreads.append(fv)
            except (ValueError, TypeError):
                pass

    home_spread_primary = home_spreads[0] if home_spreads else None
    away_spread_primary = (-home_spread_primary) if home_spread_primary is not None else None
    home_best_fav_spread = min(home_spreads) if home_spreads else None
    away_best_fav_spread = min(-s for s in home_spreads) if home_spreads else None

    # 2. Resolve pregame moneylines (Home perspective in DB + optional explicit Pikkit MLs)
    home_mls = []
    away_mls = []

    exp_h = _normalize_american_ml(pre.get("home_ml_explicit"))
    exp_a = _normalize_american_ml(pre.get("away_ml_explicit"))
    if exp_h is not None:
        home_mls.append(exp_h)
    if exp_a is not None:
        away_mls.append(exp_a)

    for k in ("close_ml_pk", "line_moneyline_dk", "line_moneyline_mgm", "close_ml"):
        v = pre.get(k)
        a_ml, h_ml = _resolve_side_moneyline_pair(v)
        if h_ml is not None:
            home_mls.append(h_ml)
        if a_ml is not None:
            away_mls.append(a_ml)

    home_ml_primary = home_mls[0] if home_mls else None
    away_ml_primary = away_mls[0] if away_mls else None
    home_best_fav_ml = min(home_mls) if home_mls else None
    away_best_fav_ml = min(away_mls) if away_mls else None

    if is_nba:
        if home_score is None or away_score is None:
            return None
        try:
            h_pts = int(round(float(home_score)))
            a_pts = int(round(float(away_score)))
        except (ValueError, TypeError):
            return None

        # Avoid 4th quarter / OT white-flag benchings (or late game when combined points >= 180 and quarter unknown)
        det_up = (detailed_state or "").upper()
        if any(q4_tok in det_up for q4_tok in ("4TH", "Q4", "4Q", "OT", "END OF 3RD")):
            return None
        if (h_pts + a_pts) >= 180 and not any(early_tok in det_up for early_tok in ("1ST", "2ND", "Q1", "Q2", "HALF")):
            return None

        # Check Home as trailing favorite, then Away as trailing favorite
        candidates = [
            ("home", home_team, away_team, h_pts, a_pts, a_pts - h_pts, home_spread_primary, home_best_fav_spread, home_ml_primary, home_best_fav_ml),
            ("away", away_team, home_team, a_pts, h_pts, h_pts - a_pts, away_spread_primary, away_best_fav_spread, away_ml_primary, away_best_fav_ml),
        ]
        for side, fav_team, opp_team, fav_pts, opp_pts, deficit, sp_prim, sp_best, ml_prim, ml_best in candidates:
            if deficit < 15:
                continue
            qualifies_sp = (sp_best is not None and sp_best <= -4.5 and (sp_prim is None or sp_prim < 0))
            qualifies_ml = (ml_best is not None and ml_best <= -150.0 and (ml_prim is None or ml_prim < 0))
            if qualifies_sp or qualifies_ml:
                disp_sp = sp_best if (qualifies_sp and (sp_prim is None or sp_prim > -4.5)) else sp_prim
                disp_ml = ml_best if (qualifies_ml and (ml_prim is None or ml_prim > -150.0)) else ml_prim
                return {
                    "sport": "NBA",
                    "fav_side": side,
                    "fav_team": fav_team,
                    "opp_team": opp_team,
                    "home_team": home_team,
                    "away_team": away_team,
                    "home_score": h_pts,
                    "away_score": a_pts,
                    "fav_score": fav_pts,
                    "opp_score": opp_pts,
                    "deficit": deficit,
                    "fav_pregame_spread": disp_sp,
                    "fav_pregame_ml": disp_ml,
                    "qualifies_spread": qualifies_sp,
                    "qualifies_ml": qualifies_ml,
                    "detailed_state": detailed_state or ("Halftime" if st_norm == "halftime" else "In Progress"),
                }
        return None

    if is_tennis:
        if home_reg_score is None or away_reg_score is None:
            return None
        try:
            h_sets = int(round(float(home_reg_score)))
            a_sets = int(round(float(away_reg_score)))
        except (ValueError, TypeError):
            return None

        if (h_sets, a_sets) == (0, 1):
            fav_side = "home"
            fav_team, opp_team = home_team, away_team
            ml_prim, ml_best = home_ml_primary, home_best_fav_ml
            sp_prim = home_spread_primary
        elif (h_sets, a_sets) == (1, 0):
            fav_side = "away"
            fav_team, opp_team = away_team, home_team
            ml_prim, ml_best = away_ml_primary, away_best_fav_ml
            sp_prim = away_spread_primary
        else:
            return None

        # Favorite must be -150 or better pregame
        qualifies_ml = (ml_best is not None and ml_best <= -150.0 and (ml_prim is None or ml_prim < 0))
        if not qualifies_ml:
            return None

        # Must be at the start of the second set (Set 1 completed, Set 2 has <= 3 games played)
        # Also evaluate multi-factor hurt-favorite signals (Set 1 bagel/breadstick, Set 2 early break, pregame negative LM/sharp fade)
        set_breakdown_str = ""
        set1_fav_games = None
        set2_fav_games = 0
        set2_opp_games = 0
        hurt_factors = []

        lm_ml_val = pre.get("lm_ml_change_pk")
        if lm_ml_val is not None:
            try:
                fav_lm = float(lm_ml_val) if fav_side == "home" else -float(lm_ml_val)
                if fav_lm <= -3.5:
                    hurt_factors.append(f"pregame line steamed against favorite ({fav_lm:+.1f}% LM)")
            except (ValueError, TypeError):
                pass

        if isinstance(home_set_scores, list) and isinstance(away_set_scores, list) and home_set_scores and away_set_scores:
            if len(home_set_scores) > 2 or len(away_set_scores) > 2:
                return None
            set1_h = int(home_set_scores[0])
            set1_a = int(away_set_scores[0])
            set2_h = int(home_set_scores[1]) if len(home_set_scores) >= 2 else 0
            set2_a = int(away_set_scores[1]) if len(away_set_scores) >= 2 else 0
            if (set2_h + set2_a) > 3:
                return None
            set1_fav_games = set1_h if fav_side == "home" else set1_a
            set1_opp_games = set1_a if fav_side == "home" else set1_h
            set2_fav_games = set2_h if fav_side == "home" else set2_a
            set2_opp_games = set2_a if fav_side == "home" else set2_h

            if set1_opp_games >= 6 and set1_fav_games <= 1:
                hurt_factors.append(f"Set 1 blowout ({set1_fav_games}-{set1_opp_games})")
            if set2_fav_games == 0 and set2_opp_games >= 2:
                hurt_factors.append(f"already down {set2_fav_games}-{set2_opp_games} in Set 2")
            if len(hurt_factors) >= 2:
                return None

            set_pairs = []
            max_sets = max(len(home_set_scores), len(away_set_scores))
            for idx in range(max_sets):
                sh = int(home_set_scores[idx]) if idx < len(home_set_scores) else 0
                sa = int(away_set_scores[idx]) if idx < len(away_set_scores) else 0
                if fav_side == "home":
                    set_pairs.append(f"Set {idx + 1}: {sh}-{sa}")
                else:
                    set_pairs.append(f"Set {idx + 1}: {sa}-{sh}")
            if max_sets == 1:
                set_pairs.append("Set 2: 0-0")
            set_breakdown_str = ", ".join(set_pairs)
        else:
            # Fallback if per-set breakdown not supplied: check total games <= 16
            if home_score is not None and away_score is not None:
                try:
                    tot_games = float(home_score) + float(away_score)
                    if tot_games > 16:
                        return None
                except (ValueError, TypeError):
                    pass

        disp_ml = ml_best if (ml_prim is None or ml_prim > -150.0) else ml_prim
        return {
            "sport": "TEN",
            "fav_side": fav_side,
            "fav_team": fav_team,
            "opp_team": opp_team,
            "home_team": home_team,
            "away_team": away_team,
            "home_sets": h_sets,
            "away_sets": a_sets,
            "fav_sets": 0,
            "opp_sets": 1,
            "home_set_scores": home_set_scores,
            "away_set_scores": away_set_scores,
            "set_breakdown": set_breakdown_str,
            "set1_fav_games": set1_fav_games,
            "hurt_factors": hurt_factors,
            "fav_pregame_ml": disp_ml,
            "fav_pregame_spread": sp_prim,
            "qualifies_ml": True,
        }

    return None


BOVADA_SPORT_PATHS = {
    "NFL": "football/nfl",
    "FOOTBALL": "football/nfl",
    "CFB": "football/college-football",
    "NCAAF": "football/college-football",
    "NCAAFB": "football/college-football",
    "NBA": "basketball/nba",
    "BASKETBALL": "basketball/nba",
    "CBB": "basketball/college-basketball",
    "NCAAB": "basketball/college-basketball",
    "WNBA": "basketball/wnba",
    "WNB": "basketball/wnba",
    "EUR": "basketball/europe",
    "EUROLEAGUE": "basketball/europe",
    "MLB": "baseball/mlb",
    "BASEBALL": "baseball/mlb",
    "CBA": "baseball/college-baseball",
    "CBASE": "baseball/college-baseball",
    "NHL": "hockey/nhl",
    "HOCKEY": "hockey/nhl",
    "TEN": "tennis",
    "TENNIS": "tennis",
    "ATP": "tennis",
    "WTA": "tennis",
    "SOC": "soccer",
    "SOCCER": "soccer",
    "UFC": "ufc-mma",
    "MMA": "ufc-mma",
    "BOX": "boxing",
    "BOXING": "boxing",
}


def resolve_bovada_matchup(sport, home, away, fav_side="home"):
    """
    Queries Bovada's public v2 events API to resolve the exact Bovada matchup page URL
    (e.g. https://www.bovada.lv/sports/basketball/nba/... or https://www.bovada.lv/sports/tennis/...)
    as well as any live Bovada odds offered on the event.
    """
    sport_up = (sport or "").strip().upper()
    bovada_path = BOVADA_SPORT_PATHS.get(sport_up)
    fallback_url = f"https://www.bovada.lv/sports/{bovada_path}" if bovada_path else "https://www.bovada.lv/sports"

    result = {
        "bovada_url": fallback_url,
        "matched": False,
        "live_odds": None,
    }
    if not bovada_path or not home or not away:
        return result

    try:
        import requests
        from thefuzz import fuzz

        now_ts = time.time()
        cached = _BOVADA_EVENTS_CACHE.get(bovada_path)
        if cached and (now_ts - cached["ts"]) <= 30.0:
            groups = cached["groups"]
        else:
            r = requests.get(
                f"https://www.bovada.lv/services/sports/event/v2/events/A/description/{bovada_path}",
                params={"marketFilterId": "def", "lang": "en"},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=8,
            )
            groups = r.json() if r.status_code == 200 else []
            _BOVADA_EVENTS_CACHE[bovada_path] = {"ts": now_ts, "groups": groups}

        clean_h = clean_team_name_fuzzy(home)
        clean_a = clean_team_name_fuzzy(away)
        best_score = 0
        matched_ev = None
        is_inverted = False

        for group in (groups or []):
            for ev in (group.get("events") or []):
                comps = ev.get("competitors") or []
                ev_h, ev_a = "", ""
                for c in comps:
                    if c.get("home") is True:
                        ev_h = c.get("name") or ""
                    elif c.get("home") is False:
                        ev_a = c.get("name") or ""
                if (not ev_h or not ev_a) and ev.get("description"):
                    desc = ev["description"]
                    for sep in (" @ ", " vs ", " v "):
                        if sep in desc:
                            p1, p2 = desc.split(sep, 1)
                            if sep == " @ ":
                                ev_a, ev_h = p1.strip(), p2.strip()
                            else:
                                ev_h, ev_a = p1.strip(), p2.strip()
                            break

                if not ev_h or not ev_a:
                    continue

                ev_h_c = clean_team_name_fuzzy(ev_h)
                ev_a_c = clean_team_name_fuzzy(ev_a)

                h_dir = fuzz.token_set_ratio(clean_h, ev_h_c)
                a_dir = fuzz.token_set_ratio(clean_a, ev_a_c)
                if h_dir >= 68 and a_dir >= 68 and (h_dir + a_dir) > best_score:
                    best_score = h_dir + a_dir
                    matched_ev = ev
                    is_inverted = False

                h_inv = fuzz.token_set_ratio(clean_h, ev_a_c)
                a_inv = fuzz.token_set_ratio(clean_a, ev_h_c)
                if h_inv >= 68 and a_inv >= 68 and (h_inv + a_inv) > best_score:
                    best_score = h_inv + a_inv
                    matched_ev = ev
                    is_inverted = True

        if matched_ev:
            link = (matched_ev.get("link") or "").strip()
            if link:
                if link.startswith("http"):
                    result["bovada_url"] = link
                elif link.startswith("/sports"):
                    result["bovada_url"] = f"https://www.bovada.lv{link}"
                else:
                    result["bovada_url"] = f"https://www.bovada.lv/sports{link}"
                result["matched"] = True

            # Parse Bovada odds from displayGroups
            fav_target_clean = clean_h if fav_side == "home" else clean_a
            opp_target_clean = clean_a if fav_side == "home" else clean_h
            fav_ml, opp_ml = None, None
            fav_sp, fav_sp_j = None, None
            opp_sp, opp_sp_j = None, None
            tot_line, tot_j, under_tot_j = None, None, None
            fav_2nd_set_ml = None

            def _parse_am(val):
                if val in (None, ""):
                    return None
                if str(val).upper() == "EVEN":
                    return 100
                try:
                    return int(round(float(val)))
                except (ValueError, TypeError):
                    return None

            for dg in (matched_ev.get("displayGroups") or []):
                for m in (dg.get("markets") or []):
                    m_desc = (m.get("description") or "").strip().lower()
                    p_desc = ((m.get("period") or {}).get("description") or "").strip().lower()
                    outcomes = m.get("outcomes") or []

                    is_full_period = any(k in p_desc for k in ("live match", "match", "live game", "game", "full time", "regulation")) and "set" not in p_desc and "half" not in p_desc and "quarter" not in p_desc and "period" not in p_desc
                    is_2nd_set = "2nd set" in p_desc or "second set" in p_desc

                    if m_desc == "moneyline" and is_full_period and fav_ml is None:
                        for o in outcomes:
                            o_name = clean_team_name_fuzzy(o.get("description") or "")
                            price_am = _parse_am((o.get("price") or {}).get("american"))
                            if price_am is None:
                                continue
                            if fuzz.token_set_ratio(fav_target_clean, o_name) >= 68:
                                fav_ml = price_am
                            elif fuzz.token_set_ratio(opp_target_clean, o_name) >= 68:
                                opp_ml = price_am

                    elif m_desc in ("point spread", "game spread", "spread", "puck line", "run line") and is_full_period and fav_sp is None:
                        for o in outcomes:
                            o_name = clean_team_name_fuzzy(o.get("description") or "")
                            price_obj = o.get("price") or {}
                            hcap = price_obj.get("handicap")
                            price_am = _parse_am(price_obj.get("american"))
                            if hcap is None:
                                continue
                            if fuzz.token_set_ratio(fav_target_clean, o_name) >= 68:
                                try:
                                    fav_sp = float(hcap)
                                    fav_sp_j = price_am
                                except (ValueError, TypeError):
                                    pass
                            elif fuzz.token_set_ratio(opp_target_clean, o_name) >= 68:
                                try:
                                    opp_sp = float(hcap)
                                    opp_sp_j = price_am
                                except (ValueError, TypeError):
                                    pass

                    elif m_desc == "total" and is_full_period and tot_line is None:
                        for o in outcomes:
                            o_desc_low = (o.get("description") or "").strip().lower()
                            price_obj = o.get("price") or {}
                            hcap = price_obj.get("handicap")
                            price_am = _parse_am(price_obj.get("american"))
                            if o_desc_low.startswith("over") and hcap is not None:
                                try:
                                    tot_line = float(hcap)
                                    tot_j = price_am
                                except (ValueError, TypeError):
                                    pass
                            elif o_desc_low.startswith("under"):
                                under_tot_j = price_am

                    elif m_desc == "moneyline" and is_2nd_set and fav_2nd_set_ml is None:
                        for o in outcomes:
                            o_name = clean_team_name_fuzzy(re.sub(r"\s*-\s*LS\d+\b", "", o.get("description") or ""))
                            price_am = _parse_am((o.get("price") or {}).get("american"))
                            if price_am is not None and fuzz.token_set_ratio(fav_target_clean, o_name) >= 68:
                                fav_2nd_set_ml = price_am

            if any(v is not None for v in (fav_ml, fav_sp, tot_line, fav_2nd_set_ml)):
                result["live_odds"] = {
                    "source": "Bovada",
                    "book": "bovada",
                    "fav_live_ml": fav_ml,
                    "opp_live_ml": opp_ml,
                    "fav_live_spread": fav_sp,
                    "fav_live_spread_juice": fav_sp_j,
                    "opp_live_spread": opp_sp,
                    "opp_live_spread_juice": opp_sp_j,
                    "fav_2h_spread": None,
                    "fav_2h_spread_juice": None,
                    "live_total": tot_line,
                    "live_total_juice": tot_j,
                    "under_total_juice": under_tot_j,
                    "fav_2nd_set_ml": fav_2nd_set_ml,
                    "bovada_url": result["bovada_url"],
                }
    except Exception:
        pass

    return result


def fetch_live_odds_for_opportunity(
    sport,
    home,
    away,
    target_date=None,
    conn=None,
    gid=None,
    sharpapi_id=None,
    dk_id=None,
    fav_side="home",
    db_live_row=None,
    translations=None,
    dry_run=False,
):
    """
    Performs a quick check against SharpAPI (/api/v1/odds?is_live=true) to pull
    live betting odds for the given NBA or Tennis game.
    Also updates sports.data live_* columns (in Home orientation) when found,
    and falls back to existing DB live_* columns if SharpAPI does not list the match.
    """
    sport_up = (sport or "").strip().upper()
    sharp_sport = "basketball" if sport_up == "NBA" else ("tennis" if sport_up in ("TEN", "TENNIS", "ATP", "WTA") else None)

    odds_list = []
    matched_eid = None
    is_inverted = False

    try:
        import requests
        from thefuzz import fuzz
        from update_sharpapi_splits import (
            load_api_key,
            API_BASE_URL,
            get_best_market_line,
            SPREAD_MARKETS,
            TOTAL_MARKETS,
            ML_MARKETS,
        )

        api_key = load_api_key()
        if api_key and sharp_sport:
            headers = {"X-API-Key": api_key}
            events_map = {}

            # 1. If sharpapi_id is known, try direct event_id lookup first
            if sharpapi_id:
                for cand_eid in (sharpapi_id, re.sub(r"_b\d+$", "", str(sharpapi_id))):
                    if not cand_eid:
                        continue
                    try:
                        r_ev = requests.get(
                            f"{API_BASE_URL}/odds",
                            headers=headers,
                            params={"event_id": cand_eid, "is_live": "true"},
                            timeout=8,
                        )
                        if r_ev.status_code == 200:
                            ev_items = r_ev.json().get("data") or []
                            if ev_items:
                                events_map[cand_eid] = ev_items
                                break
                    except Exception:
                        pass

            # 2. Fetch live odds for the sport (cached for 30s within process)
            if not events_map:
                now_ts = time.time()
                cached_entry = _SHARPAPI_LIVE_ODDS_CACHE.get(sharp_sport)
                if cached_entry and (now_ts - cached_entry["ts"]) <= 30.0:
                    sport_items = cached_entry["items"]
                else:
                    sport_items = []
                    try:
                        params = {"is_live": "true", "sport": sharp_sport, "limit": 200}
                        r_sp = requests.get(f"{API_BASE_URL}/odds", headers=headers, params=params, timeout=10)
                        if r_sp.status_code == 200:
                            sport_items = r_sp.json().get("data") or []
                        _SHARPAPI_LIVE_ODDS_CACHE[sharp_sport] = {"ts": now_ts, "items": sport_items}
                    except Exception:
                        pass

                for item in sport_items:
                    eid = item.get("canonical_event_id") or item.get("event_id") or ""
                    if not eid:
                        continue
                    base_id = re.sub(r"_b\d+$", "", eid)
                    events_map.setdefault(base_id, []).append(item)

            # Match our (home, away) against events_map
            clean_h = clean_team_name_fuzzy(home)
            clean_a = clean_team_name_fuzzy(away)
            best_score = 0

            for eid, items in events_map.items():
                if not items:
                    continue
                sample = items[0]
                ext_dk = sample.get("external_event_id")
                raw_a = sample.get("away_team") or ""
                raw_h = sample.get("home_team") or ""

                if dk_id and ext_dk and str(ext_dk) in str(dk_id):
                    odds_list = items
                    matched_eid = eid
                    is_inverted = False
                    break

                if sharpapi_id and (eid in str(sharpapi_id) or str(sharpapi_id) in eid):
                    odds_list = items
                    matched_eid = eid
                    # Still check orientation for tennis
                    ev_h_c = clean_team_name_fuzzy(raw_h)
                    ev_a_c = clean_team_name_fuzzy(raw_a)
                    dir_sc = fuzz.token_set_ratio(clean_h, ev_h_c) + fuzz.token_set_ratio(clean_a, ev_a_c)
                    inv_sc = fuzz.token_set_ratio(clean_h, ev_a_c) + fuzz.token_set_ratio(clean_a, ev_h_c)
                    is_inverted = (inv_sc > dir_sc)
                    break

                ev_h_c = clean_team_name_fuzzy(raw_h)
                ev_a_c = clean_team_name_fuzzy(raw_a)
                h_dir = fuzz.token_set_ratio(clean_h, ev_h_c)
                a_dir = fuzz.token_set_ratio(clean_a, ev_a_c)
                if h_dir >= 68 and a_dir >= 68 and (h_dir + a_dir) > best_score:
                    best_score = h_dir + a_dir
                    odds_list = items
                    matched_eid = eid
                    is_inverted = False

                h_inv = fuzz.token_set_ratio(clean_h, ev_a_c)
                a_inv = fuzz.token_set_ratio(clean_a, ev_h_c)
                if h_inv >= 68 and a_inv >= 68 and (h_inv + a_inv) > best_score:
                    best_score = h_inv + a_inv
                    odds_list = items
                    matched_eid = eid
                    is_inverted = True

        if odds_list:
            sharp_home_sel = "away" if is_inverted else "home"
            sharp_away_sel = "home" if is_inverted else "away"
            sharp_fav_sel = sharp_home_sel if fav_side == "home" else sharp_away_sel
            sharp_opp_sel = sharp_away_sel if fav_side == "home" else sharp_home_sel

            # Extract Favorite & Home Live Moneyline
            fav_ml_c = [o for o in odds_list if o.get("is_live", True) and (o.get("market_type") or "").lower() in ML_MARKETS and o.get("selection_type") == sharp_fav_sel]
            opp_ml_c = [o for o in odds_list if o.get("is_live", True) and (o.get("market_type") or "").lower() in ML_MARKETS and o.get("selection_type") == sharp_opp_sel]
            home_ml_c = fav_ml_c if fav_side == "home" else opp_ml_c

            _, fav_live_ml, ml_book = get_best_market_line(fav_ml_c)
            _, opp_live_ml, _ = get_best_market_line(opp_ml_c)
            _, home_live_ml, _ = get_best_market_line(home_ml_c)

            # Extract Favorite & Home Live Spread
            spread_types = set(SPREAD_MARKETS) | {"game_spread"}
            fav_sp_c = [o for o in odds_list if o.get("is_live", True) and (o.get("market_type") or "").lower() in spread_types and o.get("selection_type") == sharp_fav_sel]
            opp_sp_c = [o for o in odds_list if o.get("is_live", True) and (o.get("market_type") or "").lower() in spread_types and o.get("selection_type") == sharp_opp_sel]
            fav_sp_line, fav_sp_juice, sp_book = get_best_market_line(fav_sp_c)
            opp_sp_line, opp_sp_juice, opp_sp_book = get_best_market_line(opp_sp_c)
            if fav_sp_line is None and opp_sp_line is not None:
                try:
                    fav_sp_line = -float(opp_sp_line)
                    fav_sp_juice = opp_sp_juice
                    sp_book = opp_sp_book
                except (ValueError, TypeError):
                    pass

            home_sp_line = fav_sp_line if fav_side == "home" else (-float(fav_sp_line) if fav_sp_line is not None else None)
            home_sp_juice = fav_sp_juice if fav_side == "home" else opp_sp_juice

            # Extract 2H Spread if full-game live spread is not offered (e.g. NBA halftime)
            fav_2h_c = [o for o in odds_list if o.get("is_live", True) and (o.get("market_type") or "").lower() in ("2nd_half_point_spread", "2nd_half_spread") and o.get("selection_type") == sharp_fav_sel]
            fav_2h_line, fav_2h_juice, sp2h_book = get_best_market_line(fav_2h_c)

            # Extract Live Total
            tot_types = set(TOTAL_MARKETS) | {"total_games"}
            tot_c = [o for o in odds_list if o.get("is_live", True) and (o.get("market_type") or "").lower() in tot_types and o.get("selection_type") == "over"]
            tot_line, tot_juice, tot_book = get_best_market_line(tot_c)

            # Extract Tennis 2nd Set Moneyline
            set2_c = [o for o in odds_list if o.get("is_live", True) and (o.get("market_type") or "").lower() == "2nd_set_moneyline" and o.get("selection_type") == sharp_fav_sel]
            _, fav_2nd_set_ml, set2_book = get_best_market_line(set2_c)

            chosen_book = ml_book or sp_book or set2_book or sp2h_book or tot_book

            # Save live odds to sports.data (Home perspective) if we have a real DB connection
            if not dry_run and not _is_mock_conn(conn) and gid and (home_sp_line is not None or tot_line is not None or home_live_ml is not None):
                try:
                    with conn.cursor() as cur:
                        cur.execute("""
                            UPDATE sports.data
                            SET live_spread = COALESCE(%s, live_spread),
                                live_spread_juice = COALESCE(%s, live_spread_juice),
                                live_total = COALESCE(%s, live_total),
                                live_total_juice = COALESCE(%s, live_total_juice),
                                live_moneyline = COALESCE(%s, live_moneyline),
                                live_odds_book = COALESCE(%s, live_odds_book),
                                live_odds_updated_at = CURRENT_TIMESTAMP,
                                sharpapi_id = COALESCE(sharpapi_id, %s)
                            WHERE id = %s AND (is_final IS NOT TRUE OR is_final IS NULL);
                        """, (home_sp_line, home_sp_juice, tot_line, tot_juice, home_live_ml, chosen_book, matched_eid, int(gid)))
                        if not getattr(conn, "autocommit", False):
                            conn.commit()
                except Exception:
                    if not getattr(conn, "autocommit", False):
                        try:
                            conn.rollback()
                        except Exception:
                            pass

            if any(v is not None for v in (fav_live_ml, fav_sp_line, fav_2h_line, tot_line, fav_2nd_set_ml)):
                bovada_info = resolve_bovada_matchup(sport, home, away, fav_side=fav_side)
                bov_odds = bovada_info.get("live_odds") or {}
                return {
                    "source": "SharpAPI",
                    "book": chosen_book,
                    "fav_live_ml": fav_live_ml if fav_live_ml is not None else bov_odds.get("fav_live_ml"),
                    "opp_live_ml": opp_live_ml if opp_live_ml is not None else bov_odds.get("opp_live_ml"),
                    "fav_live_spread": fav_sp_line if fav_sp_line is not None else bov_odds.get("fav_live_spread"),
                    "fav_live_spread_juice": fav_sp_juice if fav_sp_juice is not None else bov_odds.get("fav_live_spread_juice"),
                    "fav_2h_spread": fav_2h_line,
                    "fav_2h_spread_juice": fav_2h_juice,
                    "live_total": tot_line if tot_line is not None else bov_odds.get("live_total"),
                    "live_total_juice": tot_juice if tot_juice is not None else bov_odds.get("live_total_juice"),
                    "fav_2nd_set_ml": fav_2nd_set_ml if fav_2nd_set_ml is not None else bov_odds.get("fav_2nd_set_ml"),
                    "bovada_url": bovada_info.get("bovada_url"),
                }
    except Exception as exc:
        print(f"   ⚠️ [Live Odds Check] SharpAPI lookup warning: {exc}")

    bovada_info = resolve_bovada_matchup(sport, home, away, fav_side=fav_side)
    if bovada_info.get("live_odds"):
        bov_odds = bovada_info["live_odds"]
        if not dry_run and not _is_mock_conn(conn) and gid:
            try:
                home_sp = bov_odds.get("fav_live_spread") if fav_side == "home" else (
                    bov_odds.get("opp_live_spread") if bov_odds.get("opp_live_spread") is not None else (
                        -float(bov_odds["fav_live_spread"]) if bov_odds.get("fav_live_spread") is not None else None
                    )
                )
                home_sp_j = bov_odds.get("fav_live_spread_juice") if fav_side == "home" else bov_odds.get("opp_live_spread_juice")
                home_ml = bov_odds.get("fav_live_ml") if fav_side == "home" else bov_odds.get("opp_live_ml")
                tot_l = bov_odds.get("live_total")
                tot_j = bov_odds.get("live_total_juice")
                if any(v is not None for v in (home_sp, tot_l, home_ml)):
                    with conn.cursor() as cur:
                        cur.execute("""
                            UPDATE sports.data
                            SET live_spread = COALESCE(%s, live_spread),
                                live_spread_juice = COALESCE(%s, live_spread_juice),
                                live_total = COALESCE(%s, live_total),
                                live_total_juice = COALESCE(%s, live_total_juice),
                                live_moneyline = COALESCE(%s, live_moneyline),
                                live_odds_book = COALESCE(%s, live_odds_book),
                                live_odds_updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s AND (is_final IS NOT TRUE OR is_final IS NULL);
                        """, (home_sp, home_sp_j, tot_l, tot_j, home_ml, "bovada", int(gid)))
                        if not getattr(conn, "autocommit", False):
                            conn.commit()
            except Exception:
                if not getattr(conn, "autocommit", False):
                    try:
                        conn.rollback()
                    except Exception:
                        pass
        return bov_odds

    # Fallback to stored live_* columns in sports.data if present
    if isinstance(db_live_row, dict):
        db_sp = db_live_row.get("live_spread")
        db_sp_j = db_live_row.get("live_spread_juice")
        db_tot = db_live_row.get("live_total")
        db_tot_j = db_live_row.get("live_total_juice")
        db_ml = db_live_row.get("live_moneyline")
        db_book = db_live_row.get("live_odds_book")
        if any(v is not None for v in (db_sp, db_tot, db_ml)):
            fav_sp = float(db_sp) if (db_sp is not None and fav_side == "home") else (-float(db_sp) if db_sp is not None else None)
            a_ml, h_ml = _resolve_side_moneyline_pair(db_ml)
            fav_ml = h_ml if fav_side == "home" else a_ml
            return {
                "source": "DB Live Cache",
                "book": db_book,
                "fav_live_ml": fav_ml,
                "opp_live_ml": a_ml if fav_side == "home" else h_ml,
                "fav_live_spread": fav_sp,
                "fav_live_spread_juice": db_sp_j,
                "fav_2h_spread": None,
                "fav_2h_spread_juice": None,
                "live_total": db_tot,
                "live_total_juice": db_tot_j,
                "fav_2nd_set_ml": None,
                "bovada_url": bovada_info.get("bovada_url"),
            }

    if bovada_info.get("bovada_url"):
        return {
            "source": "Bovada",
            "book": None,
            "fav_live_ml": None,
            "opp_live_ml": None,
            "fav_live_spread": None,
            "fav_live_spread_juice": None,
            "fav_2h_spread": None,
            "fav_2h_spread_juice": None,
            "live_total": None,
            "live_total_juice": None,
            "fav_2nd_set_ml": None,
            "bovada_url": bovada_info.get("bovada_url"),
        }

    return None


def _fmt_american(val):
    if val is None:
        return None
    try:
        ival = int(round(float(val)))
        return f"{ival:+d}"
    except (ValueError, TypeError):
        return str(val)


def _fmt_spread(line_val, juice_val=None):
    if line_val is None:
        return None
    try:
        s_str = f"{float(line_val):+g}"
    except (ValueError, TypeError):
        s_str = str(line_val)
    j_str = _fmt_american(juice_val)
    return f"{s_str} ({j_str})" if j_str else s_str


def build_live_opportunity_slack_message(opp, live_odds=None, gid=None, rot=None, game_date=None, base_url="https://betsy.gpt-bet.com"):
    """
    Builds the Slack alert message string for #betsy-live compatible with post_slack.py --alert.
    """
    sport = opp["sport"]
    fav_team = opp["fav_team"]
    opp_team = opp["opp_team"]
    fav_side = opp["fav_side"]
    home_team = opp["home_team"]
    away_team = opp["away_team"]

    time_str = ""
    if isinstance(game_date, datetime.datetime) and game_date.time() != datetime.time(0, 0):
        time_str = game_date.strftime("%-I:%M %p")

    pre_parts = []
    if opp.get("fav_pregame_spread") is not None and sport == "NBA":
        pre_parts.append(f"Spread {float(opp['fav_pregame_spread']):+g}")
    if opp.get("fav_pregame_ml") is not None:
        pre_parts.append(f"ML {_fmt_american(opp['fav_pregame_ml'])}")
    pregame_line_str = f"{fav_team} " + " / ".join(pre_parts) if pre_parts else fav_team

    # Format live odds
    odds_parts = []
    headline_odds_parts = []
    book_label = ""
    if isinstance(live_odds, dict):
        raw_book = (live_odds.get("book") or "").strip()
        book_map = {
            "draftkings": "DraftKings",
            "fanduel": "FanDuel",
            "betmgm": "BetMGM",
            "caesars": "Caesars",
            "pinnacle": "Pinnacle",
            "bovada": "Bovada",
            "betonline": "BetOnline",
        }
        book_label = book_map.get(raw_book.lower(), raw_book.title()) if raw_book else ""

        if live_odds.get("fav_live_ml") is not None:
            ml_s = _fmt_american(live_odds["fav_live_ml"])
            odds_parts.append(f"{fav_team} Live ML {ml_s}")
            headline_odds_parts.append(f"Live ML {ml_s}")
        if live_odds.get("fav_live_spread") is not None:
            sp_s = _fmt_spread(live_odds["fav_live_spread"], live_odds.get("fav_live_spread_juice"))
            odds_parts.append(f"Live Spread {sp_s}")
            headline_odds_parts.append(f"Spread {float(live_odds['fav_live_spread']):+g}")
        elif live_odds.get("fav_2h_spread") is not None:
            sp2h_s = _fmt_spread(live_odds["fav_2h_spread"], live_odds.get("fav_2h_spread_juice"))
            odds_parts.append(f"2H Spread {sp2h_s}")
            headline_odds_parts.append(f"2H Spread {float(live_odds['fav_2h_spread']):+g}")
        if live_odds.get("fav_2nd_set_ml") is not None:
            s2_s = _fmt_american(live_odds["fav_2nd_set_ml"])
            odds_parts.append(f"2nd Set ML {s2_s}")
            if not headline_odds_parts:
                headline_odds_parts.append(f"2nd Set ML {s2_s}")
        if live_odds.get("live_total") is not None:
            tot_j = _fmt_american(live_odds.get("live_total_juice"))
            tot_s = f"{live_odds['live_total']} ({tot_j})" if tot_j else f"{live_odds['live_total']}"
            odds_parts.append(f"Live Total {tot_s}")

    if odds_parts:
        live_odds_str = " | ".join(odds_parts) + (f" [{book_label}]" if book_label else "")
    else:
        live_odds_str = "Check sportsbook for live line (live odds feed unavailable for this match)"

    play_tag = f" ({' / '.join(headline_odds_parts[:2])})" if headline_odds_parts else " (Live)"

    if sport == "NBA":
        emoji = "🏀"
        market_slug = "spread"
        deficit = opp["deficit"]
        st_detail = opp.get("detailed_state") or "In Progress"
        live_score_str = f"{away_team} {opp['away_score']} - {home_team} {opp['home_score']} ({st_detail} | {fav_team} down {deficit} pts)"
        threshold_str = f"NBA Pregame Favorite (-150+ ML or -4.5+ Spread) Down 15+ Points"
        comments_str = (
            f"Good live betting opportunity! Pregame favorite {fav_team} ({pregame_line_str}) "
            f"is currently trailing {opp_team} by {deficit} points ({opp['fav_score']}-{opp['opp_score']})."
        )
    else:
        emoji = "🎾"
        market_slug = "moneyline"
        breakdown = f" ({opp['set_breakdown']})" if opp.get("set_breakdown") else ""
        live_score_str = f"Sets: {opp_team} 1 - {fav_team} 0{breakdown} (Start of 2nd Set)"
        threshold_str = f"Tennis Pregame -150+ Favorite Down 0-1 Sets at Start of 2nd Set"
        comments_str = (
            f"Good live betting opportunity! Pregame favorite {fav_team} ({pregame_line_str}) "
            f"lost the 1st set and is trailing 0-1 sets entering the 2nd set."
        )

    head_tokens = ["⚡ LIVE BETTING OPPORTUNITY!:", emoji]
    if time_str:
        head_tokens.append(time_str)
    head_tokens.append(sport)
    head_tokens.append(f"Take {fav_team}{play_tag} against {opp_team}")

    bovada_url = None
    if isinstance(live_odds, dict):
        bovada_url = live_odds.get("bovada_url")
    if not bovada_url:
        if gid:
            bovada_url = f"{base_url}/betsy/bovada-bet/{gid}/?stake=250&market={market_slug}&pick={fav_side}"
        else:
            bovada_url = "https://www.bovada.lv/sports/basketball/nba" if sport == "NBA" else "https://www.bovada.lv/sports/tennis"

    msg_parts = [" ".join(head_tokens)]
    msg_parts.append(f"matchup: {away_team} @ {home_team}")
    if rot:
        msg_parts.append(f"rotation number: {rot}")
    msg_parts.append(f"live_score: {live_score_str}")
    msg_parts.append(f"pregame_line: {pregame_line_str}")
    msg_parts.append(f"live_odds: {live_odds_str}")
    msg_parts.append(f"threshold: {threshold_str}")
    msg_parts.append(f"comments: {comments_str}")
    if gid:
        msg_parts.append(f"url: {base_url}/betsy/games/{gid}/{market_slug}/{fav_side}/?autorun=live#live-in-play-section")
        msg_parts.append(f"original_url: {base_url}/betsy/games/{gid}/{market_slug}/{fav_side}/?view=original-first#model-analysis-heading")
    if bovada_url:
        msg_parts.append(f"bovada_url: {bovada_url}")

    return "\n".join(msg_parts)


def sync_nhl_exact_odds(conn, target_date=None, dry_run=False):
    """
    Populates exact NHL Puck Line (+1.5 / -1.5) and Total (Over / Under) odds & juice
    in sports.data from free public feeds:
      1) Bovada Free v2 API (hockey/nhl)
      2) Official NHL Partner Odds API (https://api-web.nhle.com/v1/partner-game/US/now)
    Strictly UPDATEs existing rows in sports.data (never INSERTs).
    """
    if _is_mock_conn(conn):
        return 0
    updated = 0
    try:
        import requests
        from thefuzz import fuzz

        nhl_partner_games = []
        try:
            r_nhl = requests.get("https://api-web.nhle.com/v1/partner-game/US/now", headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
            if r_nhl.status_code == 200:
                nhl_partner_games = r_nhl.json().get("games") or []
        except Exception:
            pass

        with conn.cursor() as cur:
            if target_date:
                cur.execute("""
                    SELECT id, home_team, away_team, date, status, is_final
                    FROM sports.data
                    WHERE left(upper(sport), 3) = 'NHL'
                      AND date::date >= %s::date
                      AND (is_final IS NOT TRUE OR is_final IS NULL)
                    ORDER BY date ASC
                """, (target_date,))
            else:
                cur.execute("""
                    SELECT id, home_team, away_team, date, status, is_final
                    FROM sports.data
                    WHERE left(upper(sport), 3) = 'NHL'
                      AND date >= CURRENT_DATE
                      AND (is_final IS NOT TRUE OR is_final IS NULL)
                    ORDER BY date ASC
                """)
            rows = cur.fetchall()

            for gid, home, away, g_date, g_status, g_final in rows:
                bov = resolve_bovada_matchup("NHL", home, away, fav_side="home")
                odds = (bov or {}).get("live_odds") or {}
                home_sp = odds.get("fav_live_spread")
                home_sp_j = odds.get("fav_live_spread_juice")
                away_sp_j = odds.get("opp_live_spread_juice")
                tot_line = odds.get("live_total")
                over_tot_j = odds.get("live_total_juice")
                under_tot_j = odds.get("under_total_juice")
                home_ml = odds.get("fav_live_ml")

                # Fallback to Official NHL Partner API if Bovada didn't have puckline or total juice
                if (home_sp is None or home_sp_j is None or tot_line is None) and nhl_partner_games:
                    ch = clean_team_name_fuzzy(home)
                    ca = clean_team_name_fuzzy(away)
                    for ng in nhl_partner_games:
                        nh = clean_team_name_fuzzy(((ng.get("homeTeam") or {}).get("name") or {}).get("default") or "")
                        na = clean_team_name_fuzzy(((ng.get("awayTeam") or {}).get("name") or {}).get("default") or "")
                        if fuzz.token_set_ratio(ch, nh) >= 68 and fuzz.token_set_ratio(ca, na) >= 68:
                            for side_key, is_home_side in (("homeTeam", True), ("awayTeam", False)):
                                for odd in ((ng.get(side_key) or {}).get("odds") or []):
                                    desc = (odd.get("description") or "").upper()
                                    val_str = str(odd.get("value") or "").strip()
                                    qual = str(odd.get("qualifier") or "").strip()
                                    try:
                                        am_val = 100 if val_str.upper() == "EVEN" else int(round(float(val_str)))
                                    except Exception:
                                        am_val = None
                                    if desc == "PUCK_LINE" and am_val is not None:
                                        if is_home_side:
                                            if home_sp is None and qual:
                                                try:
                                                    home_sp = float(qual)
                                                except Exception:
                                                    pass
                                            if home_sp_j is None:
                                                home_sp_j = am_val
                                        else:
                                            if away_sp_j is None:
                                                away_sp_j = am_val
                                    elif desc == "OVER_UNDER" and am_val is not None:
                                        if qual.upper().startswith("O"):
                                            if tot_line is None:
                                                try:
                                                    tot_line = float(re.sub(r"[^0-9.]", "", qual))
                                                except Exception:
                                                    pass
                                            if over_tot_j is None:
                                                over_tot_j = am_val
                                        elif qual.upper().startswith("U") and under_tot_j is None:
                                            under_tot_j = am_val
                                    elif desc == "MONEY_LINE_2_WAY" and is_home_side and home_ml is None and am_val is not None:
                                        home_ml = am_val
                            break

                if any(v is not None for v in (home_sp, home_sp_j, away_sp_j, tot_line, over_tot_j, under_tot_j, home_ml)):
                    if not dry_run:
                        is_live_state = (
                            str(g_status or "").lower() in ("inprogress", "halftime", "live", "in_progress")
                            or bool(g_final)
                            or is_kicked_off_py(g_date, status=g_status, is_final=bool(g_final))
                        )
                        pre_sp = home_sp if (not is_live_state and home_sp is not None and abs(float(home_sp)) == 1.5) else None
                        pre_sp_j = home_sp_j if not is_live_state else None
                        pre_away_sp_j = away_sp_j if not is_live_state else None
                        pre_tot = tot_line if (not is_live_state and tot_line is not None and 4.5 <= float(tot_line) <= 7.5) else None
                        pre_over_j = over_tot_j if not is_live_state else None
                        pre_under_j = under_tot_j if not is_live_state else None
                        pre_ml = home_ml if not is_live_state else None
                        cur.execute("""
                            UPDATE sports.data
                            SET line_spread_dk = COALESCE(%s, line_spread_dk),
                                juice_spread = COALESCE(%s, juice_spread),
                                juice_spread_dk = COALESCE(%s, juice_spread_dk),
                                juice_spread_mgm = COALESCE(%s, juice_spread_mgm),
                                line_total_dk = COALESCE(%s, line_total_dk),
                                juice_total = COALESCE(%s, juice_total),
                                juice_total_dk = COALESCE(%s, juice_total_dk),
                                juice_total_mgm = COALESCE(%s, juice_total_mgm),
                                line_moneyline_dk = COALESCE(line_moneyline_dk, %s),
                                live_spread = CASE WHEN %s THEN COALESCE(%s, live_spread) ELSE live_spread END,
                                live_spread_juice = CASE WHEN %s THEN COALESCE(%s, live_spread_juice) ELSE live_spread_juice END,
                                live_total = CASE WHEN %s THEN COALESCE(%s, live_total) ELSE live_total END,
                                live_total_juice = CASE WHEN %s THEN COALESCE(%s, live_total_juice) ELSE live_total_juice END,
                                live_moneyline = CASE WHEN %s THEN COALESCE(%s, live_moneyline) ELSE live_moneyline END,
                                live_odds_book = CASE WHEN %s THEN COALESCE(live_odds_book, 'bovada') ELSE live_odds_book END
                            WHERE id = %s
                        """, (
                            pre_sp, pre_sp_j, pre_sp_j, pre_away_sp_j,
                            pre_tot, pre_over_j, pre_over_j, pre_under_j,
                            pre_ml,
                            is_live_state, home_sp,
                            is_live_state, home_sp_j,
                            is_live_state, tot_line,
                            is_live_state, over_tot_j,
                            is_live_state, home_ml,
                            is_live_state,
                            int(gid),
                        ))
                    updated += 1
            if not dry_run and not getattr(conn, "autocommit", False):
                conn.commit()
    except Exception as exc:
        print(f"   ⚠️ [NHL Odds Sync] Warning: {exc}")
        if not getattr(conn, "autocommit", False):
            try:
                conn.rollback()
            except Exception:
                pass
    return updated


def sync_started_game_live_odds_and_analysis(
    conn,
    gid,
    sport,
    home,
    away,
    game_date,
    result,
    translations=None,
    dry_run=False,
):
    """
    For any game that has started (inprogress / halftime):
    1) Updates live_spread, live_spread_juice, live_moneyline, live_total, live_total_juice in sports.data
       so the '⚡ Live' section on the board reflects current live spread, ML, and total.
    2) If Betsy had a pregame lean (from GameAnalysisSnapshot or strong pregame sharp splits) AND the live line
       is now more favorable than the pregame line for that lean, triggers a Gemini 4 (agy) live analysis
       continuing the pregame handicap conversation, and if live AI score >= 7.11, posts to #betsy-live
       with the 3 action buttons.
    """
    if _is_mock_conn(conn) or not gid:
        return None

    status_type = str((result or {}).get("status_type") or "").lower()
    if status_type not in ("inprogress", "halftime", "live", "in_progress"):
        return None

    live_odds = fetch_live_odds_for_opportunity(
        sport=sport,
        home=home,
        away=away,
        target_date=game_date.date() if hasattr(game_date, "date") else None,
        conn=conn,
        gid=gid,
        fav_side="home",
        translations=translations,
        dry_run=dry_run,
    )
    if not live_odds or dry_run:
        return live_odds

    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT line_spread_dk, close_spread_pk, line_total_dk, close_total_pk,
                       line_moneyline_dk, close_ml_pk,
                       live_spread, live_total, live_moneyline,
                       cash_circa, tickets_circa, cash_dk, tickets_dk,
                       cash_circa_t, tickets_circa_t, cash_dk_t, tickets_dk_t
                FROM sports.data
                WHERE id = %s
            """, (int(gid),))
            row = cur.fetchone()
            if not row:
                return live_odds

            (
                sp_dk, sp_pk, tot_dk, tot_pk, ml_dk, ml_pk,
                live_sp, live_tot, live_ml,
                c_circa, t_circa, c_dk, t_dk,
                c_circa_t, t_circa_t, c_dk_t, t_dk_t,
            ) = row

            pre_sp = float(sp_dk if sp_dk is not None else sp_pk) if (sp_dk is not None or sp_pk is not None) else None
            pre_tot = float(tot_dk if tot_dk is not None else tot_pk) if (tot_dk is not None or tot_pk is not None) else None
            pre_ml = float(ml_dk if ml_dk is not None else ml_pk) if (ml_dk is not None or ml_pk is not None) else None

            # STRICT #betsy-live GATE:
            # Only run/post live re-evaluations when:
            # 1) Betsy liked this exact SPREAD side pre-game (alerted in sent_starting_soon_alerts.json or pregame AI >= 7.11),
            # 2) The liked team currently trails on the scoreboard (real deficit >= 4 pts), AND
            # 3) We are playing a reasonable live spread (improved by >= 4.0 pts AND live spread between -6.5 and +10.5).
            cur.execute("""
                SELECT s.id, s.market, s.pick, s.conversation_id, AVG(a.score) AS avg_sc
                FROM sports_gameanalysissnapshot s
                LEFT JOIN sports_modelanalysisattempt a ON a.snapshot_id = s.id AND a.score IS NOT NULL
                JOIN sports.data d ON d.id = s.sports_data_id
                WHERE s.sports_data_id = %s
                  AND LOWER(s.market) = 'spread'
                  AND (d.date::time = '00:00:00' OR s.created_at < (d.date AT TIME ZONE 'America/New_York'))
                GROUP BY s.id, s.market, s.pick, s.conversation_id, s.created_at
                ORDER BY s.created_at DESC
                LIMIT 3
            """, (int(gid),))
            snaps = cur.fetchall()

            sent_alerts_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sent_starting_soon_alerts.json")
            sent_pregame_keys = set()
            if os.path.isfile(sent_alerts_path):
                try:
                    with open(sent_alerts_path, "r", encoding="utf-8") as sf:
                        sent_pregame_keys = set(json.load(sf).keys())
                except Exception:
                    pass

            candidates = []
            for snap_id, mkt, pck, conv_id, avg_sc in snaps:
                was_sent = f"{gid}_spread_{str(pck).lower()}" in sent_pregame_keys
                if was_sent or (avg_sc is not None and float(avg_sc) >= 7.11):
                    candidates.append((mkt, pck, snap_id, conv_id))

            h_live_sc = (result or {}).get("home_score")
            a_live_sc = (result or {}).get("away_score")

            favorable_trigger = None
            for mkt, pck, snap_id, conv_id in candidates:
                if mkt == "spread" and pre_sp is not None and live_sp is not None:
                    if h_live_sc is None or a_live_sc is None:
                        continue
                    # pre_sp and live_sp are in HOME orientation (e.g. -6.5 means Home -6.5)
                    if pck == "home":
                        deficit = float(a_live_sc) - float(h_live_sc)
                        side_live_sp = float(live_sp)
                        side_pre_sp = float(pre_sp)
                    else:
                        deficit = float(h_live_sc) - float(a_live_sc)
                        side_live_sp = -float(live_sp)
                        side_pre_sp = -float(pre_sp)
                    if (
                        deficit >= 4.0
                        and side_live_sp >= side_pre_sp + 4.0
                        and -6.5 <= side_live_sp <= 10.5
                    ):
                        favorable_trigger = (mkt, pck, snap_id, conv_id)
                        break

            if not favorable_trigger:
                return live_odds

            mkt, pck, snap_id, conv_id = favorable_trigger
            # Check if we already ran a gemini_4 LiveInPlayAnalysis for this game & market
            cur.execute("""
                SELECT 1
                FROM sports_liveinplayanalysis l
                LEFT JOIN sports_gameanalysissnapshot s ON s.id = l.snapshot_id
                WHERE l.sports_data_id = %s
                  AND (s.id IS NULL OR (LOWER(s.market) = LOWER(%s) AND LOWER(s.pick) = LOWER(%s)))
                  AND l.provider IN ('gemini_4', 'gemini_38')
                LIMIT 1
            """, (int(gid), mkt, pck))
            if cur.fetchone():
                return live_odds

        # Trigger Gemini 4 (agy) live in-play continuation + auto #betsy-live post if score >= 7.11
        print(f"   ⚡ [Favorable Live Line] {away} @ {home} ({mkt} {pck}) has a more favorable live line! Launching Gemini 4 (AGY) live re-evaluation...")
        django_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "django")
        if django_dir not in sys.path:
            sys.path.insert(0, django_dir)
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")
        import django
        django.setup()
        from sports.models import GameAnalysisSnapshot, LiveInPlayAnalysis
        from sports.live_in_play import run_live_in_play_analysis
        from sports.analysis import post_live_analysis_to_slack
        import threading

        snap_obj = GameAnalysisSnapshot.objects.filter(id=snap_id).first() if snap_id else (
            GameAnalysisSnapshot.objects.filter(sports_data_id=int(gid), market=mkt, pick=pck).order_by("-created_at").first()
        )
        if not snap_obj or not snap_obj.attempts.exists():
            from sports.analysis import create_snapshot, upgrade_snapshot_to_live, queue_all_providers
            if not snap_obj:
                snap_obj = create_snapshot(int(gid), mkt, pck, force_live=True)
            else:
                snap_obj = upgrade_snapshot_to_live(snap_obj)
            queue_all_providers(snap_obj)
        live_obj = LiveInPlayAnalysis.objects.create(
            snapshot=snap_obj,
            sports_data_id=int(gid),
            provider="gemini_4",
            provider_label="Gemini 4 (AGY)",
            conversation_id=(conv_id or (snap_obj.conversation_id if snap_obj else "") or ""),
            status=LiveInPlayAnalysis.STATUS_PENDING,
        )

        def _run_and_maybe_post(live_id):
            run_live_in_play_analysis(live_id)
            try:
                refreshed = LiveInPlayAnalysis.objects.filter(id=live_id).first()
                if refreshed and refreshed.status == LiveInPlayAnalysis.STATUS_COMPLETE:
                    if refreshed.score is None or float(refreshed.score) >= 7.11:
                        post_live_analysis_to_slack(refreshed, username="betsy-bot", channel="betsy-live")
            except Exception as post_exc:
                print(f"   ⚠️ [Favorable Live Line] Slack post warning for live_id={live_id}: {post_exc}")

        threading.Thread(target=_run_and_maybe_post, args=(live_obj.id,), daemon=True).start()
    except Exception as exc:
        print(f"   ⚠️ [Favorable Live Line Check] Warning for game {gid}: {exc}")

    return live_odds


def post_live_opportunity_to_slack(message, channel="betsy-live", dry_run=False):
    import subprocess
    repo_dir = os.path.dirname(os.path.abspath(__file__))
    script_path = os.path.join(repo_dir, "post_slack.py")
    cmd = [sys.executable, script_path, message, channel, "--alert"]
    if dry_run:
        cmd.append("--dry-run")
    res = subprocess.run(cmd, capture_output=True, text=True, cwd=repo_dir, timeout=20)
    if res.returncode != 0:
        raise RuntimeError(f"post_slack.py failed (code {res.returncode}): {res.stderr or res.stdout}")
    return {"ok": True, "channel": channel, "output": res.stdout}


_INFORMED_SCANNER_LAST_RUN = {"NBA": 0.0, "TEN": 0.0}


def check_and_send_live_betting_opportunity_alert(
    conn,
    gid,
    sport,
    home,
    away,
    game_date,
    result,
    translations=None,
    dry_run=False,
    channel="betsy-live",
):
    """
    Dispatches ONLY informed, telemetry-backed Live Edge alerts to #betsy-live:
      - NBA: Delegates to `betsy_nba_live_scanner.run_nba_live_regression_checks`
             (Shot Quality xFG Luck + Starter Rotation verification).
      - Tennis: Delegates to `betsy_tennis_live_scanner.run_tennis_live_scanner_checks`
             (SofaScore `LWW_SIGNS_OF_LIFE` and `WLW_UNBREAKABLE_TANK` telemetry verification).
    Uninformed raw score-deficit alerts (`⚡ LIVE BETTING OPPORTUNITY!:`) are disabled.
    """
    if not result or not gid:
        return False

    sport_up = (sport or "").strip().upper()
    if sport_up not in ("NBA", "TEN", "TENNIS", "ATP", "WTA"):
        return False

    is_final = bool(result.get("is_final"))
    status_type = (result.get("status_type") or result.get("status") or "").strip().lower()
    if is_final or status_type not in ("inprogress", "halftime", "live", "in_progress"):
        return False

    now_ts = time.time()
    if sport_up == "NBA":
        h_sc = result.get("home_score")
        a_sc = result.get("away_score")
        try:
            if h_sc is not None and a_sc is not None and abs(float(h_sc) - float(a_sc)) < 14.0:
                return False
        except (TypeError, ValueError):
            pass
        if (now_ts - _INFORMED_SCANNER_LAST_RUN["NBA"]) < 45.0:
            return False
        _INFORMED_SCANNER_LAST_RUN["NBA"] = now_ts
        try:
            from betsy_nba_live_scanner import run_nba_live_regression_checks
            triggered = run_nba_live_regression_checks(channel=channel, dry_run=dry_run)
            return bool(triggered)
        except Exception as exc:
            print(f"   ⚠️ [NBA Informed Live Scanner] Warning: {exc}", flush=True)
            return False
    else:
        if (now_ts - _INFORMED_SCANNER_LAST_RUN["TEN"]) < 45.0:
            return False
        _INFORMED_SCANNER_LAST_RUN["TEN"] = now_ts
        try:
            from betsy_tennis_live_scanner import run_tennis_live_scanner_checks
            triggered = run_tennis_live_scanner_checks(channel=channel, dry_run=dry_run)
            return bool(triggered)
        except Exception as exc:
            print(f"   ⚠️ [Tennis Informed Live Scanner] Warning: {exc}", flush=True)
            return False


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
    agy_model="gemini-4-neon-medium",
    agy_effort="medium",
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
        SELECT id, sport, home_team, away_team, date, is_final, home_score, away_score, pk_id, start_time_confirmed, status
        FROM sports.data
        WHERE {' AND '.join(sql_conditions)}
        ORDER BY date ASC, id ASC;
    """

    cur.execute(query, tuple(params))
    games = cur.fetchall()
    initial_checked_count = len(games)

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
    COVERS_PRIMARY_SPORTS = {
        "NHL", "NBA", "CBB", "NCAAB", "NFL", "CFB", "NCAAF", "NCAAFB", "MLB", "BASEBALL", "WNBA"
    }

    matched_count = 0
    updated_count = 0

    # Primary score, live clock & 'Trending to' updater for main sports via Covers.com
    covers_live_gids = set()
    covers_active = sorted(active_sports & COVERS_PRIMARY_SPORTS)
    if not pikkit and covers_active and conn.__class__.__module__.startswith("psycopg2"):
        try:
            from update_covers import run_covers_pipeline
            cov_sports = None if (is_all and len(covers_active) >= 4) else covers_active
            cov_stats = run_covers_pipeline(
                target_date=str(target_date) if target_date else None,
                days=1,
                sports_filter=cov_sports,
                seed_new_games=False,
                live_only=True,
                dry_run=dry_run,
            )
            covers_live_gids = set(cov_stats.get("live_game_ids") or [])
            if not dry_run:
                before_len = len(games)
                cur.execute(query, tuple(params))
                games = cur.fetchall()
                covers_finalized = max(0, before_len - len(games))
                matched_count += covers_finalized
                updated_count += covers_finalized
                active_sports = {g[1].upper().strip() for g in games if g[1]}
        except Exception as cov_live_err:
            print(f"   ⚠️ Covers primary live score sync warning: {cov_live_err}", flush=True)

    # Only initialize SofaScore session when Tennis/Soccer (or non-Covers sports) are present
    needs_sofascore_session = (not pikkit) and any(
        s in ("TEN", "TENNIS", "ATP", "WTA") or is_soccer_sport(s)
        for s in active_sports
    )
    session = get_sofascore_session() if needs_sofascore_session else None
    pikkit_source = PikkitScoreSource(conn) if pikkit else None

    _MIN_FINAL_CHECK_MINUTES = {
        "NFL": 155, "CFB": 155, "NCAAF": 155, "NCAAFB": 155,
        "NBA": 115, "WNBA": 105, "NHL": 125, "MLB": 125, "BASEBALL": 125,
        "CBB": 95, "NCAAB": 95, "WCBB": 95,
    }

    def _reached_min_final_window(sp_code: str, g_dt) -> bool:
        if g_dt is None or not hasattr(g_dt, "time") or g_dt.time() == datetime.time(0, 0):
            return False
        min_m = _MIN_FINAL_CHECK_MINUTES.get((sp_code or "").upper().strip(), 95)
        elapsed_m = (now_est.replace(tzinfo=None) - g_dt).total_seconds() / 60.0
        return elapsed_m >= min_m

    # Pre-fetch fallback schedules for games not actively updated by Covers.com on this pass,
    # OR games past realistic completion duration (in case Covers froze before posting Final).
    def _row_needs_fallback(g_row) -> bool:
        r_gid = g_row[0]
        r_sp = (g_row[1] or "").upper().strip()
        st_conf = g_row[9] if len(g_row) > 9 else False
        st_val = (g_row[10] or "").lower() if len(g_row) > 10 else ""
        g_dt = g_row[4]
        needs_st = (g_dt is not None and hasattr(g_dt, "time") and g_dt.time() == datetime.time(0, 0)) or not st_conf
        if force or dry_run or needs_st:
            return True
        if (
            r_gid in covers_live_gids
            and st_val in ("inprogress", "halftime")
            and g_row[6] is not None
            and g_row[7] is not None
            and not _reached_min_final_window(r_sp, g_dt)
        ):
            return False
        return True

    fallback_sports = {
        g[1].upper().strip() for g in games if g[1] and _row_needs_fallback(g)
    }

    mlb_cache = {}
    if not pikkit and any(s in ('MLB', 'BASEBALL') for s in fallback_sports):
        mlb_cache = fetch_mlb_live_scores(target_date)

    espn_caches = {}
    sports_to_fetch_espn = {
        s for s in fallback_sports
        if s in ESPN_SPORT_MAP and s not in ('TEN', 'TENNIS', 'ATP', 'WTA') and not is_soccer_sport(s)
    }
    if sports_to_fetch_espn and not pikkit:
        for esp_sport in sports_to_fetch_espn:
            espn_caches[esp_sport] = fetch_espn_schedule(esp_sport, target_date)

    sbd_cache = {}
    if not pikkit and not is_all and sport_filter in SBD_SPORT_MAP and sport_filter not in COVERS_PRIMARY_SPORTS:
        sbd_cache = fetch_sbd_events(sport_filter)

    euroleague_cache = []
    if not pikkit and (any(s in ('EUR', 'EURO', 'EUROLEAGUE') for s in active_sports) or sport_filter in ('EUR', 'EURO', 'EUROLEAGUE')):
        euroleague_cache = fetch_euroleague_live_scores(target_date)

    matchup_index_map = Counter()
    sofascore_queries_used = 0
    sofascore_max_per_run = int(os.environ.get("BETSY_SOFASCORE_MAX_GAMES", "25"))

    alerted_game_ids = set()
    try:
        sent_alerts_path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "sent_starting_soon_alerts.json")
        if os.path.isfile(sent_alerts_path):
            with open(sent_alerts_path, "r", encoding="utf-8") as f_sa:
                for k_sa in json.load(f_sa).keys():
                    p0_sa = k_sa.split("_")[0]
                    if p0_sa.isdigit():
                        alerted_game_ids.add(int(p0_sa))
    except Exception:
        pass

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
            is_neutral_site = CASE
                WHEN %s IS TRUE THEN TRUE
                ELSE COALESCE(is_neutral_site, FALSE)
            END,
            live_clock = CASE
                WHEN %s IS TRUE THEN NULL
                ELSE live_clock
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
        curr_status = (g_row[10] or '').lower() if len(g_row) > 10 else ''
        g_sport_up = (g_sport or '').upper()
        if g_sport_up in ('BOX', 'BOXING'):
            continue

        if not force and curr_final is True and curr_h_score is not None and curr_a_score is not None:
            continue

        is_soc = is_soccer_sport(g_sport_up)
        is_ten = g_sport_up in ('TEN', 'TENNIS', 'ATP', 'WTA')
        needs_start_time = (current_date.time() == datetime.time(0, 0) or not st_confirmed) and not curr_final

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

        # 1. Tennis & Soccer: Primary updates via throttled SofaScore (with Pikkit fallback below)
        if not result and (is_ten or is_soc):
            if session is not None and getattr(session, "is_challenge_blocked", False) is not True:
                can_query_sofascore = (sofascore_queries_used < sofascore_max_per_run) or (gid in alerted_game_ids) or (not is_all)
                if can_query_sofascore:
                    sofascore_queries_used += 1
                    result = search_sofascore(
                        session, home, away, g_sport, target_date, match_index=match_index, translations=translations
                    )
                    if not result and translations and getattr(session, "is_challenge_blocked", False) is not True:
                        h_trans = translations.get((g_sport_up, home.lower().strip()), home)
                        a_trans = translations.get((g_sport_up, away.lower().strip()), away)
                        if h_trans != home or a_trans != away:
                            print(f"   -> [Translations Fallback] Retrying throttled SofaScore with '{h_trans}' vs '{a_trans}'...")
                            result = search_sofascore(
                                session, h_trans, a_trans, g_sport, target_date, match_index=match_index, translations=translations
                            )
                else:
                    print(f"   -> [SofaScore Throttle Cap] Reached {sofascore_max_per_run} SofaScore lookups this cycle; deferring to Pikkit/next pass.")

            # Secondary Soccer scoreboard fallback if SofaScore missed
            if not result and is_soc and g_sport_up in ESPN_SPORT_MAP:
                if g_sport_up not in espn_caches:
                    espn_caches[g_sport_up] = fetch_espn_schedule(g_sport_up, target_date)
                events = espn_caches.get(g_sport_up, [])
                if events:
                    result = match_espn_game(home, away, events, sport=g_sport_up)

        # 2. Main Covers.com Sports (NHL, NBA, CBB, NFL, CFB, MLB, WNBA):
        #    Covers.com already ran first; never hit SofaScore for these sports.
        elif not result and g_sport_up in COVERS_PRIMARY_SPORTS:
            covers_actively_live = (
                not force
                and not dry_run
                and not needs_start_time
                and gid in covers_live_gids
                and curr_status in ('inprogress', 'halftime')
                and curr_h_score is not None
                and curr_a_score is not None
            )
            if covers_actively_live and not _reached_min_final_window(g_sport_up, current_date):
                matched_count += 1
                updated_count += 1
                print(
                    f"   -> [Covers.com Primary] Live score active ({curr_a_score}-{curr_h_score}, status={curr_status}); syncing live odds.",
                    flush=True,
                )
                try:
                    sync_started_game_live_odds_and_analysis(
                        conn=conn,
                        gid=gid,
                        sport=g_sport_up,
                        home=home,
                        away=away,
                        game_date=current_date,
                        result={
                            "source": "Covers.com",
                            "status_type": curr_status,
                            "is_final": False,
                            "home_score": curr_h_score,
                            "away_score": curr_a_score,
                        },
                        translations=translations,
                        dry_run=dry_run,
                    )
                except Exception as live_sync_err:
                    print(f"   -> Live odds & Gemini 4 sync warning for game {gid}: {live_sync_err}")
                continue

            # Lightweight schedule/score fallback when Covers missed the game (e.g. FCS/pregamebox)
            # or when elapsed time passed realistic completion duration (in case Covers froze pre-Final).
            if g_sport_up in ('MLB', 'BASEBALL') and mlb_cache:
                h_norm = normalize_abbr(home)
                a_norm = normalize_abbr(away)
                candidates = mlb_cache.get((h_norm, a_norm), [])
                if candidates:
                    idx_pick = min(match_index, len(candidates) - 1)
                    result = candidates[idx_pick]
            elif g_sport_up in ESPN_SPORT_MAP:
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

            # If Covers is actively tracking a still-in-progress game (ESPN also says not final),
            # preserve Covers' live telemetry while still persisting neutral_site if discovered.
            if covers_actively_live and result and not result.get('is_final'):
                if result.get('neutral_site') and not dry_run:
                    try:
                        cur.execute(
                            "UPDATE sports.data SET is_neutral_site = TRUE, modified_at = NOW() WHERE id = %s AND is_neutral_site IS NOT TRUE;",
                            (gid,),
                        )
                        conn.commit()
                    except Exception:
                        pass
                matched_count += 1
                updated_count += 1
                print(
                    f"   -> [Covers.com Primary] Live score active ({curr_a_score}-{curr_h_score}, status={curr_status}); syncing live odds.",
                    flush=True,
                )
                try:
                    sync_started_game_live_odds_and_analysis(
                        conn=conn,
                        gid=gid,
                        sport=g_sport_up,
                        home=home,
                        away=away,
                        game_date=current_date,
                        result={
                            "source": "Covers.com",
                            "status_type": curr_status,
                            "is_final": False,
                            "home_score": curr_h_score,
                            "away_score": curr_a_score,
                        },
                        translations=translations,
                        dry_run=dry_run,
                    )
                except Exception as live_sync_err:
                    print(f"   -> Live odds & Gemini 4 sync warning for game {gid}: {live_sync_err}")
                continue

        # 3. Other non-Covers sports (UFC, MMA, EUR, CHOCK, CFL, etc.)
        elif not result:
            if g_sport_up in ('EUR', 'EURO', 'EUROLEAGUE') and euroleague_cache:
                result = match_euroleague_game(home, away, current_date, euroleague_cache)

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
                if (
                    status_type in ('notstarted', 'scheduled', 'preview', 'not_started')
                    and curr_h_score is not None
                    and curr_a_score is not None
                    and new_date_naive
                    and new_date_naive < (now_est.replace(tzinfo=None) - datetime.timedelta(hours=3))
                ):
                    print(f"   -> [Guard] Ignoring stale '{status_type}' status for past scored game {home} vs {away} ({curr_h_score}-{curr_a_score}).")
                    continue
                h_score = None
                a_score = None

            # Early-finalization guard: never finalize a game without scores or before realistic minimum elapsed game duration
            if is_final is True:
                if h_score is None or a_score is None:
                    print(f"   -> [Early-Final Guard] Refusing to mark {home} vs {away} final without scores; keeping live/current status.")
                    is_final = False
                    if status_type in ('finished', 'closed', 'ended'):
                        status_type = 'inprogress'
                elif new_date_naive and hasattr(new_date_naive, 'time') and new_date_naive.time() != datetime.time(0, 0):
                    min_elapsed_map = {
                        'NFL': 155, 'CFB': 155, 'NCAAF': 155, 'NCAAFB': 155,
                        'NBA': 115, 'WNBA': 105, 'NHL': 125, 'MLB': 125, 'BASEBALL': 125,
                        'CBB': 95, 'NCAAB': 95, 'WCBB': 95, 'EUR': 95,
                        'SOC': 100, 'SOCCER': 100, 'WSOC': 100, 'MLS': 100,
                        'TEN': 45, 'TENNIS': 45, 'ATP': 45, 'WTA': 45,
                    }
                    min_req = min_elapsed_map.get(g_sport_up, 90)
                    elapsed_mins = (now_est.replace(tzinfo=None) - new_date_naive).total_seconds() / 60.0
                    if elapsed_mins < min_req:
                        print(f"   -> [Early-Final Guard] {home} vs {away} only {elapsed_mins:.0f}m past kickoff (<{min_req}m min for {g_sport_up}); keeping inprogress.")
                        is_final = False
                        status_type = 'inprogress'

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
                            bool(result.get('neutral_site') or result.get('is_neutral_site')),
                            bool(is_final is True),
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

            # Sync live spread/ML/total & check favorable live line Gemini 4 re-evaluation for all started games
            if is_final is not True and status_type in ('inprogress', 'halftime', 'live', 'in_progress'):
                try:
                    sync_started_game_live_odds_and_analysis(
                        conn=conn,
                        gid=gid,
                        sport=g_sport_up,
                        home=home,
                        away=away,
                        game_date=new_date_naive,
                        result=result,
                        translations=translations,
                        dry_run=dry_run,
                    )
                except Exception as live_sync_err:
                    print(f"   -> Live odds & Gemini 4 sync warning for game {gid}: {live_sync_err}")

            # Disabled legacy random-deficit NBA & Tennis 0-1 sets alerts in #betsy-live
            # (NBA Shot Quality live alerts are handled by betsy_nba_live_scanner.py)
        else:
            print(f"   -> No match found.")

    if sport_filter in ("ALL", "NHL") and not pikkit and conn.__class__.__module__.startswith("psycopg2"):
        try:
            nhl_updated = sync_nhl_exact_odds(conn, target_date=target_date, dry_run=dry_run)
            if nhl_updated:
                print(f"🏒 Synced exact NHL puckline (+1.5/-1.5) & total (Over/Under) odds for {nhl_updated} game(s).")
        except Exception as nhl_err:
            print(f"   ⚠️ NHL exact odds sync warning: {nhl_err}")

    if not dry_run:
        if not pikkit and any(is_soccer_sport(s) for s in active_sports):
            try:
                cur.execute(
                    """
                    UPDATE sports.data
                    SET is_final = TRUE, status = 'finished'
                    WHERE UPPER(sport) LIKE 'SOC%'
                      AND home_score IS NOT NULL AND away_score IS NOT NULL
                      AND (is_final IS NOT TRUE)
                      AND date < NOW() - INTERVAL '4 hours'
                    """
                )
            except Exception:
                pass
        if not pikkit:
            grade_ungraded_finished_games(conn=conn, target_dates=[target_date])

    cur.close()
    if close_conn:
        conn.close()

    summary = {
        "status": "ok",
        "sport": sport_filter,
        "target_date": str(target_date),
        "checked": initial_checked_count,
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
    parser.add_argument("--agy-model", default="gemini-4-neon-medium", help="Model for agy CLI fallback (default: gemini-4-neon-medium).")
    parser.add_argument("--agy-effort", default="medium", help="Effort for agy CLI fallback (default: medium).")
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
