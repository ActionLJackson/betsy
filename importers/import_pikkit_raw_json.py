#!/usr/bin/env python3
"""
Phase 3: Historical Pikkit Raw JSON Ingestion & Scoring Pipeline.

Processes raw Pikkit response JSON files going back 3 years,
extracts handle, bets, line movements, closing lines, and calculates:
- Tennis scores as TOTAL GAMES WON across all sets
- UFC / MMA fight duration and winner
- Team sports scores, regulation scores, and overtime flags
Enriches sports.data and triggers automatic re-grading.
"""

import argparse
import datetime as dt
import glob
import gzip
import io
import json
import os
import re
import sys
import tarfile
from zoneinfo import ZoneInfo
import psycopg2
from dotenv import load_dotenv

# Ensure root repository is on sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from importers.import_dk_historical import normalize_team

load_dotenv()

DB_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"

SPORT_MAP = {
    'BASEBALL': 'MLB', 'MLB': 'MLB', 'KBO': 'KBO', 'NPB': 'NPB', 'CPBL': 'CPBL', 'CBASE': 'CBASE', 'COLLEGE-BASEBALL': 'CBASE', 'NCAABASEBALL': 'CBASE', 'NCAA BASEBALL': 'CBASE',
    'BASKETBALL': 'NBA', 'NBA': 'NBA', 'WNBA': 'WNBA', 'EUROLEAGUE': 'EUR', 'EUR': 'EUR',
    'COLLEGE-BASKETBALL': 'CBB', 'NCAAM': 'CBB', 'NCAAB': 'CBB', 'CBB': 'CBB', 'NCAAW': 'CBB', 'COLLEGE-BASKETBALL-WOMEN': 'CBB',
    'FOOTBALL': 'NFL', 'NFL': 'NFL', 'CFL': 'CFL', 'UFL': 'UFL', 'AFL': 'AFL',
    'COLLEGE-FOOTBALL': 'CFB', 'NCAAFB': 'CFB', 'NCAAF': 'CFB', 'CFB': 'CFB',
    'HOCKEY': 'NHL', 'NHL': 'NHL',
    'TENNIS': 'TEN', 'TEN': 'TEN', 'ATP': 'TEN', 'WTA': 'TEN',
    'MMA': 'UFC', 'UFC': 'UFC', 'BOXING': 'BOX',
    'SOCCER': 'SOC', 'SOC': 'SOC', 'EPL': 'SOC', 'PREMIER LEAGUE': 'SOC', 'LA LIGA': 'SOC', 'SERIE A': 'SOC', 'BUNDESLIGA': 'SOC', 'MLS': 'SOC', 'CHAMPIONS LEAGUE': 'SOC', 'UCL': 'SOC', 'EUROPA LEAGUE': 'SOC', 'UEL': 'SOC', 'COPA': 'SOC', 'EURO': 'SOC', 'LIGUE 1': 'SOC', 'WORLDCUP': 'SOC', 'WORLD CUP': 'SOC', 'FIFA WORLD CUP': 'SOC',
    'GOLF': 'GOLF', 'PGA': 'GOLF', 'LIV': 'GOLF',
    'NASCAR': 'NAS', 'NAS': 'NAS', 'F1': 'F1', 'FORMULA 1': 'F1',
    'PLL': 'PLL', 'LACROSSE': 'PLL',
    'CRICKET': 'CRIC',
    'WBC': 'WBC'
}


def clean_words(s):
    if not s: return set()
    s = re.sub(r'[^a-zA-Z0-9\s]', '', str(s).lower())
    return set(s.split())


def decimal_to_american(d):
    if d is None:
        return None
    try:
        f = float(d)
        if 1.01 <= f <= 50.0:
            if f >= 2.0:
                return round((f - 1.0) * 100.0)
            elif f > 1.0:
                return round(-100.0 / (f - 1.0))
        return f
    except (ValueError, TypeError):
        return d


