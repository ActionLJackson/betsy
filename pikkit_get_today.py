#!/usr/bin/env python3
import base64
import hashlib
import json
import requests
import os
import time
import tarfile
import tempfile
import shutil
import atexit
import argparse
import subprocess
import csv
import gzip
from datetime import datetime
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend
from pikkit_alert_helper import send_pikkit_403_slack_alert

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


def normalize_dict_or_list(data):
    """
    Ensures data is a dictionary. If data is a list (e.g. F1 or non-standard sports market arrays),
    it converts it into a key-indexed dictionary where possible; otherwise returns an empty dictionary.
    """
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        converted = {}
        for item in data:
            if isinstance(item, dict):
                for k in ("spread", "total", "moneyline"):
                    if k in item:
                        converted[k] = item[k]
                m_key = item.get("key") or item.get("name") or item.get("type") or item.get("market")
                if m_key in ("spread", "total", "moneyline"):
                    converted[m_key] = item
        return converted
    return {}


def decrypt_pikkit_payload(response_text: str) -> dict:
    """
    Decrypts a payload returned by the Pikkit API.
    Sometimes the API returns plain JSON, and sometimes it's encrypted with AES.
    """
    if not response_text:
        return {}
        
    try:
        return json.loads(response_text)
    except json.JSONDecodeError:
        pass # Not plain JSON, proceed to decryption
        
    try:
        response_text = response_text.strip('\"')
        encrypted_bytes = base64.b64decode(response_text)
        
        if encrypted_bytes[:8] != b'Salted__':
            raise ValueError("Invalid payload: Missing 'Salted__' prefix and not valid JSON")
            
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
    
    if response.status_code == 200:
        encrypted_response = response.text.strip('\"')
        return decrypt_pikkit_payload(encrypted_response)
    elif response.status_code == 403:
        if send_pikkit_403_slack_alert("pikkit_get_today.py", f"Failed fetching event list for {date_str}: HTTP 403 Forbidden"):
            new_session_id = os.environ.get("PIKKIT_SESSION_ID", session_id)
            headers["Authorization"] = new_session_id
            retry_res = requests.get(url, headers=headers, params=params)
            if retry_res.status_code == 200:
                return decrypt_pikkit_payload(retry_res.text.strip('\"'))
        print(f"Failed to fetch event list: HTTP 403 Forbidden")
        return None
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
    elif response.status_code == 403:
        if send_pikkit_403_slack_alert("pikkit_get_today.py", f"Failed fetching event {event_id}: HTTP 403 Forbidden"):
            new_session_id = os.environ.get("PIKKIT_SESSION_ID", session_id)
            headers["Authorization"] = new_session_id
            retry_res = requests.get(url, headers=headers)
            if retry_res.status_code == 200:
                return decrypt_pikkit_payload(retry_res.text.strip('\"'))
        print(f"Failed to fetch event data: HTTP 403 Forbidden")
        return None
    else:
        print(f"Failed to fetch event data: HTTP {response.status_code}")
        return None

def write_md_headers_if_needed(md_filename):
    if not os.path.exists(md_filename) or os.path.getsize(md_filename) == 0:
        with open(md_filename, 'w') as f:
            header = [
                'Game Date', 'Sport League', 'Home Team Name', 'Road/Away Team Name', 
                'Home Team Score', 'Road/Away Team Score',
                'Closing Spread Line (Home)', 'Closing Total Line (Over/Under)',
                'Total Money Wagered (All Bets)', 'Total Number of Bets Placed', 
                'Home Moneyline Cash Handle ($)', 'Home Moneyline Number of Bets', 
                'Home Moneyline Bet % (Tickets)', 'Home Moneyline Handle % (Cash)',
                'Home Spread Cash Handle ($)', 'Home Spread Number of Bets', 
                'Home Spread Bet % (Tickets)', 'Home Spread Handle % (Cash)',
                'Over Total Cash Handle ($)', 'Over Total Number of Bets', 
                'Over Total Bet % (Tickets)', 'Over Total Handle % (Cash)',
                'Line Movement: Total Change (%)', 'Line Movement: Spread Change (%)', 'Line Movement: Moneyline Change (%)'
            ]
            f.write("| " + " | ".join(header) + " |\n")
            f.write("|" + "|".join(["---" for _ in header]) + "|\n")

