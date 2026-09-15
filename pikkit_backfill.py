#!/usr/bin/env python3
import base64
import hashlib
import json
import csv
import requests
import os
import time
import argparse
import tarfile
import tempfile
import shutil
import atexit
from datetime import datetime, timedelta
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend
import psycopg2
import sys

# Ensure root repository is on sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from importers.import_pikkit_raw_json import parse_single_pikkit_dict, DB_DSN, UPDATE_PIKKIT_SQL

INSERT_PIKKIT_SQL = """
INSERT INTO sports.data (
    sport, date, home_team, away_team, pk_id,
    close, close_t, close_ml,
    tickets_pk, cash_pk,
    tickets_pk_t, cash_pk_t,
    tickets_pk_ml, cash_pk_ml,
    total_wagered_pk, num_bets_pk,
    close_spread_pk, close_total_pk, close_ml_pk,
    lm_spread_change_pk, lm_total_change_pk, lm_ml_change_pk,
    home_score, away_score, home_reg_score, away_reg_score,
    is_final, is_overtime
) VALUES (
    %(sport)s, %(game_date)s, %(home_team)s, %(away_team)s, %(pk_id)s,
    %(close_spread_pk)s, %(close_total_pk)s, %(close_ml_pk)s,
    %(tickets_pk)s, %(cash_pk)s,
    %(tickets_pk_t)s, %(cash_pk_t)s,
    %(tickets_pk_ml)s, %(cash_pk_ml)s,
    %(total_wagered_pk)s, %(num_bets_pk)s,
    %(close_spread_pk)s, %(close_total_pk)s, %(close_ml_pk)s,
    %(lm_spread_change_pk)s, %(lm_total_change_pk)s, %(lm_ml_change_pk)s,
    %(home_score)s, %(away_score)s, %(home_reg_score)s, %(away_reg_score)s,
    %(is_final)s, %(is_overtime)s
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
    is_overtime = COALESCE(EXCLUDED.is_overtime, sports.data.is_overtime),
    is_final = CASE WHEN EXCLUDED.is_final THEN true ELSE sports.data.is_final END
RETURNING sports.data.id, sports.data.is_final;
"""

def upsert_pikkit_to_db(cur, event_data):
    """
    Parses event_data with multi-sport scoring (Tennis, UFC, OT) and performs
    an atomic update or insert into sports.data, triggering grader for finals.
    """
    parsed = parse_single_pikkit_dict(event_data)
    if not parsed or not parsed.get('pk_id'):
        return None, False
        
    try:
        cur.execute(UPDATE_PIKKIT_SQL, parsed)
        row = cur.fetchone()
        if row:
            gid, is_fin = row
            if is_fin:
                try: cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                except Exception: pass
            return gid, False  # updated
        else:
            cur.execute(INSERT_PIKKIT_SQL, parsed)
            ins_row = cur.fetchone()
            if ins_row:
                gid, is_fin = ins_row
                if is_fin:
                    try: cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                    except Exception: pass
                return gid, True  # inserted
    except Exception as e:
        print(f"   [DB ERROR] Error upserting Pikkit event {parsed.get('pk_id')}: {e}")
    return None, False

# The hardcoded AES key used by Pikkit's frontend
PIKKIT_AES_PASSPHRASE = b"Darh6ZoeVhyLcfi8jAraxoLPouW8DTzoa4UMqFcexVMv8wbgtMyTbKfz3"

def load_dotenv():
    """Loads environment variables from .env.local and .env files in the script directory."""
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    for filename in [".env.local", ".env"]:
        path = os.path.join(repo_dir, filename)
        if not os.path.isfile(path):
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
            print(f"Error loading {filename}: {e}")