def safe_extract_closing_line(raw_cl):
    if isinstance(raw_cl, list) and raw_cl and isinstance(raw_cl[0], dict):
        # Prefer the full-game market; 1q/1h entries have much smaller numbers.
        full_entries = [e for e in raw_cl if isinstance(e, dict) and e.get('key') == 'full']
        raw_cl = full_entries[0] if full_entries else raw_cl[0]

    if isinstance(raw_cl, dict):
        odds = raw_cl.get('odds') if isinstance(raw_cl.get('odds'), dict) else raw_cl

        # Spread (HOME)
        sp = None
        if isinstance(odds.get('spread'), dict):
            sp_dict = odds['spread']
            home_obj = sp_dict.get('home') or {}
            away_obj = sp_dict.get('away') or {}
            h_val = home_obj.get('value') if isinstance(home_obj, dict) else sp_dict.get('value')
            a_val = away_obj.get('value') if isinstance(away_obj, dict) else None
            h_odds = home_obj.get('odds') if isinstance(home_obj, dict) else None
            a_odds = away_obj.get('odds') if isinstance(away_obj, dict) else None

            try: h_v = float(h_val) if h_val is not None else None
            except (ValueError, TypeError): h_v = None
            try: a_v = float(a_val) if a_val is not None else None
            except (ValueError, TypeError): a_v = None
            try: h_o = float(h_odds) if h_odds is not None else None
            except (ValueError, TypeError): h_o = None
            try: a_o = float(a_odds) if a_odds is not None else None
            except (ValueError, TypeError): a_o = None

            TARGET_ODDS = 1.909
            if h_v is not None and a_v is not None:
                if abs(h_v + a_v) <= 2.0:
                    sp = h_v
                else:
                    h_dist = abs(h_o - TARGET_ODDS) if h_o and h_o > 1.0 else 999.0
                    a_dist = abs(a_o - TARGET_ODDS) if a_o and a_o > 1.0 else 999.0
                    if a_dist < 0.40 and a_dist < h_dist:
                        sp = -a_v
                    elif h_dist < 0.40 and h_dist < a_dist:
                        sp = h_v
            elif h_v is not None:
                if not (h_o and (h_o < 1.40 or h_o > 2.80)):
                    sp = h_v
            elif a_v is not None:
                if not (a_o and (a_o < 1.40 or a_o > 2.80)):
                    sp = -a_v
        elif raw_cl.get('spread') is not None:
            sp = raw_cl.get('spread')

        # Total (OVER)
        tot = None
        if isinstance(odds.get('total'), dict):
            tot_dict = odds['total']
            over_obj = tot_dict.get('over') or {}
            under_obj = tot_dict.get('under') or {}
            o_val = over_obj.get('value') if isinstance(over_obj, dict) else tot_dict.get('value')
            u_val = under_obj.get('value') if isinstance(under_obj, dict) else None
            o_odds = over_obj.get('odds') if isinstance(over_obj, dict) else None
            u_odds = under_obj.get('odds') if isinstance(under_obj, dict) else None

            try: o_v = float(o_val) if o_val is not None else None
            except (ValueError, TypeError): o_v = None
            try: u_v = float(u_val) if u_val is not None else None
            except (ValueError, TypeError): u_v = None
            try: o_o = float(o_odds) if o_odds is not None else None
            except (ValueError, TypeError): o_o = None
            try: u_o = float(u_odds) if u_odds is not None else None
            except (ValueError, TypeError): u_o = None

            TARGET_ODDS = 1.909
            if o_v is not None and u_v is not None:
                if abs(o_v - u_v) <= 2.0:
                    tot = o_v
                else:
                    o_dist = abs(o_o - TARGET_ODDS) if o_o and o_o > 1.0 else 999.0
                    u_dist = abs(u_o - TARGET_ODDS) if u_o and u_o > 1.0 else 999.0
                    if u_dist < 0.40 and u_dist < o_dist:
                        tot = u_v
                    elif o_dist < 0.40 and o_dist < u_dist:
                        tot = o_v
            elif o_v is not None:
                if not (o_o and (o_o < 1.40 or o_o > 2.80)):
                    tot = o_v
            elif u_v is not None:
                if not (u_o and (u_o < 1.40 or u_o > 2.80)):
                    tot = u_v
        elif raw_cl.get('total') is not None:
            tot = raw_cl.get('total')

        # Moneyline (HOME)
        ml = None
        if isinstance(odds.get('moneyline'), dict):
            ml_dict = odds['moneyline']
            if isinstance(ml_dict.get('home'), dict):
                ml = ml_dict['home'].get('odds')
                if ml is not None:
                    ml = decimal_to_american(ml)
            elif 'odds' in ml_dict:
                ml = decimal_to_american(ml_dict.get('odds'))
            elif isinstance(ml_dict.get('away'), dict) and ml_dict['away'].get('odds') is not None:
                away_ml = decimal_to_american(ml_dict['away']['odds'])
                if away_ml is not None:
                    ml = -away_ml if abs(away_ml) <= 105 else (- (away_ml + 20) if away_ml > 0 else (abs(away_ml) - 20))
        elif raw_cl.get('moneyline') is not None:
            ml = decimal_to_american(raw_cl.get('moneyline'))

        return sp, tot, ml
    return None, None, None