def get_row_list_for_csv(csv_filename, row_dict):
    if os.path.exists(csv_filename) and os.path.getsize(csv_filename) > 0:
        with open(csv_filename, 'r') as f:
            header_line = f.readline().strip()
            headers = [h.strip() for h in header_line.split(',')]
    else:
        headers = [
            'event_id', 'date', 'sport', 'home_team', 'road_team', 'home_points', 'road_points',
            'spread', 'total_line', 'moneyline_home_line',
            'total_wagered', 'num_picks', 'home_handle', 'home_bets', 'home_bet_pct', 'home_handle_pct',
            'home_spread_handle', 'home_spread_bets', 'home_spread_bet_pct', 'home_spread_handle_pct',
            'over_total_handle', 'over_total_bets', 'over_total_bet_pct', 'over_total_handle_pct',
            'lm_total_change', 'lm_spread_change', 'lm_ml_change', 'is_final'
        ]
    
    row_list = []
    for h in headers:
        val = row_dict.get(h)
        if val is None:
            if h == 'home_moneyline_close':
                val = row_dict.get('moneyline_home_line')
            elif h == 'moneyline_home_line':
                val = row_dict.get('home_moneyline_close')
        row_list.append(val if val is not None else "")
    return row_list

def write_csv_headers_if_needed(csv_filename):
    if not os.path.exists(csv_filename) or os.path.getsize(csv_filename) == 0:
        with open(csv_filename, 'w', newline='') as f:
            writer = csv.writer(f)
            header = [
                'event_id', 'date', 'sport', 'home_team', 'road_team', 'home_points', 'road_points',
                'spread', 'total_line', 'moneyline_home_line',
                'total_wagered', 'num_picks', 'home_handle', 'home_bets', 'home_bet_pct', 'home_handle_pct',
                'home_spread_handle', 'home_spread_bets', 'home_spread_bet_pct', 'home_spread_handle_pct',
                'over_total_handle', 'over_total_bets', 'over_total_bet_pct', 'over_total_handle_pct',
                'lm_total_change', 'lm_spread_change', 'lm_ml_change', 'is_final'
            ]
            writer.writerow(header)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fetch Pikkit today data")
    parser.add_argument("--import_db", action="store_true", help="Call import_to_pgsql.py for each sport after extraction")
    parser.add_argument("--ignore_sports", type=str, default="golf", help="Comma-separated list of sports to ignore (default: golf)")
    parser.add_argument("--dry-run", "--dry_run", dest="dry_run", action="store_true", help="Only use cache, do not pull new events from API")
    parser.add_argument("--fill_online", "--fill_online", dest="fill_online", action="store_true", help="If cache misses, pull from online")
    parser.add_argument("--append", action="store_true", help="Append to splits files instead of overwriting")
    parser.add_argument("--no-cache", "--no_cache", dest="no_cache", action="store_true", help="Force fetching data online even if cache file exists")
    parser.add_argument("--delay", type=float, default=8.0, help="Delay in seconds between API requests (default: 8.0s)")

    args = parser.parse_args()

    ignore_sports = set(s.strip().lower() for s in args.ignore_sports.split(',') if s.strip())

    # 1. Provide your Session ID
    load_dotenv()
    session_id = os.environ.get("PIKKIT_SESSION_ID", "6a13c476e4196d0e9023b741")   # 2. Setup date to TODAY
    current_date = datetime.now().date()
    date_str = current_date.strftime("%Y-%m-%d")
        
    os.makedirs("/Users/joe/git/betsy/todays_splits", exist_ok=True)
    os.makedirs("/Users/joe/git/betsy/pikkit_splits", exist_ok=True)
    
    # Tarfile cache setup
    tar_path = os.path.join("/Users/joe", "/tmp/pikkit_response.tar.gz")
    cache_dir = None
    if os.path.exists(tar_path) and args.dry_run:
        print(f"Extracting tar archive {tar_path} to temporary cache. This may take a moment...")
        cache_dir = tempfile.mkdtemp()
        
        def cleanup():
            shutil.rmtree(cache_dir, ignore_errors=True)
        atexit.register(cleanup)
        
        with tarfile.open(tar_path, "r:*") as tar:
            tar.extractall(path=cache_dir)
        print("Tar archive extraction complete.")
        print(f"Cache directory: {cache_dir}")
        
    offset = 0
    extracted_leagues = set()
    events_file = f"./pikkit_splits/pikkit_events_{date_str}.json.gz"
    
    all_data = []
    if os.path.exists(events_file) and not args.no_cache:
        print(f"Loading cached events from {events_file}...")
        with gzip.open(events_file, 'rt', encoding='utf-8') as f:
            all_data = json.load(f)
    else: 
        while True:
            data = fetch_all_events(session_id, date_str, offset)
            if not data or "leagues" not in data:
                break
            all_data.append(data)
            offset = data.get("league_offset")
            if not offset:
                break
                
        # Save cache
        with gzip.open(events_file, 'wt', encoding='utf-8') as f:
            json.dump(all_data, f)

    cleared_leagues = set()
    for data in all_data:
        leagues = data.get("leagues", [])
        if not leagues:
            continue
        
        # TODO: 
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
                        
                    if league_name in ignore_sports:
                        continue
                    event_data = None
                    # Check local cache first
                    cached_file = f"pikkit_splits/response_{event_id}.json"
                    if os.path.exists(cached_file) and not args.no_cache:
                        try:
                            print(f"[{league_name.upper()}] Loading {event_id} from local cache...")
                            with open(cached_file, 'r') as f:
                                event_data = json.load(f)
                        except Exception as cache_ex:
                            print(f"Failed to load cached file for {event_id}: {cache_ex}")
                            event_data = None
                    
                    # If not in cache, fallback to the API
                    if not event_data:
                        if args.dry_run and not args.fill_online:
                            print(f"[{league_name.upper()}] Skipping {event_id} (not in cache, --dry-run active)")
                            continue
                        event_data = fetch_event_foryou(event_id, session_id)
                        # Only sleep if we actually hit the API
                        time.sleep(args.delay)
                        
                        
                    if event_data:
                        with open(f"pikkit_splits/response_{event_id}.json", "w") as f:
                            json.dump(event_data, f, indent=4)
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
                        
                        home_team = event_info.get('home', {}).get('full', '')
                        road_team = event_info.get('away', {}).get('full', '')
                        
                        # Final verification of league name from the actual event
                        league_name_from_event = event_info.get('league', {}).get('short', league_name).lower()
                        sport_obj = event_info.get('sport') or {}
                        if isinstance(sport_obj, dict):
                            sport_name = (sport_obj.get('short') or sport_obj.get('key') or sport_obj.get('name') or '').lower()
                        else:
                            sport_name = str(sport_obj).lower()
                        
                        skip_sports = {'f1', 'formula1', 'formula 1', 'motorsport', 'auto_racing', 'racing', 'golf', 'pga', 'liv'}
                        if league_name_from_event in skip_sports or sport_name in skip_sports:
                            print(f"Skipping {league_name_from_event.upper() or sport_name.upper()} event: {event_id}")
                            continue
                        
                        md_filename = f"/Users/joe/git/betsy/todays_splits/pikkit_{league_name_from_event}.md"
                        short_md_filename = f"/Users/joe/git/betsy/todays_splits/{league_name_from_event}.md"
                        csv_filename = f"/Users/joe/git/betsy/pikkit_splits/pikkit_{league_name_from_event}.csv"
                        short_csv_filename = f"/Users/joe/git/betsy/pikkit_splits/{league_name_from_event}.csv"
                        
                        if league_name_from_event not in cleared_leagues:
                            if not args.append:
                                for fname in (md_filename, short_md_filename, csv_filename, short_csv_filename):
                                    if os.path.exists(fname):
                                        try:
                                            os.remove(fname)
                                        except Exception as e:
                                            print(f"Error removing {fname}: {e}")
                            cleared_leagues.add(league_name_from_event)
                        
                        write_md_headers_if_needed(md_filename)
                        write_md_headers_if_needed(short_md_filename)
                        
                        print(f"Extracting Data: {road_team} @ {home_team} ({league_name_from_event.upper()})")
                        
                        home_score_raw = (event_context.get('home') or {}).get('score')
                        road_score_raw = (event_context.get('away') or {}).get('score')
                        home_points = home_score_raw if home_score_raw is not None else ""
                        road_points = road_score_raw if road_score_raw is not None else ""
                        
                        community = normalize_dict_or_list(event_data.get('community'))
                        total_wagered = community.get('total_wagered', 0)
                        num_bets = community.get('num_picks', 0)
                        
                        breakdowns = normalize_dict_or_list(community.get('breakdowns'))
                        
                        # Moneyline
                        moneyline = normalize_dict_or_list(breakdowns.get('moneyline'))
                        home_ml = normalize_dict_or_list(moneyline.get('home'))
                        home_handle = home_ml.get('handle', 0)
                        home_bets = home_ml.get('bets', 0)
                        home_bet_pct = str(int(home_ml.get('bet_pct', 0)*100))
                        home_handle_pct = str(int(home_ml.get('handle_pct', 0)*100))

                        # Spread
                        spread = normalize_dict_or_list(breakdowns.get('spread'))
                        home_spread = normalize_dict_or_list(spread.get('home'))
                        home_spread_handle = home_spread.get('handle', 0)
                        home_spread_bets = home_spread.get('bets', 0)
                        home_spread_bet_pct = str(int(home_spread.get('bet_pct', 0)*100))
                        home_spread_handle_pct = str(int(home_spread.get('handle_pct', 0)*100))

                        # Total
                        totals = normalize_dict_or_list(breakdowns.get('total'))
                        over_total = normalize_dict_or_list(totals.get('over'))
                        over_total_handle = over_total.get('handle', 0)
                        over_total_bets = over_total.get('bets', 0)
                        over_total_bet_pct = str(int(over_total.get('bet_pct', 0)*100))
                        over_total_handle_pct = str(int(over_total.get('handle_pct', 0)*100))
                        
                        line_movement = normalize_dict_or_list(event_data.get('line_movement'))
                        lm_total_change = normalize_dict_or_list(line_movement.get('total')).get('change', 0)
                        lm_spread_change = normalize_dict_or_list(line_movement.get('spread')).get('change', 0)
                        lm_ml_change = normalize_dict_or_list(line_movement.get('moneyline')).get('change', 0)
                        
                        # Extract spread, total_line, and moneyline from odds or closing_line or breakdowns
                        lines_source = event_data.get('closing_line') or event_data.get('odds') or []
                        if not isinstance(lines_source, list):
                            lines_source = [lines_source] if isinstance(lines_source, dict) else []
                        spread_line = None
                        total_line = None
                        moneyline_home_line = None

                        for cl in lines_source:
                            if isinstance(cl, dict) and cl.get("key") == "full":
                                odds_dict = normalize_dict_or_list(cl.get("odds"))
                                
                                # Spread
                                home_spread_obj = normalize_dict_or_list((odds_dict.get("spread") or {}).get("home"))
                                if home_spread_obj.get("value") is not None:
                                    spread_line = home_spread_obj.get("value")
                                    
                                # Total
                                over_total_obj = normalize_dict_or_list((odds_dict.get("total") or {}).get("over"))
                                if over_total_obj.get("value") is not None:
                                    total_line = over_total_obj.get("value")
                                    
                                # Moneyline
                                home_ml_obj = normalize_dict_or_list((odds_dict.get("moneyline") or {}).get("home"))
                                if home_ml_obj.get("value") is not None:
                                    moneyline_home_line = home_ml_obj.get("value")
                                elif home_ml_obj.get("odds") is not None:
                                    dec = home_ml_obj.get("odds")
                                    if dec and isinstance(dec, (int, float)) and dec > 1.0:
                                        moneyline_home_line = int(round((dec - 1.0) * 100)) if dec >= 2.0 else int(round(-100.0 / (dec - 1.0)))
                                break

                        # Fallback to breakdowns if lines are still missing
                        if spread_line is None or total_line is None or moneyline_home_line is None:
                            community = normalize_dict_or_list(event_data.get('community'))
                            breakdowns = normalize_dict_or_list(community.get('breakdowns'))
                            if spread_line is None:
                                sp_obj = normalize_dict_or_list((breakdowns.get('spread') or {}).get('home'))
                                spread_line = sp_obj.get('value') if sp_obj.get('value') is not None else sp_obj.get('line')
                            if total_line is None:
                                tot_obj = normalize_dict_or_list((breakdowns.get('total') or {}).get('over'))
                                total_line = tot_obj.get('value') if tot_obj.get('value') is not None else tot_obj.get('line')
                            if moneyline_home_line is None:
                                ml_obj = normalize_dict_or_list((breakdowns.get('moneyline') or {}).get('home'))
                                if ml_obj.get('value') is not None:
                                    moneyline_home_line = ml_obj.get('value')
                                elif ml_obj.get('line') is not None:
                                    moneyline_home_line = ml_obj.get('line')
                                elif ml_obj.get('odds') is not None:
                                    dec = ml_obj.get('odds')
                                    if dec and isinstance(dec, (int, float)) and dec > 1.0:
                                        moneyline_home_line = int(round((dec - 1.0) * 100)) if dec >= 2.0 else int(round(-100.0 / (dec - 1.0)))

                        spread_line = "" if spread_line is None else spread_line
                        total_line = "" if total_line is None else total_line
                        moneyline_home_line = "" if moneyline_home_line is None else moneyline_home_line
                        
                        csv_filename = f"/Users/joe/git/betsy/pikkit_splits/pikkit_{league_name_from_event}.csv"
                        short_csv_filename = f"/Users/joe/git/betsy/pikkit_splits/{league_name_from_event}.csv"
                        
                        write_csv_headers_if_needed(csv_filename)
                        write_csv_headers_if_needed(short_csv_filename)
                        
                        event_status = (info.get('status') or '').lower()
                        is_final_game = (event_status in ('closed', 'final'))
                        
                        row_dict = {
                            'event_id': event_id,
                            'date': event_date_ts,
                            'sport': league_name_from_event.upper(),
                            'home_team': home_team,
                            'road_team': road_team,
                            'home_points': home_points,
                            'road_points': road_points,
                            'spread': spread_line,
                            'total_line': total_line,
                            'moneyline_home_line': moneyline_home_line,
                            'home_moneyline_close': moneyline_home_line,
                            'total_wagered': total_wagered,
                            'num_picks': num_bets,
                            'home_handle': home_handle,
                            'home_bets': home_bets,
                            'home_bet_pct': home_bet_pct,
                            'home_handle_pct': home_handle_pct,
                            'home_spread_handle': home_spread_handle,
                            'home_spread_bets': home_spread_bets,
                            'home_spread_bet_pct': home_spread_bet_pct,
                            'home_spread_handle_pct': home_spread_handle_pct,
                            'over_total_handle': over_total_handle,
                            'over_total_bets': over_total_bets,
                            'over_total_bet_pct': over_total_bet_pct,
                            'over_total_handle_pct': over_total_handle_pct,
                            'lm_total_change': lm_total_change,
                            'lm_spread_change': lm_spread_change,
                            'lm_ml_change': lm_ml_change,
                            'is_final': 'true' if is_final_game else 'false'
                        }
                        row = get_row_list_for_csv(csv_filename, row_dict)
                        
                        row_str = [str(x) for x in row]
                        for m_fn in (md_filename, short_md_filename):
                            with open(m_fn, 'a') as f:
                                f.write("| " + " | ".join(row_str) + " |\n")
                            
                        for c_fn in (csv_filename, short_csv_filename):
                            with open(c_fn, 'a', newline='') as f:
                                writer = csv.writer(f)
                                writer.writerow(row)
                            
                        extracted_leagues.add(league_name_from_event)
                            
                    # #Sleep to avoid rate limiting
                    # time.sleep(7)
    print(f"\\nAll done! Extracted today's sports to todays_splits/ and pikkit_splits/ directories.")

    if args.import_db:
        print("\nStarting database imports...")
        for league in extracted_leagues:
            print(f"Running import_to_pgsql.py for {league}...")
            subprocess.run(["python3", "import_to_pgsql.py", "--sport", league], cwd="/Users/joe/git/betsy/pikkit_splits")
        print("Database imports complete.")
