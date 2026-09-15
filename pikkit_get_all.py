#!/usr/bin/env python3
import base64
import hashlib
import json
import csv
import gzip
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


def save_gzipped_json(filepath_gz: str, data):
    """Saves data as a gzipped JSON file."""
    os.makedirs(os.path.dirname(os.path.abspath(filepath_gz)), exist_ok=True)
    with gzip.open(filepath_gz, "wt", encoding="utf-8") as f:
        json.dump(data, f)


def load_json_or_gz(base_path: str):
    """
    Loads JSON from .json.gz or .json if either exists.
    Returns (data, path_found) or (None, None).
    """
    gz_path = base_path if base_path.endswith(".gz") else f"{base_path}.gz"
    plain_path = base_path[:-3] if base_path.endswith(".gz") else base_path
    
    if os.path.exists(gz_path):
        try:
            with gzip.open(gz_path, "rt", encoding="utf-8") as f:
                return json.load(f), gz_path
        except Exception as e:
            print(f"Error reading {gz_path}: {e}")
            
    if os.path.exists(plain_path):
        try:
            with open(plain_path, "r", encoding="utf-8") as f:
                return json.load(f), plain_path
        except Exception as e:
            print(f"Error reading {plain_path}: {e}")
            
    return None, None


def find_cached_response_file(event_id: str, cache_dir: str = None):
    """
    Searches for response_{event_id}.json.gz or response_{event_id}.json
    across pikkit_db/clean, ~/tmp/pikkit_db_clean, and cache_dir.
    Returns existing file path or None.
    """
    search_dirs = [
        os.path.abspath("pikkit_db/clean"),
        os.path.expanduser("~/tmp/pikkit_db_clean"),
    ]
    if cache_dir:
        search_dirs.append(cache_dir)
        
    for sdir in search_dirs:
        for fname in (f"response_{event_id}.json.gz", f"response_{event_id}.json"):
            full_p = os.path.join(sdir, fname)
            if os.path.exists(full_p) and os.path.getsize(full_p) > 0:
                return full_p
    return None