from pikkit_lm import oriented_line_movement_pct, lm_fraction_to_pct  # noqa: E402,F401


def safe_extract_line_movement(raw_lm):
    """RAW Pikkit 'change' fractions (unoriented). DB writers must use pikkit_lm.oriented_line_movement_pct."""
    if isinstance(raw_lm, dict):
        sp = raw_lm.get('spread_change')
        if sp is None and isinstance(raw_lm.get('spread'), dict):
            sp = raw_lm['spread'].get('change')
            
        tot = raw_lm.get('total_change')
        if tot is None and isinstance(raw_lm.get('total'), dict):
            tot = raw_lm['total'].get('change')
            
        ml = raw_lm.get('ml_change') or raw_lm.get('moneyline_change')
        if ml is None and isinstance(raw_lm.get('moneyline'), dict):
            ml = raw_lm['moneyline'].get('change')
            
        return sp, tot, ml
    elif isinstance(raw_lm, list) and raw_lm and isinstance(raw_lm[0], dict):
        item = raw_lm[0]
        sp = item.get('spread_change')
        if sp is None and isinstance(item.get('spread'), dict):
            sp = item['spread'].get('change')
        tot = item.get('total_change')
        if tot is None and isinstance(item.get('total'), dict):
            tot = item['total'].get('change')
        ml = item.get('ml_change') or item.get('moneyline_change')
        if ml is None and isinstance(item.get('moneyline'), dict):
            ml = item['moneyline'].get('change')
        return sp, tot, ml
    return None, None, None