def decrypt_pikkit_payload(response_text: str) -> dict:
    """
    Decrypts a payload returned by the Pikkit API.
    Sometimes the API returns plain JSON, and sometimes it's encrypted with AES.
    """
    if not response_text:
        return {}
        
    # First, try to parse it as plain JSON
    try:
        return json.loads(response_text)
    except json.JSONDecodeError:
        pass # Not plain JSON, proceed to decryption
        
    try:
        # Strip quotes if present
        response_text = response_text.strip('\"')
        
        # Decode the base64 payload
        encrypted_bytes = base64.b64decode(response_text)
        
        # CryptoJS "Salted__" format:
        # Bytes 0-7: "Salted__" (8 bytes)
        # Bytes 8-15: Salt (8 bytes)
        # Bytes 16+: Ciphertext
        if encrypted_bytes[:8] != b'Salted__':
            raise ValueError("Invalid payload: Missing 'Salted__' prefix and not valid JSON")
            
        salt = encrypted_bytes[8:16]
        ciphertext = encrypted_bytes[16:]
        
        # CryptoJS uses EVP_BytesToKey (MD5) to derive the 32-byte Key and 16-byte IV
        key_iv = b''
        prev = b''
        while len(key_iv) < 48: # 32 bytes for Key + 16 bytes for IV
            prev = hashlib.md5(prev + PIKKIT_AES_PASSPHRASE + salt).digest()
            key_iv += prev
            
        key = key_iv[:32]
        iv = key_iv[32:48]
        
        # Decrypt using AES-CBC
        cipher = Cipher(algorithms.AES(key), modes.CBC(iv), backend=default_backend())
        decryptor = cipher.decryptor()
        padded_plaintext = decryptor.update(ciphertext) + decryptor.finalize()
        
        # PKCS7 unpadding
        padding_len = padded_plaintext[-1]
        plaintext = padded_plaintext[:-padding_len]
        
        # Parse and return JSON
        return json.loads(plaintext.decode('utf-8'))
        
    except Exception as e:
        print(f"Error parsing/decrypting payload: {e}")
        return {}


def fetch_all_events(session_id: str, date_str: str, offset: int = 0):
    """
    Fetches the list of all events for all sports for a given date.
    Returns the decrypted JSON containing leagues and events.
    """
    url = "https://prod-website.pikkit.app/events/all"
    
    headers = {
        "Authorization": session_id,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
    }
    
    params = {
        "query_date": date_str,
        "league_offset": offset
    }

    print(f"Fetching all events for {date_str} (offset {offset})...")
    response = requests.get(url, headers=headers, params=params)
    time.sleep(10)  # Throttling to prevent rate limiting/banning
    
    if response.status_code == 200:
        encrypted_response = response.text.strip('\"')
        return decrypt_pikkit_payload(encrypted_response)
    else:
        print(f"Failed to fetch event list: HTTP {response.status_code}")
        return None

def fetch_event_foryou(event_id: str, session_id: str):
    """
    Fetches the specific event data, including % bets and % tickets.
    """
    url = f"https://prod-website.pikkit.app/event/foryou/{event_id}"
    
    headers = {
        "Authorization": session_id,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
    }
    
    print(f"Fetching data from API for event: {event_id}...")
    response = requests.get(url, headers=headers)
    time.sleep(10)  # 10s throttling per user request
    
    if response.status_code == 200:
        encrypted_response = response.text.strip('\"')
        return decrypt_pikkit_payload(encrypted_response)
    else:
        print(f"Failed to fetch event data: HTTP {response.status_code}")
        return None

def extract_key_metrics(event_data):
    if not event_data or not isinstance(event_data, dict):
        return {}
    info = event_data.get('info', {})
    event_context = info.get('event_context', {}) or {}
    community = event_data.get('community', {}) or {}
    breakdowns = community.get('breakdowns', {}) or {}
    
    home_ml = breakdowns.get('moneyline', {}).get('home', {})
    home_spread = breakdowns.get('spread', {}).get('home', {})
    over_total = breakdowns.get('total', {}).get('over', {})
    
    return {
        'status': (info.get('status') or '').lower(),
        'home_score': (event_context.get('home') or {}).get('score'),
        'away_score': (event_context.get('away') or {}).get('score'),
        'spread_bets': int(home_spread.get('bet_pct', 0) * 100) if home_spread.get('bet_pct') is not None else None,
        'spread_handle': int(home_spread.get('handle_pct', 0) * 100) if home_spread.get('handle_pct') is not None else None,
        'total_bets': int(over_total.get('bet_pct', 0) * 100) if over_total.get('bet_pct') is not None else None,
        'total_handle': int(over_total.get('handle_pct', 0) * 100) if over_total.get('handle_pct') is not None else None,
        'ml_bets': int(home_ml.get('bet_pct', 0) * 100) if home_ml.get('bet_pct') is not None else None,
        'ml_handle': int(home_ml.get('handle_pct', 0) * 100) if home_ml.get('handle_pct') is not None else None,
        'total_wagered': round(float(community.get('total_wagered') or 0)),
        'num_picks': int(community.get('num_picks') or 0),
    }