def estimate_cfb_week(date_val, sport: str = "ncaafb") -> str:
    """
    Estimates the College Football (NCAAFB) or NFL week number (1..18) from a date string or week input.
    CFB Week 1 spans through the Tuesday following Labor Day (first Monday in September).
    NFL Week 1 starts the Thursday after Labor Day and spans through the following Monday night.
    """
    s = str(date_val).strip()
    if s.isdigit() and 1 <= int(s) <= 25:
        return str(int(s))
    try:
        from datetime import datetime, date, timedelta
        dt = datetime.strptime(s, "%Y-%m-%d").date()
        
        # Labor Day is the first Monday in September
        d_sept1 = date(dt.year, 9, 1)
        days_to_monday = (0 - d_sept1.weekday()) % 7
        labor_day = d_sept1 + timedelta(days=days_to_monday)
        tuesday_after_labor_day = labor_day + timedelta(days=1)
        
        sport_lower = (sport or "").lower().strip()
        if sport_lower == "nfl":
            # NFL Week 1 starts the Thursday after Labor Day and ends the following Monday night (7 days after Labor Day)
            if dt <= labor_day + timedelta(days=7):
                return "1"
            diff = (dt - labor_day).days
            return str(min(1 + ((diff - 1) // 7), 18))
        else:
            if dt <= tuesday_after_labor_day:
                return "1"
            diff = (dt - tuesday_after_labor_day).days
            return str(min(2 + (diff // 7), 18))
    except Exception:
        return "1"


def fetch_all_events(session_id: str, date_str: str, offset: int = 0):
    """
    Fetches the list of all events for all sports for a given date.
    Returns the decrypted JSON containing leagues and events.
    """
    url = "https://prod-website.pikkit.app/events/all"
    
    headers = {
        "Authorization": session_id,
        "Origin": "https://app.pikkit.com",
        "Referer": "https://app.pikkit.com/",
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
    }
    
    params = {
        "query_date": date_str,
        "league_offset": offset
    }

    print(f"Fetching all events for {date_str} (offset {offset})...")
    response = requests.get(url, headers=headers, params=params)
    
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
    
    print(f"Fetching data for event: {event_id}...")
    response = requests.get(url, headers=headers)
    
    if response.status_code == 200:
        encrypted_response = response.text.strip('\"')
        return decrypt_pikkit_payload(encrypted_response)
    else:
        print(f"Failed to fetch event data: HTTP {response.status_code}")
        return None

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
    parser.add_argument('--sport', type=str, help="Filter to specific sport (e.g. ncaafb, nfl, mlb)")
    parser.add_argument('--week', type=str, help="Specific week number (1..18) or range (e.g. 1-15) for football")
    parser.add_argument('--start_date', type=str, help="Start date in YYYY-MM-DD format (or week number for football)")
    parser.add_argument('--end_date', type=str, help="End date in YYYY-MM-DD format (defaults to yesterday)")
    parser.add_argument('--today', action='store_true', help="Fetch only today's data and omit the event ID column")
    parser.add_argument('--append', action='store_true', help="Append to splits files instead of overwriting")
    parser.add_argument('--refresh_events', '--refresh-events', dest='refresh_events', action='store_true', help="Force re-fetching the daily events list from the API instead of using cached files")
    args = parser.parse_args()
    
    if not args.start_date and not args.today and not args.week:
        parser.error("Either --start_date, --week, or --today must be provided.")
        
    # 1. Provide your Session ID
    load_dotenv()
    session_id = os.environ.get("PIKKIT_SESSION_ID", "6a13c476e4196d0e9023b741")
    
    # 2. Setup date range
    dates_to_process = []
    if args.week:
        if '-' in args.week:
            s_w, e_w = args.week.split('-')
            dates_to_process = [str(w) for w in range(int(s_w), int(e_w) + 1)]
        else:
            dates_to_process = [args.week.strip()]
    elif args.today:
        start_date = datetime.now().date()
        dates_to_process = [start_date.strftime("%Y-%m-%d")]
    else:
        if args.start_date and args.start_date.isdigit() and int(args.start_date) <= 25:
            s_w = int(args.start_date)
            e_w = int(args.end_date) if (args.end_date and args.end_date.isdigit()) else s_w
            dates_to_process = [str(w) for w in range(s_w, e_w + 1)]
        else:
            if args.end_date:
                end_date = datetime.strptime(args.end_date, "%Y-%m-%d").date()
            else:
                end_date = (datetime.now() - timedelta(days=1)).date()
                
            start_date = datetime.strptime(args.start_date, "%Y-%m-%d").date()
            current_date = start_date
            while current_date <= end_date:
                dates_to_process.append(current_date.strftime("%Y-%m-%d"))
                current_date += timedelta(days=1)
        
    repo_dir = os.path.dirname(os.path.abspath(__file__))
    clean_dir = os.path.join(repo_dir, "pikkit_db", "clean")
    os.makedirs(clean_dir, exist_ok=True)
    cleared_leagues = set()
    
    # Tarfile cache setup
    tar_path = os.path.expanduser("~/tmp/pikkit_response.tar.gz")
    cache_dir = None
    if os.path.exists(tar_path):
        print(f"Extracting tar archive {tar_path} to temporary cache. This may take a moment...")
        cache_dir = tempfile.mkdtemp()
        
        def cleanup():
            shutil.rmtree(cache_dir, ignore_errors=True)
        atexit.register(cleanup)
        
        with tarfile.open(tar_path, "r:*") as tar:
            tar.extractall(path=cache_dir)
    for date_str in dates_to_process:
        
        events_file_base = os.path.join(clean_dir, f"pikkit_all_{date_str}.json")
        if args.refresh_events:
            days_events, found_events_file = None, None
        else:
            days_events, found_events_file = load_json_or_gz(events_file_base)
        
        # 1. Fetch or Load all pages for the day
        if not days_events:
            days_events = []
            offset = 0
            while offset is not None and offset >= 0:
                data = fetch_all_events(session_id, date_str, offset)
                if not data:
                    break
                days_events.append(data)
                offset = data.get("league_offset")
                if offset is None:
                    break
            # Save the list as a gzipped JSON array
            if days_events:
                save_gzipped_json(f"{events_file_base}.gz", days_events)
        else:
            print(f"Loaded all events list for {date_str} from cache: {found_events_file}")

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
                        
                        cached_file = find_cached_response_file(event_id, cache_dir)
                        
                        # In append mode: If already cached, skip it entirely (already exported to CSV)
                        if args.append and cached_file:
                            print(f"[{league_name.upper()}] Event {event_id} already cached ({cached_file}) - skipping...")
                            continue
                        
                        event_data = None
                        if cached_file:
                            print(f"[{league_name.upper()}] Loading {event_id} from cache: {cached_file}...")
                            event_data, _ = load_json_or_gz(cached_file)
                        
                        # If not in cache, fallback to the API
                        if not event_data:
                            event_data = fetch_event_foryou(event_id, session_id)
                            # 10 second delay between API calls to prevent rate limiting
                            time.sleep(10)
                            if event_data:
                                save_gzipped_json(f"pikkit_db/clean/response_{event_id}.json.gz", event_data)
                            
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
                                
                                csv_filename = os.path.join(clean_dir, f"pikkit_{league_name_from_event}.csv")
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
                            except Exception as e:
                                print(f"Error extracting event {event_id}: {e}")
                                continue
        current_date += timedelta(days=1)
        
    print(f"\nAll done! Extracted all sports to pikkit_db/clean/ directory.")