def parse_single_pikkit_dict(d):
    info = d.get('info')
    if not isinstance(info, dict):
        # Could be an event object under 'value'
        if 'value' in d and isinstance(d['value'], dict):
            info = d['value']
        else:
            return None
            
    pid = info.get('_id')
    if not pid: return None
    
    ev_info = info.get('event_info', {})
    if not isinstance(ev_info, dict):
        ev_info = {}
        
    raw_league = (ev_info.get('league', {}).get('short') or ev_info.get('league', {}).get('name') or '') if isinstance(ev_info.get('league'), dict) else ''
    raw_sport = (ev_info.get('sport', {}).get('name') or ev_info.get('sport', {}).get('short') or '') if isinstance(ev_info.get('sport'), dict) else ''
    
    raw_league = raw_league.upper().strip()
    raw_sport = raw_sport.upper().strip()

    sport = SPORT_MAP.get(raw_league) or SPORT_MAP.get(raw_sport)
    if not sport and raw_sport:
        sport = SPORT_MAP.get(raw_sport[:3], raw_sport[:3])
    if sport in ('UNKNOWN', None):
        return None
    
    h_info = ev_info.get('home') if isinstance(ev_info.get('home'), dict) else {}
    a_info = ev_info.get('away') if isinstance(ev_info.get('away'), dict) else {}
    
    home_name = h_info.get('full') or h_info.get('nickname') or h_info.get('short') or ''
    away_name = a_info.get('full') or a_info.get('nickname') or a_info.get('short') or ''
    
    if not home_name or not away_name or home_name.strip() in ('-', '+') or away_name.strip() in ('-', '+'):
        return None

    if sport == 'MLB':
        try:
            from mlb_team_map import normalize_mlb_team
            home_name = normalize_mlb_team(home_name)
            away_name = normalize_mlb_team(away_name)
        except Exception:
            pass
    
    st_time_str = info.get('start_time')
    game_date = None
    if st_time_str:
        try:
            dt_utc = dt.datetime.fromisoformat(st_time_str.replace('Z', '+00:00'))
            game_date = dt_utc.astimezone(ZoneInfo('America/New_York')).replace(tzinfo=None)
        except Exception:
            pass
            
    status = (info.get('status') or '').lower()
    is_final = status in ('closed', 'finished', 'final', 'completed')
    is_pregame_status = status in ('open', 'scheduled', 'notstarted', 'not_started', 'pre_match', '')
    pregame_snap = d.get('_pregame_snapshot') if isinstance(d.get('_pregame_snapshot'), dict) else None
    snap_comm = pregame_snap.get('community') if (pregame_snap and isinstance(pregame_snap.get('community'), dict)) else None
    live_comm = d.get('community') if isinstance(d.get('community'), dict) else {}
    snap_vol = float((snap_comm or {}).get('total_wagered') or 0)
    live_vol = float(live_comm.get('total_wagered') or 0)
    # A preserved _pregame_snapshot is only valid if it captured a substantial portion (>=85%)
    # of current volume; if an early-day poll missed >15% of final handle,
    # the pre-kickoff rush was missed and we fall back to the latest community data.
    has_pregame_snapshot = bool(snap_comm and snap_vol > 0 and (live_vol <= 0 or snap_vol >= 0.85 * live_vol))
    from kickoff_cutoff import is_kicked_off_py
    kicked_off_now = is_kicked_off_py(game_date, status=status, is_final=is_final, grace_minutes=20)

    # Community splits — continue updating up to T+20m after kickoff to capture tipoff numbers;
    # after T+20m use pre-game snapshot when valid.
    if (is_pregame_status or bool(live_comm and live_comm.get('breakdowns'))) and not kicked_off_now:
        comm = live_comm
        lm_source_dict = d
        is_pregame_splits = True
    elif has_pregame_snapshot:
        comm = snap_comm
        lm_source_dict = {
            'info': info,
            'closing_line': d.get('closing_line') or pregame_snap.get('odds'),
            'odds': pregame_snap.get('odds') or d.get('odds'),
            'line_movement': pregame_snap.get('line_movement') or d.get('line_movement'),
        }
        is_pregame_splits = True
    elif live_comm:
        comm = live_comm
        lm_source_dict = d
        is_pregame_splits = True
    else:
        comm = {}
        lm_source_dict = None
        is_pregame_splits = False

    total_wagered = max(live_vol, snap_vol) if (live_vol > 0 or snap_vol > 0) else comm.get('total_wagered')
    live_bets = int(live_comm.get('num_picks') or 0)
    snap_bets = int((snap_comm or {}).get('num_picks') or 0)
    num_picks = max(live_bets, snap_bets) if (live_bets > 0 or snap_bets > 0) else comm.get('num_picks')
    
    bdowns = comm.get('breakdowns') if isinstance(comm.get('breakdowns'), dict) else {}
    
    # Moneyline
    ml_b = bdowns.get('moneyline') if isinstance(bdowns.get('moneyline'), dict) else {}
    ml_h = ml_b.get('home') if isinstance(ml_b.get('home'), dict) else {}
    tix_pk_ml = int(round(ml_h.get('bet_pct', 0) * 100)) if ml_h.get('bet_pct') is not None else None
    cash_pk_ml = int(round(ml_h.get('handle_pct', 0) * 100)) if ml_h.get('handle_pct') is not None else None
    
    # Spread
    sp_b = bdowns.get('spread') if isinstance(bdowns.get('spread'), dict) else {}
    sp_h = sp_b.get('home') if isinstance(sp_b.get('home'), dict) else {}
    tix_pk_sp = int(round(sp_h.get('bet_pct', 0) * 100)) if sp_h.get('bet_pct') is not None else None
    cash_pk_sp = int(round(sp_h.get('handle_pct', 0) * 100)) if sp_h.get('handle_pct') is not None else None
    
    # Total
    tot_b = bdowns.get('total') if isinstance(bdowns.get('total'), dict) else {}
    tot_o = tot_b.get('over') if isinstance(tot_b.get('over'), dict) else {}
    tix_pk_tot = int(round(tot_o.get('bet_pct', 0) * 100)) if tot_o.get('bet_pct') is not None else None
    cash_pk_tot = int(round(tot_o.get('handle_pct', 0) * 100)) if tot_o.get('handle_pct') is not None else None
    
    # Closing lines. Before kickoff Pikkit's closing_line is empty, so fall back to
    # pre-game odds ONLY when status is pre-game (never fall back to live in-play odds!).
    close_sp, close_tot, close_ml = safe_extract_closing_line(d.get('closing_line'))
    if close_sp is None and close_tot is None and close_ml is None:
        if is_pregame_status:
            close_sp, close_tot, close_ml = safe_extract_closing_line(d.get('odds'))
        elif pregame_snap and pregame_snap.get('odds'):
            close_sp, close_tot, close_ml = safe_extract_closing_line(pregame_snap.get('odds'))
    if close_ml in (0, 0.0, '0'):
        close_ml = None
    
    # Line movement: oriented percent (+ = toward home / over), frozen pre-game
    lm_sp, lm_tot, lm_ml = oriented_line_movement_pct(lm_source_dict) if lm_source_dict else (None, None, None)
    
    # Scores
    ctx = info.get('event_context') if isinstance(info.get('event_context'), dict) else {}
    h_ctx = ctx.get('home') if isinstance(ctx.get('home'), dict) else {}
    a_ctx = ctx.get('away') if isinstance(ctx.get('away'), dict) else {}
    
    home_score = None
    away_score = None
    home_reg_score = None
    away_reg_score = None
    is_overtime = False
    
    h_scoring = h_ctx.get('scoring')
    a_scoring = a_ctx.get('scoring')
    
    if sport == 'TEN':
        if h_scoring and a_scoring and isinstance(h_scoring, list) and isinstance(a_scoring, list):
            home_score = float(sum(int(x) for x in h_scoring if isinstance(x, (int, float))))
            away_score = float(sum(int(x) for x in a_scoring if isinstance(x, (int, float))))
            home_reg_score = h_ctx.get('score')
            away_reg_score = a_ctx.get('score')
    elif sport in ('UFC', 'MMA'):
        if is_final:
            h_sc_val = h_ctx.get('score')
            a_sc_val = a_ctx.get('score')
            try:
                if h_sc_val is not None: home_score = float(h_sc_val)
                if a_sc_val is not None: away_score = float(a_sc_val)
            except (ValueError, TypeError):
                pass
    else:
        h_sc_val = h_ctx.get('score')
        a_sc_val = a_ctx.get('score')
        try:
            if h_sc_val is not None: home_score = float(h_sc_val)
            if a_sc_val is not None: away_score = float(a_sc_val)
        except (ValueError, TypeError):
            pass
            
        if h_scoring and a_scoring and isinstance(h_scoring, list) and isinstance(a_scoring, list):
            if sport in ('MLB', 'BASEBALL') and len(h_scoring) > 9:
                is_overtime = True
            elif sport in ('NBA', 'WNBA', 'CBB', 'NFL', 'CFB') and len(h_scoring) > 4:
                is_overtime = True
            elif sport in ('NHL', 'HOCKEY') and len(h_scoring) > 3:
                is_overtime = True
                
            if is_overtime:
                reg_periods = 9 if sport == 'MLB' else (3 if sport == 'NHL' else 4)
                home_reg_score = sum(int(x) for x in h_scoring[:reg_periods] if isinstance(x, (int, float)))
                away_reg_score = sum(int(x) for x in a_scoring[:reg_periods] if isinstance(x, (int, float)))
            else:
                home_reg_score = home_score
                away_reg_score = away_score
                
    return {
        'pk_id': pid,
        'sport': sport,
        'game_date': game_date,
        'home_team': home_name,
        'away_team': away_name,
        'is_final': is_final if (home_score is not None or status in ('closed', 'finished', 'final')) else False,
        'home_score': home_score,
        'away_score': away_score,
        'home_reg_score': home_reg_score,
        'away_reg_score': away_reg_score,
        'is_overtime': is_overtime,
        'tickets_pk': tix_pk_sp,
        'cash_pk': cash_pk_sp,
        'tickets_pk_t': tix_pk_tot,
        'cash_pk_t': cash_pk_tot,
        'tickets_pk_ml': tix_pk_ml,
        'cash_pk_ml': cash_pk_ml,
        'total_wagered_pk': total_wagered,
        'num_bets_pk': num_picks,
        'close_spread_pk': close_sp,
        'close_total_pk': close_tot,
        'close_ml_pk': close_ml,
        'lm_spread_change_pk': lm_sp,
        'lm_total_change_pk': lm_tot,
        'lm_ml_change_pk': lm_ml,
        'is_pregame_splits': is_pregame_splits,
        'has_pregame_snapshot': has_pregame_snapshot,
    }