def compare_and_report_event(event_id, home_team, road_team, local_data, remote_data, local_mtime):
    """
    Compares local vs remote event metrics and prints a discrepancy breakdown if different.
    Remote is always the source of truth.
    """
    loc = extract_key_metrics(local_data)
    rem = extract_key_metrics(remote_data)
    
    discrepancies = []
    
    if loc.get('status') != rem.get('status'):
        discrepancies.append(f"Status: '{loc.get('status')}' -> '{rem.get('status')}'")
        
    if (loc.get('home_score') != rem.get('home_score')) or (loc.get('away_score') != rem.get('away_score')):
        discrepancies.append(f"Score: {loc.get('home_score')}-{loc.get('away_score')} -> {rem.get('home_score')}-{rem.get('away_score')}")
        
    if (loc.get('spread_bets') != rem.get('spread_bets')) or (loc.get('spread_handle') != rem.get('spread_handle')):
        discrepancies.append(f"Spread Splits: {loc.get('spread_bets')}%/{loc.get('spread_handle')}% -> {rem.get('spread_bets')}%/{rem.get('spread_handle')}%")
        
    if (loc.get('total_bets') != rem.get('total_bets')) or (loc.get('total_handle') != rem.get('total_handle')):
        discrepancies.append(f"Total Splits: {loc.get('total_bets')}%/{loc.get('total_handle')}% -> {rem.get('total_bets')}%/{rem.get('total_handle')}%")
        
    if (loc.get('ml_bets') != rem.get('ml_bets')) or (loc.get('ml_handle') != rem.get('ml_handle')):
        discrepancies.append(f"ML Splits: {loc.get('ml_bets')}%/{loc.get('ml_handle')}% -> {rem.get('ml_bets')}%/{rem.get('ml_handle')}%")
        
    if abs(loc.get('total_wagered', 0) - rem.get('total_wagered', 0)) > 50 or loc.get('num_picks') != rem.get('num_picks'):
        discrepancies.append(f"Volume: ${loc.get('total_wagered', 0):,} ({loc.get('num_picks', 0)} picks) -> ${rem.get('total_wagered', 0):,} ({rem.get('num_picks', 0)} picks)")
        
    mtime_str = datetime.fromtimestamp(local_mtime).strftime("%Y-%m-%d %H:%M:%S") if local_mtime else "unknown"
    
    if discrepancies:
        print(f"\n⚠️  [DISCREPANCY DETECTED] Event {event_id} ({road_team} @ {home_team}):")
        print(f"    Local Capture Timestamp: {mtime_str}")
        for d in discrepancies:
            print(f"    - {d}")
        print("    -> Remote version accepted as authoritative source of truth.")
        return True
    else:
        print(f"    ✅ Event {event_id} ({road_team} @ {home_team}) matches remote version (mtime: {mtime_str}).")
        return False