def parse_pikkit_json_generic(raw_data):
    """
    Parses either a dict (response_*.json) or a list of leagues (pikkit_all_*.json).
    Yields parsed records.
    """
    if isinstance(raw_data, dict):
        rec = parse_single_pikkit_dict(raw_data)
        if rec: yield rec
    elif isinstance(raw_data, list):
        for block in raw_data:
            if isinstance(block, dict) and 'leagues' in block:
                for league_group in block.get('leagues', []):
                    if isinstance(league_group, list):
                        for item in league_group:
                            if isinstance(item, dict) and item.get('type') == 'event':
                                val = item.get('value')
                                if isinstance(val, dict):
                                    rec = parse_single_pikkit_dict({'info': val})
                                    if rec: yield rec


def collect_pikkit_json_files(sources):
    file_map = {}

    for src in sources:
        if not os.path.exists(src):
            print(f"⚠️ Source path not found: {src}")
            continue

        if os.path.isfile(src) and (src.endswith('.tar.gz') or src.endswith('.tgz') or src.endswith('.tar')):
            print(f"📦 Scanning Pikkit archive: {src}...")
            try:
                t = tarfile.open(src, 'r:*')
                for member in t.getmembers():
                    if member.isfile() and (member.name.endswith('.json') or member.name.endswith('.json.gz')):
                        key = os.path.basename(member.name).replace('.json.gz', '').replace('.json', '')
                        mtime = member.mtime
                        if key not in file_map or mtime > file_map[key]['mtime']:
                            def _make_tar_reader(t_ref=t, m_ref=member):
                                f = t_ref.extractfile(m_ref)
                                if m_ref.name.endswith('.gz'):
                                    with gzip.GzipFile(fileobj=f) as gz_f:
                                        return json.load(gz_f)
                                return json.load(f)

                            file_map[key] = {
                                'mtime': mtime,
                                'reader': _make_tar_reader,
                                'source': src
                            }
            except Exception as e:
                print(f"   Error opening tar {src}: {e}")

        elif os.path.isdir(src):
            print(f"📂 Scanning Pikkit directory: {src}...")
            for root, _, files in os.walk(src):
                for f in files:
                    if (f.endswith('.json') or f.endswith('.json.gz')) and not f.startswith('.'):
                        full_p = os.path.join(root, f)
                        key = f.replace('.json.gz', '').replace('.json', '')
                        mtime = os.path.getmtime(full_p)
                        
                        def make_reader(p=full_p):
                            if p.endswith('.gz'):
                                with gzip.open(p, 'rt', encoding='utf-8') as fp:
                                    return json.load(fp)
                            else:
                                with open(p, 'r', encoding='utf-8') as fp:
                                    return json.load(fp)

                        if key not in file_map or mtime > file_map[key]['mtime']:
                            file_map[key] = {
                                'mtime': mtime,
                                'reader': make_reader,
                                'source': full_p
                            }

    print(f"✅ Found {len(file_map)} unique Pikkit JSON records after deduplication.")
    return file_map


UPDATE_PIKKIT_SQL = """
WITH candidate AS (
    SELECT existing.id
    FROM sports.data AS existing
    WHERE existing.pk_id = %(pk_id)s
       OR (
            %(game_date)s IS NOT NULL
        AND existing.date::date BETWEEN %(game_date)s::date - 1 AND %(game_date)s::date + 1
        AND (
            (existing.away_team = %(away_team)s AND existing.home_team = %(home_team)s)
         OR (POSITION(existing.away_team IN %(away_team)s) > 0 AND POSITION(existing.home_team IN %(home_team)s) > 0)
         OR (POSITION(%(away_team)s IN existing.away_team) > 0 AND POSITION(%(home_team)s IN existing.home_team) > 0)
        )
       )
    ORDER BY
        CASE WHEN existing.pk_id = %(pk_id)s THEN 0 ELSE 1 END,
        CASE WHEN existing.date::date = %(game_date)s::date THEN 0 ELSE 1 END,
        CASE WHEN existing.date::time != '00:00:00' THEN 0 ELSE 1 END,
        existing.id ASC
    LIMIT 1
)
UPDATE sports.data AS target
SET pk_id = COALESCE(target.pk_id, %(pk_id)s),
    tickets_pk = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(tickets_pk)s, target.tickets_pk) ELSE COALESCE(target.tickets_pk, %(tickets_pk)s) END,
    cash_pk = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(cash_pk)s, target.cash_pk) ELSE COALESCE(target.cash_pk, %(cash_pk)s) END,
    tickets_pk_t = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(tickets_pk_t)s, target.tickets_pk_t) ELSE COALESCE(target.tickets_pk_t, %(tickets_pk_t)s) END,
    cash_pk_t = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(cash_pk_t)s, target.cash_pk_t) ELSE COALESCE(target.cash_pk_t, %(cash_pk_t)s) END,
    tickets_pk_ml = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(tickets_pk_ml)s, target.tickets_pk_ml) ELSE COALESCE(target.tickets_pk_ml, %(tickets_pk_ml)s) END,
    cash_pk_ml = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(cash_pk_ml)s, target.cash_pk_ml) ELSE COALESCE(target.cash_pk_ml, %(cash_pk_ml)s) END,
    total_wagered_pk = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(total_wagered_pk)s, target.total_wagered_pk) ELSE COALESCE(target.total_wagered_pk, %(total_wagered_pk)s) END,
    num_bets_pk = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(num_bets_pk)s, target.num_bets_pk) ELSE COALESCE(target.num_bets_pk, %(num_bets_pk)s) END,
    close_spread_pk = COALESCE(target.close_spread_pk, %(close_spread_pk)s),
    close_total_pk = COALESCE(target.close_total_pk, %(close_total_pk)s),
    close_ml_pk = COALESCE(target.close_ml_pk, %(close_ml_pk)s),
    lm_spread_change_pk = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(lm_spread_change_pk)s, target.lm_spread_change_pk) ELSE COALESCE(target.lm_spread_change_pk, %(lm_spread_change_pk)s) END,
    lm_total_change_pk = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(lm_total_change_pk)s, target.lm_total_change_pk) ELSE COALESCE(target.lm_total_change_pk, %(lm_total_change_pk)s) END,
    lm_ml_change_pk = CASE WHEN COALESCE(%(total_wagered_pk)s, 0) >= COALESCE(target.total_wagered_pk, 0) THEN COALESCE(%(lm_ml_change_pk)s, target.lm_ml_change_pk) ELSE COALESCE(target.lm_ml_change_pk, %(lm_ml_change_pk)s) END,
    home_score = COALESCE(%(home_score)s, target.home_score),
    away_score = COALESCE(%(away_score)s, target.away_score),
    home_reg_score = COALESCE(%(home_reg_score)s, target.home_reg_score),
    away_reg_score = COALESCE(%(away_reg_score)s, target.away_reg_score),
    is_final = CASE WHEN %(is_final)s THEN true ELSE target.is_final END,
    is_overtime = COALESCE(%(is_overtime)s, target.is_overtime)
FROM candidate
WHERE target.id = candidate.id
RETURNING target.id, target.is_final;
"""