def write_csv_headers_if_needed(csv_filename, include_event_id=True):
    if not os.path.exists(csv_filename) or os.path.getsize(csv_filename) == 0:
        with open(csv_filename, 'w', newline='') as f:
            writer = csv.writer(f)
            header = [
                'date', 'sport', 'home_team', 'road_team', 'home_points', 'road_points',
                'spread', 'total_line', 'moneyline_home_line',
                'total_wagered', 'num_picks', 'home_handle', 'home_bets', 'home_bet_pct', 'home_handle_pct',
                'home_spread_handle', 'home_spread_bets', 'home_spread_bet_pct', 'home_spread_handle_pct',
                'over_total_handle', 'over_total_bets', 'over_total_bet_pct', 'over_total_handle_pct',
                'lm_total_change', 'lm_spread_change', 'lm_ml_change', 'is_final'
            ]
            if include_event_id:
                header.insert(0, 'event_id')
            writer.writerow(header)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fetch and decrypt ALL Pikkit events across all sports.")
    parser.add_argument('--start_date', type=str, help="Start date in YYYY-MM-DD format")
    parser.add_argument('--end_date', type=str, help="End date in YYYY-MM-DD format (defaults to yesterday)")
    parser.add_argument('--today', action='store_true', help="Fetch only today's data and omit the event ID column")
    parser.add_argument('--append', action='store_true', help="Append to splits files instead of overwriting")
    parser.add_argument('--session_id', type=str, help="Override Pikkit Session ID")
    parser.add_argument('--sleep', type=int, default=10, help="Sleep duration in seconds between API requests (default: 10)")
    parser.add_argument('--refresh_remote', action='store_true', help="Fetch remote API version to check and reconcile discrepancies against local cache")
    parser.add_argument('--import_db', action='store_true', help="Directly ingest parsed Pikkit data into PostgreSQL sports.data and grade finalized games")
    args = parser.parse_args()
    
    if not args.start_date and not args.today:
        parser.error("Either --start_date or --today must be provided.")
        
    # 1. Provide your Session ID
    load_dotenv()
    session_id = args.session_id or os.environ.get("PIKKIT_SESSION_ID")
    if not session_id:
        print("Warning: PIKKIT_SESSION_ID not found in environment. Please set it or pass --session_id.")
    else:
        print(f"Using Pikkit Session ID: {session_id[:6]}...{session_id[-4:]}")
        
    # 2. Setup date range
    if args.today:
        start_date = datetime.now().date()
        end_date = start_date
    else:
        if args.end_date:
            end_date = datetime.strptime(args.end_date, "%Y-%m-%d").date()
        else:
            end_date = (datetime.now() - timedelta(days=1)).date()
            
        start_date = datetime.strptime(args.start_date, "%Y-%m-%d").date()
        
    raw_db_dir = os.path.expanduser("~/tmp/pikkit_db_clean")
    os.makedirs(raw_db_dir, exist_ok=True)
    cleared_leagues = set()
    
    # Optional DB connection
    db_conn = None
    db_cur = None
    db_updated = 0
    db_inserted = 0
    if args.import_db:
        print("🔌 Connecting to PostgreSQL sports database for direct ingestion...")
        db_conn = psycopg2.connect(DB_DSN)
        db_conn.autocommit = True
        db_cur = db_conn.cursor()
    
    # Tarfile cache setup
    tar_path = os.path.expanduser("~/tmp/pikkit_db_clean.tar")
    cache_dir = None
    if os.path.exists(tar_path):
        print(f"Extracting tar archive {tar_path} to temporary cache. This may take a moment...")
        cache_dir = tempfile.mkdtemp()
        
        def cleanup():
            shutil.rmtree(cache_dir, ignore_errors=True)
        atexit.register(cleanup)
        
        with tarfile.open(tar_path, "r:*") as tar:
            tar.extractall(path=cache_dir)
        print("Tar archive extraction complete.")
        
    current_date = start_date
    while current_date <= end_date:
        date_str = current_date.strftime("%Y-%m-%d")
        
        events_file = f"{raw_db_dir}/pikkit_all_{date_str}.json"
        days_events = []
        
        # 1. Fetch or Load all pages for the day
        if not os.path.exists(events_file):
            offset = 0
            while offset >= 0:
                data = fetch_all_events(session_id, date_str, offset)
                if not data:
                    break
                days_events.append(data)
                offset = data.get("league_offset")
                if not offset:
                    break
            # Save the list as a single valid JSON array (use 'w' instead of 'a')
            if days_events:
                with open(events_file, 'w', encoding='utf-8') as f:
                    json.dump(days_events, f)
        else:
            with open(events_file, 'r', encoding='utf-8') as f:
                days_events = json.load(f)

        # 2. Process each page of events
        for data in days_events:
            if not data or "leagues" not in data:
                continue
                
            leagues = data["leagues"]
            if not leagues:
                continue
                
            for league_events in leagues:
                league_name = "unknown"
                for item in league_events:
                    # Look for the header to identify the sport
                    if item.get("type") == "header":
                        league_name = item.get("value", "").lower()
                    
                    elif item.get("type") == "event":
                        event_id = item.get("value", {}).get("_id")
                        if not event_id:
                            continue
                            
                        # If league_name wasn't caught from header, try to extract from event_info
                        if league_name == "unknown":
                            league_obj = item.get("value", {}).get("event_info", {}).get("league", {})
                            league_name = league_obj.get("short", "unknown").lower()
                        
                        event_data = None
                        local_mtime = None
                        local_file_path = None
                        
                        # First check the local tar cache if it exists
                        if cache_dir:
                            cached_file = os.path.join(cache_dir, f"response_{event_id}.json")
                            if os.path.exists(cached_file):
                                local_file_path = cached_file
                                local_mtime = os.path.getmtime(cached_file)
                                with open(cached_file, 'r') as f:
                                    event_data = json.load(f)
                                    
                        # Also check raw_db_dir
                        if not event_data:
                            local_cached = os.path.join(raw_db_dir, f"response_{event_id}.json")
                            if os.path.exists(local_cached):
                                local_file_path = local_cached
                                local_mtime = os.path.getmtime(local_cached)
                                with open(local_cached, 'r') as f:
                                    event_data = json.load(f)
                        
                        # If refresh_remote is requested or event is not in cache, query live API
                        if args.refresh_remote and event_data:
                            print(f"Checking remote version for {event_id} ({league_name.upper()})...")
                            remote_data = fetch_event_foryou(event_id, session_id)
                            if remote_data:
                                home_name = event_data.get('info', {}).get('event_info', {}).get('home', {}).get('full', '')
                                away_name = event_data.get('info', {}).get('event_info', {}).get('away', {}).get('full', '')
                                compare_and_report_event(event_id, home_name, away_name, event_data, remote_data, local_mtime)
                                # Remote version is source of truth
                                event_data = remote_data
                                with open(f"{raw_db_dir}/response_{event_id}.json", "w") as f:
                                    json.dump(event_data, f, indent=4)
                        elif not event_data:
                            print(f"Fetching missing event {event_id} ({league_name.upper()}) from Pikkit API...")
                            event_data = fetch_event_foryou(event_id, session_id)
                            if event_data:
                                with open(f"{raw_db_dir}/response_{event_id}.json", "w") as f:
                                    json.dump(event_data, f, indent=4)
                            
                        if event_data:
                            try:
                                info = event_data.get('info', {})
                                event_info = info.get('event_info', {})
                                event_context = info.get('event_context', {}) or {}
                                
                                event_date_ts = date_str
                                start_time_str = info.get('start_time')
                                if start_time_str:
                                    try:
                                        from zoneinfo import ZoneInfo
                                        from datetime import datetime
                                        dt_utc = datetime.fromisoformat(start_time_str.replace("Z", "+00:00"))
                                        dt_est = dt_utc.astimezone(ZoneInfo("America/New_York"))
                                        event_date_ts = dt_est.strftime("%Y-%m-%d %H:%M:00")
                                    except Exception as e:
                                        print(f"Error parsing start_time {start_time_str}: {e}")
                                
                                extracted_event_id = info.get('_id', event_id)
                                home_team = event_info.get('home', {}).get('full', '')
                                road_team = event_info.get('away', {}).get('full', '')
                                
                                # Final verification of league name from the actual event
                                league_name_from_event = event_info.get('league', {}).get('short', league_name).lower()
                                
                                csv_filename = os.path.expanduser(f"~/tmp/pikkit_{league_name_from_event}.csv")
                                if league_name_from_event not in cleared_leagues:
                                    if not args.append:
                                        if os.path.exists(csv_filename):
                                            try:
                                                os.remove(csv_filename)
                                            except Exception as e:
                                                print(f"Error removing {csv_filename}: {e}")
                                    cleared_leagues.add(league_name_from_event)
                                write_csv_headers_if_needed(csv_filename, include_event_id=not args.today)
                                
                                print(f"Extracting Data: {road_team} @ {home_team} ({league_name_from_event.upper()})")
                                
                                home_score_raw = (event_context.get('home') or {}).get('score')
                                road_score_raw = (event_context.get('away') or {}).get('score')
                                home_points = home_score_raw if home_score_raw is not None else ""
                                road_points = road_score_raw if road_score_raw is not None else ""
                                
                                community = event_data.get('community') or {}
                                total_wagered = community.get('total_wagered', 0)
                                num_bets = community.get('num_picks', 0)
                                
                                breakdowns = community.get('breakdowns', {})
                                
                                # Moneyline
                                moneyline = breakdowns.get('moneyline', {})
                                home_ml = moneyline.get('home', {})
                                home_handle = home_ml.get('handle', 0)
                                home_bets = home_ml.get('bets', 0)
                                home_bet_pct = int(home_ml.get('bet_pct', 0) * 100)
                                home_handle_pct = int(home_ml.get('handle_pct', 0) * 100)

                                # Spread
                                spread = breakdowns.get('spread', {})
                                home_spread = spread.get('home', {})
                                home_spread_handle = home_spread.get('handle', 0)
                                home_spread_bets = home_spread.get('bets', 0)
                                home_spread_bet_pct = int(home_spread.get('bet_pct', 0) * 100)
                                home_spread_handle_pct = int(home_spread.get('handle_pct', 0) * 100)

                                # Total
                                totals = breakdowns.get('total', {})
                                over_total = totals.get('over', {})
                                over_total_handle = over_total.get('handle', 0)
                                over_total_bets = over_total.get('bets', 0)
                                over_total_bet_pct = int(over_total.get('bet_pct', 0) * 100)
                                over_total_handle_pct = int(over_total.get('handle_pct', 0) * 100)
                                
                                line_movement = event_data.get('line_movement') or {}
                                lm_total_change = line_movement.get('total', {}).get('change', 0)
                                lm_spread_change = line_movement.get('spread', {}).get('change', 0)
                                lm_ml_change = line_movement.get('moneyline', {}).get('change', 0)
                                
                                # Extract spread and total_line from closing_line
                                closing_lines = event_data.get('closing_line', [])
                                spread_line = 0
                                total_line = 0
                                money_line_home = 0
                                for cl in closing_lines:
                                    if cl.get("key") == "full":
                                        odds = cl.get("odds", {})
                                        if odds.get("spread", {}).get("home", {}):
                                            spread_line = odds.get("spread", {}).get("home", {}).get("value") or 0
                                        else:
                                            spread_line = 0
                                        if odds.get("total", {}).get("over", {}):
                                            total_line = odds.get("total", {}).get("over", {}).get("value") or 0
                                        else:
                                            total_line = 0
                                        if odds.get("moneyline", {}).get("home", {}):
                                            money_line_home = odds.get("moneyline", {}).get("home", {}).get("odds") or 0
                                        else:
                                            money_line_home = 0
                                        break
                                
                                if money_line_home:
                                    ml_home = money_line_home
                                elif home_ml:
                                    ml_home = home_ml
                                else:
                                    ml_home = None

                                event_status = (info.get('status') or '').lower()
                                is_final_str = 'true' if event_status in ('closed', 'final') else 'false'

                                with open(csv_filename, 'a', newline='') as f:
                                    writer = csv.writer(f)
                                    row = [
                                        event_date_ts, league_name_from_event.upper(), home_team, road_team, home_points, road_points,
                                        spread_line, total_line, ml_home,
                                        total_wagered, num_bets, home_handle, home_bets, home_bet_pct, home_handle_pct,
                                        home_spread_handle, home_spread_bets, home_spread_bet_pct, home_spread_handle_pct,
                                        over_total_handle, over_total_bets, over_total_bet_pct, over_total_handle_pct,
                                        lm_total_change, lm_spread_change, lm_ml_change, is_final_str
                                    ]
                                    if not args.today:
                                        row.insert(0, extracted_event_id)
                                    writer.writerow(row)
                                
                                # Ingest directly into PostgreSQL if requested
                                if args.import_db and db_cur:
                                    gid, was_ins = upsert_pikkit_to_db(db_cur, event_data)
                                    if gid:
                                        if was_ins:
                                            db_inserted += 1
                                        else:
                                            db_updated += 1
                            except Exception as e:
                                print(f"Error extracting event {event_id}: {e}")
                                continue
        current_date += timedelta(days=1)
        
    if args.import_db and db_cur:
        print("\n🔄 Recalculating multi-source gaps across updated date range...")
        try:
            db_cur.execute("UPDATE sports.data SET gap = gap WHERE date::date BETWEEN %s AND %s;", (start_date, end_date))
        except Exception as e:
            print(f"Error updating gaps: {e}")
        print(f"✅ PostgreSQL Ingestion Summary: {db_updated} games updated, {db_inserted} games inserted into sports.data.")
        if db_conn:
            db_conn.close()
        
    print(f"\nAll done! Extracted all sports to pikkit_db/clean/ directory.")