INSERT_PIKKIT_SQL = """
INSERT INTO sports.data (
    pk_id, sport, date, home_team, away_team,
    close_spread_pk, close_total_pk, close_ml_pk,
    tickets_pk, cash_pk, tickets_pk_t, cash_pk_t, tickets_pk_ml, cash_pk_ml,
    total_wagered_pk, num_bets_pk,
    lm_spread_change_pk, lm_total_change_pk, lm_ml_change_pk,
    home_score, away_score, home_reg_score, away_reg_score, is_final, is_overtime
) VALUES (
    %(pk_id)s, %(sport)s, %(game_date)s, %(home_team)s, %(away_team)s,
    %(close_spread_pk)s, %(close_total_pk)s, %(close_ml_pk)s,
    %(tickets_pk)s, %(cash_pk)s, %(tickets_pk_t)s, %(cash_pk_t)s, %(tickets_pk_ml)s, %(cash_pk_ml)s,
    %(total_wagered_pk)s, %(num_bets_pk)s,
    %(lm_spread_change_pk)s, %(lm_total_change_pk)s, %(lm_ml_change_pk)s,
    %(home_score)s, %(away_score)s, %(home_reg_score)s, %(away_reg_score)s, %(is_final)s, %(is_overtime)s
)
ON CONFLICT (home_team, away_team, date) DO UPDATE SET
    pk_id = COALESCE(EXCLUDED.pk_id, sports.data.pk_id),
    tickets_pk = COALESCE(EXCLUDED.tickets_pk, sports.data.tickets_pk),
    cash_pk = COALESCE(EXCLUDED.cash_pk, sports.data.cash_pk),
    tickets_pk_t = COALESCE(EXCLUDED.tickets_pk_t, sports.data.tickets_pk_t),
    cash_pk_t = COALESCE(EXCLUDED.cash_pk_t, sports.data.cash_pk_t),
    tickets_pk_ml = COALESCE(EXCLUDED.tickets_pk_ml, sports.data.tickets_pk_ml),
    cash_pk_ml = COALESCE(EXCLUDED.cash_pk_ml, sports.data.cash_pk_ml),
    total_wagered_pk = COALESCE(EXCLUDED.total_wagered_pk, sports.data.total_wagered_pk),
    num_bets_pk = COALESCE(EXCLUDED.num_bets_pk, sports.data.num_bets_pk),
    close_spread_pk = COALESCE(EXCLUDED.close_spread_pk, sports.data.close_spread_pk),
    close_total_pk = COALESCE(EXCLUDED.close_total_pk, sports.data.close_total_pk),
    close_ml_pk = COALESCE(EXCLUDED.close_ml_pk, sports.data.close_ml_pk),
    lm_spread_change_pk = COALESCE(EXCLUDED.lm_spread_change_pk, sports.data.lm_spread_change_pk),
    lm_total_change_pk = COALESCE(EXCLUDED.lm_total_change_pk, sports.data.lm_total_change_pk),
    lm_ml_change_pk = COALESCE(EXCLUDED.lm_ml_change_pk, sports.data.lm_ml_change_pk),
    home_score = COALESCE(EXCLUDED.home_score, sports.data.home_score),
    away_score = COALESCE(EXCLUDED.away_score, sports.data.away_score),
    home_reg_score = COALESCE(EXCLUDED.home_reg_score, sports.data.home_reg_score),
    away_reg_score = COALESCE(EXCLUDED.away_reg_score, sports.data.away_reg_score),
    is_final = CASE WHEN EXCLUDED.is_final THEN true ELSE sports.data.is_final END,
    is_overtime = COALESCE(EXCLUDED.is_overtime, sports.data.is_overtime)
RETURNING id, is_final;
"""


def import_pikkit_historical(sources, dry_run=False, limit=None):
    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = True
    cur = conn.cursor()

    file_map = collect_pikkit_json_files(sources)
    sorted_keys = sorted(file_map.keys())

    if limit:
        sorted_keys = sorted_keys[:int(limit)]

    matched_cnt = 0
    inserted_cnt = 0
    graded_cnt = 0
    skipped_cnt = 0

    print(f"🚀 Starting Pikkit Historical JSON Ingestion ({len(sorted_keys)} files)...")

    for i, key in enumerate(sorted_keys, 1):
        item = file_map[key]
        try:
            raw_data = item['reader']()
            records = list(parse_pikkit_json_generic(raw_data))
            if not records:
                skipped_cnt += 1
                continue
                
            for parsed in records:
                if not dry_run:
                    cur.execute(UPDATE_PIKKIT_SQL, parsed)
                    res = cur.fetchone()
                    if res:
                        matched_cnt += 1
                        gid, final_flag = res
                    elif parsed.get('game_date') and parsed.get('home_team') and parsed.get('away_team'):
                        try:
                            cur.execute(INSERT_PIKKIT_SQL, parsed)
                            ins_res = cur.fetchone()
                            if ins_res:
                                inserted_cnt += 1
                                gid, final_flag = ins_res
                            else:
                                gid, final_flag = None, False
                        except Exception:
                            gid, final_flag = None, False
                    else:
                        gid, final_flag = None, False

                    if gid and final_flag:
                        try:
                            cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                            graded_cnt += 1
                        except Exception:
                            pass
                else:
                    matched_cnt += 1

            if i % 1000 == 0 or i == len(sorted_keys):
                print(f"[{i}/{len(sorted_keys)}] Processed -> Matches: {matched_cnt}, New Inserts: {inserted_cnt}, Graded: {graded_cnt}")

        except Exception as exc:
            skipped_cnt += 1

    conn.close()
    print("\n" + "=" * 60)
    print("🏁 Phase 3 (Pikkit Raw JSON Ingestion & Scoring) Complete:")
    print(f"   - Total JSON Records Processed: {len(sorted_keys)}")
    print(f"   - Existing Games Enriched: {matched_cnt}")
    print(f"   - New Games Inserted: {inserted_cnt}")
    print(f"   - Games Graded: {graded_cnt}")
    print(f"   - Files Skipped/Errors: {skipped_cnt}")
    print("=" * 60)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Import Historical Pikkit Raw JSONs")
    repo_dir = Path(__file__).resolve().parent.parent
    parser.add_argument("--sources", nargs="+", default=[
        str(repo_dir / "pikkit_db" / "clean"),
        os.path.expanduser("~/tmp/pikkit_db_clean"),
        os.path.expanduser("~/tmp/dk-and-circa-latest/pikkit_responses.tar.gz"),
        os.path.expanduser("~/tmp/dk-and-circa-latest/pikkit_evensts.tgz")
    ], help="List of directories or tar.gz files to process")
    parser.add_argument("--dry-run", action="store_true", help="Preview without writing to DB")
    parser.add_argument("--limit", type=int, help="Limit number of files to process")
    args = parser.parse_args()

    import_pikkit_historical(args.sources, dry_run=args.dry_run, limit=args.limit)
