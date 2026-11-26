#!/usr/bin/env python3
import argparse
import base64
import csv
from datetime import datetime, timedelta, date
import gzip
import hashlib
import json
import os
import requests
import subprocess
import sys
import time
import shutil

from cryptography import utils
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend
from pikkit_alert_helper import send_pikkit_403_slack_alert
from pikkit_lock import pikkit_lock, PikkitLockBusy, PikkitLockTimeout, enforce_pikkit_rate_limit
from pikkit_lines_helper import extract_pikkit_spread, extract_pikkit_total
from pikkit_cache import find_cached_response, save_cached_response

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

load_dotenv()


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


def decimal_to_american(dec):
    if dec is None:
        return None
    try:
        dec = float(dec)
        if dec <= 1.0:
            return None
        if dec >= 2.0:
            return int(round((dec - 1.0) * 100.0))
        else:
            return int(round(-100.0 / (dec - 1.0)))
    except (ValueError, TypeError):
        return None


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


def get_pikkit_headers(session_id: str | None = None) -> dict:
    """Constructs complete browser headers to prevent HTTP 403 Forbidden from Pikkit API."""
    active_session_id = os.environ.get("PIKKIT_SESSION_ID") or session_id or "964ff20b8978c5bc17d14cf2"
    return {
        "Authorization": active_session_id,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://app.pikkit.com",
        "Referer": "https://app.pikkit.com/",
        "Sec-Ch-Ua": '"Chromium";v="152", "Not?A_Brand";v="24", "Google Chrome";v="152"',
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": '"macOS"',
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "cross-site",
        "Priority": "u=1, i",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    }


def fetch_event_list(session_id: str, date_str: str, sport: str, utc_hour_offset: int = -4, retries: int = 5, retry_delay: float = 5.0):
    """
    Fetches the complete list of events (games) for a given date or estimated week by paginating offsets.
    Returns the decrypted list of all events. Handles HTTP 429 rate limits with retries.
    """
    url = "https://prod-website.pikkit.app/league/events"
    headers = get_pikkit_headers(session_id)
    
    sport_lower = (sport or "").lower().strip()
    if sport_lower in ("cfb", "ncaaf", "ncaafb", "college_football"):
        api_league = "ncaafb"
    elif sport_lower in ("cbb", "ncaab", "ncaam", "college_basketball"):
        api_league = "ncaam"
    else:
        api_league = sport
    api_date_param = date_str

    # When querying football (ncaafb/nfl), Pikkit uses numerical week numbers ('1', '2', '3'...)
    if api_league in ("ncaafb", "nfl"):
        api_date_param = estimate_cfb_week(date_str, sport=api_league)

    all_events = []
    seen_ids = set()
    offset = 0
    
    print(f"Fetching complete event list for {date_str} (league={api_league}, date/week={api_date_param})...")
    while True:
        params = {
            "league": api_league,
            "date": api_date_param,
            "utc_hour_offset": utc_hour_offset,
            "offset": offset
        }
        
        batch = None
        for attempt in range(retries):
            try:
                enforce_pikkit_rate_limit(min_interval=2.0)
                headers = get_pikkit_headers(session_id)
                response = requests.get(url, headers=headers, params=params)
                if response.status_code == 200:
                    encrypted_response = response.text.strip('\"')
                    batch = decrypt_pikkit_payload(encrypted_response)
                    break
                elif response.status_code == 403:
                    if send_pikkit_403_slack_alert("pikkit_get_league.py", f"Failed fetching event list for {date_str}: HTTP 403 Forbidden"):
                        new_session_id = os.environ.get("PIKKIT_SESSION_ID", session_id)
                        headers = get_pikkit_headers(new_session_id)
                        enforce_pikkit_rate_limit()
                        retry_res = requests.get(url, headers=headers, params=params)
                        if retry_res.status_code == 200:
                            batch = decrypt_pikkit_payload(retry_res.text.strip('\"'))
                            break
                    print(f"Failed to fetch event list: HTTP 403 Forbidden", file=sys.stderr)
                    return all_events if all_events else None
                elif response.status_code == 429:
                    wait_time = retry_delay * (2 ** attempt)
                    print(f"Rate limited (HTTP 429) at offset {offset}. Retrying in {wait_time:.1f}s (attempt {attempt + 1}/{retries})...", file=sys.stderr)
                    time.sleep(wait_time)
                else:
                    print(f"Failed to fetch event list: HTTP {response.status_code}", file=sys.stderr)
                    break
            except requests.RequestException as exc:
                if attempt == retries - 1:
                    print(f"Request error fetching event list: {exc}", file=sys.stderr)
                    break
                time.sleep(retry_delay)
                
        if not batch or not isinstance(batch, list) or len(batch) == 0:
            break
            
        new_count = 0
        for item in batch:
            eid = item.get('_id')
            if eid and eid not in seen_ids:
                seen_ids.add(eid)
                all_events.append(item)
                new_count += 1
                
        if new_count == 0:
            break
        offset += len(batch)
        time.sleep(2.0)
        
    print(f"   -> Retrieved {len(all_events)} total events for {date_str}.")
    return all_events


def extract_events_from_daily_cache(daily_file: str, sport: str):
    """Extracts events matching sport/league from a cached daily events/all payload."""
    sport_lower = (sport or "").lower().strip()
    aliases = {
        "ncaafb": ["cfb", "ncaaf", "ncaafb", "college_football", "college football", "american football"],
        "cfb": ["cfb", "ncaaf", "ncaafb", "college_football", "college football", "american football"],
        "nfl": ["nfl"],
        "nba": ["nba"],
        "ncaab": ["ncaam", "ncaab", "cbb", "college_basketball", "college basketball"],
        "ncaam": ["ncaam", "ncaab", "cbb", "college_basketball", "college basketball"],
        "cbb": ["ncaam", "ncaab", "cbb", "college_basketball", "college basketball"],
        "mlb": ["mlb", "baseball"],
        "nhl": ["nhl", "hockey"],
        "wnba": ["wnba"],
    }
    match_targets = aliases.get(sport_lower, [sport_lower])

    try:
        with gzip.open(daily_file, 'rt', encoding='utf-8') as f:
            data = json.load(f)
    except Exception as e:
        print(f"Error reading {daily_file}: {e}")
        return []

    extracted = []
    seen_ids = set()
    pages = data if isinstance(data, list) else [data]
    for page in pages:
        if not isinstance(page, dict):
            continue
        for league in page.get("leagues", []):
            if not isinstance(league, list):
                continue
            for item in league:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "event" and "value" in item:
                    val = item["value"]
                    eid = val.get("_id")
                    if not eid or eid in seen_ids:
                        continue
                    e_info = val.get("event_info", {})
                    sp_obj = e_info.get("sport") or {}
                    sp_name = (sp_obj.get("short") or sp_obj.get("key") or sp_obj.get("name") or "").lower()
                    l_obj = e_info.get("league") or {}
                    l_name = (l_obj.get("short") or l_obj.get("key") or l_obj.get("name") or "").lower()
                    if any(a in sp_name or a in l_name for a in match_targets):
                        seen_ids.add(eid)
                        extracted.append(item)
    return extracted


def fetch_event_foryou(event_id: str, session_id: str, timeout: int = 30, retries: int = 5, retry_delay: float = 8.0, delay: float = 5.0):
    """
    Fetches the specific event data, including % bets and % tickets. Handles HTTP 429 rate limits with retries.
    Always sleeps `delay` seconds (default 5.0s) after each request to prevent rate limiting.
    """
    url = f"https://prod-website.pikkit.app/event/foryou/{event_id}"
    headers = get_pikkit_headers(session_id)
    
    print(f"Fetching data for event: {event_id}...")
    result = None
    for attempt in range(retries):
        try:
            enforce_pikkit_rate_limit(min_interval=delay)
            headers = get_pikkit_headers(session_id)
            response = requests.get(url, headers=headers, timeout=timeout)
            if response.status_code == 200:
                encrypted_response = response.text.strip('\"')
                result = decrypt_pikkit_payload(encrypted_response)
                break
            elif response.status_code == 403:
                if send_pikkit_403_slack_alert("pikkit_get_league.py", f"Failed fetching event {event_id}: HTTP 403 Forbidden"):
                    new_session_id = os.environ.get("PIKKIT_SESSION_ID", session_id)
                    headers = get_pikkit_headers(new_session_id)
                    enforce_pikkit_rate_limit()
                    retry_res = requests.get(url, headers=headers, timeout=timeout)
                    if retry_res.status_code == 200:
                        result = decrypt_pikkit_payload(retry_res.text.strip('\"'))
                        break
                print(f"Failed to fetch event data: HTTP 403 Forbidden", file=sys.stderr)
                break
            elif response.status_code == 429:
                wait_time = retry_delay * (2 ** attempt)
                print(f"Rate limited (HTTP 429) fetching {event_id}. Retrying in {wait_time:.1f}s (attempt {attempt + 1}/{retries})...", file=sys.stderr)
                time.sleep(wait_time)
            else:
                print(f"Failed to fetch event data: HTTP {response.status_code}", file=sys.stderr)
                break
        except requests.RequestException as exc:
            if attempt == retries - 1:
                print(f"Request error fetching event {event_id}: {exc}", file=sys.stderr)
                break
            time.sleep(retry_delay)
            
    time.sleep(delay)
    return result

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

def find_cached_response_file(event_id: str):
    """
    Searches for response_{event_id}.json.gz or response_{event_id}.json
    across pikkit_db/clean, ~/tmp/pikkit_db_clean, pikkit_splits, and archives.
    Returns (data, file_path) or (None, None).
    """
    return find_cached_response(event_id)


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


def event_timestamp(info, fallback_date):
    start_time = info.get('start_time')
    if not start_time:
        return fallback_date
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        start_utc = datetime.fromisoformat(start_time.replace('Z', '+00:00'))
        start_eastern = start_utc.astimezone(ZoneInfo('America/New_York'))
        return start_eastern.strftime('%Y-%m-%d %H:%M:00')
    except (TypeError, ValueError) as exc:
        print(f"Error parsing start_time {start_time}: {exc}")
        return fallback_date

def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Fetch and decrypt Pikkit events.")
    parser.add_argument('--append', action='store_true', help="Append to the CSV without overwriting or writing headers")
    parser.add_argument('--sport', type=str, required=True, help="Sport/league to fetch data for (e.g., ncaab, tennis, nba, ncaafb)")
    parser.add_argument('--week', type=str, help="Specific week number (1..18) or range (e.g. 1-15) for football")
    parser.add_argument('--start_date', type=str, help="Start date in YYYY-MM-DD format (or week number for football)")
    parser.add_argument('--end_date', type=str, help="End date in YYYY-MM-DD format (defaults to yesterday)")
    parser.add_argument('--today', action='store_true', help="Fetch only today's data")
    parser.add_argument('--tom', '--tomorrow', dest='tom', action='store_true', help="Fetch only tomorrow's data")
    parser.add_argument('--cached', action='store_true', help="Use cached response if it exists rather than pulling from the website")
    parser.add_argument('--clean', action='store_true', help="Output directly to pikkit_db/clean/ (matching pikkit_get_all)")
    parser.add_argument('--delay', type=float, default=10.0, help="Delay in seconds between API requests to prevent bans (default: 5.0s)")
    parser.add_argument('--refresh_events', '--refresh-events', dest='refresh_events', action='store_true', help="Force re-fetching the daily events list from the API instead of using cached files")
    parser.add_argument('--force', '--force-refresh', dest='force', action='store_true', help="Force re-fetching each individual game's split data from the API instead of using cached response files")
    parser.add_argument('--db-dry-run', '--db_dry_run', dest='db_dry_run', action='store_true', help="Simulate DB updates without modifying PostgreSQL")
    args = parser.parse_args()
    
    if not args.start_date and not args.today and not args.tom and not args.week:
        args.today = True

    if args.cached:
        print("[pikkit_get_league] Running in --cached mode (skipping lock & network requests).")
        _run_league_main(args)
    else:
        try:
            with pikkit_lock(blocking=True, timeout=600.0, caller="pikkit_get_league"):
                _run_league_main(args)
        except (PikkitLockBusy, PikkitLockTimeout):
            print("[pikkit_get_league] Another Pikkit job is currently active. Skipping to prevent 429/403.")
            sys.exit(0)


def _run_league_main(args):
    # 1. Provide your Session ID
    load_dotenv()
    session_id = os.environ.get("PIKKIT_SESSION_ID", "6a13c476e4196d0e9023b741")
    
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
    elif args.tom:
        start_date = datetime.now().date() + timedelta(days=1)
        dates_to_process = [start_date.strftime("%Y-%m-%d")]
    else:
        # Check if start_date is integer week number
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
    
    if args.clean:
        csv_filename = f"pikkit_db/clean/pikkit_{args.sport}.csv"
        os.makedirs("pikkit_db/clean", exist_ok=True)
    else:
        csv_filename = f"pikkit_splits/{args.sport}.csv"
        os.makedirs("pikkit_splits", exist_ok=True)

    repo_dir = os.path.dirname(os.path.abspath(__file__))
    todays_splits_dir = os.path.join(repo_dir, "todays_splits")
    os.makedirs(todays_splits_dir, exist_ok=True)
    md_filename = os.path.join(todays_splits_dir, f"pikkit_{args.sport}.md")
    if not args.append:
        if os.path.exists(csv_filename):
            os.remove(csv_filename)
        if os.path.exists(md_filename):
            os.remove(md_filename)
    write_csv_headers_if_needed(csv_filename)
    write_md_headers_if_needed(md_filename)

    db_conn = None
    db_cur = None
    translations = None
    enrich_fn = None
    try:
        import psycopg2
        from importers.import_pikkit_raw_json import DB_DSN
        from pikkit_probe_event_range import load_team_translations_map
        from pikkit_get_today import enrich_db_with_event as _enrich_db_with_event

        enrich_fn = _enrich_db_with_event
        db_conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
        db_conn.autocommit = True
        db_cur = db_conn.cursor()
        print("🗄️  Connected to PostgreSQL (sports.data) for live enrichment.")
        translations = load_team_translations_map(db_cur)
    except Exception as e:
        print(f"Warning: Could not connect to DB: {e}", file=sys.stderr)

    processed_count = 0
    enriched_count = 0
            
    # Loop over the days / weeks
    for date_str in dates_to_process:
        if args.clean:
            events_file = f"./pikkit_db/clean/pikkit_events_{args.sport}_{date_str}.json.gz"
        else:
            events_file = f"./pikkit_splits/pikkit_events_{args.sport}_{date_str}.json.gz"

        # 3. Fetch the event list for the day
        events_data = None
        if args.cached:
            if os.path.exists(events_file):
                print(f"Loading cached event list from {events_file}...")
                with gzip.open(events_file, 'rt', encoding='utf-8') as f:
                    events_data = json.load(f)
            else:
                daily_fallback = f"./pikkit_db/clean/pikkit_events_{date_str}.json.gz" if args.clean else f"./pikkit_splits/pikkit_events_{date_str}.json.gz"
                if os.path.exists(daily_fallback):
                    print(f"Extracting {args.sport} events from cached daily feed {daily_fallback}...")
                    events_data = extract_events_from_daily_cache(daily_fallback, args.sport)
                else:
                    print(f"Notice: No cached events file found for {date_str} in --cached mode.")
                    events_data = []
        else:
            if not os.path.exists(events_file) or args.refresh_events or args.force:
                events_data = fetch_event_list(session_id, date_str, args.sport)
                with gzip.open(events_file, 'wt', encoding='utf-8') as f:
                    json.dump(events_data, f)
            else:
                with gzip.open(events_file, 'rt', encoding='utf-8') as f:
                    events_data = json.load(f)

        # In cached mode, also supplement events_data with any known pk_id from sports.data
        if args.cached and events_data is not None:
            existing_ids = {
                item["value"].get("_id")
                for item in events_data
                if isinstance(item, dict) and item.get("type") == "event" and "value" in item
            }
            try:
                import psycopg2
                conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
                with conn.cursor() as cur:
                    if args.sport.lower() in ('cfb', 'ncaaf', 'ncaafb'):
                        sport_filter = 'CFB'
                    elif args.sport.lower() in ('cbb', 'ncaab', 'ncaam'):
                        sport_filter = 'CBB'
                    else:
                        sport_filter = args.sport
                    cur.execute("""
                        SELECT pk_id FROM sports.data 
                        WHERE pk_id IS NOT NULL 
                          AND date::date = %s::date 
                          AND (UPPER(sport) = UPPER(%s) OR UPPER(sport) = UPPER(%s) OR %s ILIKE '%%' || sport || '%%');
                    """, (date_str, args.sport, sport_filter, args.sport))
                    for (pk_id,) in cur.fetchall():
                        if pk_id and pk_id not in existing_ids:
                            existing_ids.add(pk_id)
                            events_data.append({"type": "event", "value": {"_id": pk_id}})
                conn.close()
            except Exception:
                pass

        if events_data and isinstance(events_data, list):
            print(f"\n--- Found {len(events_data)} events for {date_str} ---")
            
            # Loop over every event on this day
            for item in events_data:
                # Some items might be headers or other types, make sure it's an event
                if item.get("type") != "event" or "value" not in item:
                    continue
                    
                event_id = item["value"].get("_id")
                if not event_id:
                    continue
                    
                fetched = False
                cached_data = None
                cached_p = None
                if not args.force or args.cached:
                    cached_data, cached_p = find_cached_response_file(event_id)
                if cached_data and not args.cached and not args.force:
                    keep_cache = False
                    try:
                        if cached_p and os.path.isfile(cached_p) and not cached_p.endswith(".tar.gz"):
                            mtime = os.path.getmtime(cached_p)
                            if (time.time() - mtime) < 600:
                                keep_cache = True
                            else:
                                ev_info = cached_data.get("info") if isinstance(cached_data.get("info"), dict) else {}
                                ev_status = str(ev_info.get("status") or "").strip().lower()
                                st_raw = ev_info.get("start_time")
                                if ev_status in ("closed", "final", "finished", "completed", "ended") and st_raw:
                                    from datetime import datetime as _dt
                                    dt_utc = _dt.fromisoformat(str(st_raw).replace("Z", "+00:00"))
                                    if mtime >= (dt_utc.timestamp() + 3 * 3600):
                                        keep_cache = True
                    except Exception:
                        keep_cache = False
                    if not keep_cache:
                        cached_data = None

                if cached_data:
                    print(f"Loading cached response for event: {event_id} from {cached_p}...")
                    event_data = cached_data
                elif args.cached:
                    print(f"Skipping event: {event_id} (not cached and running in --cached mode)")
                    continue
                else:
                    event_data = fetch_event_foryou(event_id, session_id, delay=args.delay)
                    fetched = True
                    if event_data:
                        try:
                            save_cached_response(event_id, event_data, target_dir="pikkit_splits", mirror_clean=True)
                        except Exception as e:
                            print(f"Warning: Failed to save cached response for {event_id}: {e}")
                if event_data:
                    # Extract info
                    info = event_data.get('info', {})
                    event_info = info.get('event_info', {})
                    event_context = info.get('event_context', {}) or {}
                    
                    league_short = (event_info.get('league', {}).get('short') or '').lower()
                    sport_obj = event_info.get('sport') or {}
                    if isinstance(sport_obj, dict):
                        sport_name = (sport_obj.get('short') or sport_obj.get('key') or sport_obj.get('name') or '').lower()
                    else:
                        sport_name = str(sport_obj).lower()
                    
                    skip_sports = {'f1', 'formula1', 'formula 1', 'motorsport', 'auto_racing', 'racing', 'golf', 'pga', 'liv'}
                    if league_short in skip_sports or sport_name in skip_sports:
                        print(f"Skipping {league_short.upper() or sport_name.upper()} event: {event_id}")
                        continue
                    
                    # Teams and ID
                    extracted_event_id = info.get('_id', event_id)
                    home_team = event_info.get('home', {}).get('full', '')
                    road_team = event_info.get('away', {}).get('full', '')
                    
                    print(f"Extracting Data: {road_team} @ {home_team}")
                    
                    # Scores
                    home_score_raw = (event_context.get('home') or {}).get('score')
                    road_score_raw = (event_context.get('away') or {}).get('score')
                    home_points = home_score_raw if home_score_raw is not None else ""
                    road_points = road_score_raw if road_score_raw is not None else ""
                    
                    # Community overall stats
                    community = event_data.get('community') or {}
                    total_wagered = community.get('total_wagered', 0)
                    num_bets = community.get('num_picks', 0)
                    
                    # Home moneyline splits
                    breakdowns = community.get('breakdowns', {})
                    moneyline = breakdowns.get('moneyline', {})
                    home_ml = moneyline.get('home', {})
                    
                    home_handle = home_ml.get('handle', 0)
                    home_bets = home_ml.get('bets', 0)
                    home_bet_pct = int(home_ml.get('bet_pct', 0) * 100)
                    home_handle_pct = int(home_ml.get('handle_pct', 0) * 100)

                    # Home spread splits
                    spread = breakdowns.get('spread', {})
                    home_spread = spread.get('home', {})
                    
                    home_spread_handle = home_spread.get('handle', 0)
                    home_spread_bets = home_spread.get('bets', 0)
                    home_spread_bet_pct = int(home_spread.get('bet_pct', 0) * 100)
                    home_spread_handle_pct = int(home_spread.get('handle_pct', 0) * 100)

                    # Over total splits
                    totals = breakdowns.get('total', {})
                    over_total = totals.get('over', {})
                    
                    over_total_handle = over_total.get('handle', 0)
                    over_total_bets = over_total.get('bets', 0)
                    over_total_bet_pct = int(over_total.get('bet_pct', 0) * 100)
                    over_total_handle_pct = int(over_total.get('handle_pct', 0) * 100)
                    
                    # Oriented Pikkit line movement fractions (+ = toward home / over), see pikkit_lm
                    from pikkit_lm import oriented_line_movement_fractions
                    lm_spread_change, lm_total_change, lm_ml_change = oriented_line_movement_fractions(event_data)
                    
                    # Extract spread and total_line from closing_line or odds fallback
                    closing_lines = event_data.get('closing_line') or event_data.get('odds') or []
                    spread_line = None
                    total_line = None
                    moneyline_home_line = None
                    for cl in closing_lines:
                        if cl.get("key") == "full":
                            odds = cl.get("odds") or {}
                            spread_line = extract_pikkit_spread(odds.get("spread"))
                            total_line = extract_pikkit_total(odds.get("total"))

                            ml_h_dict = (odds.get("moneyline") or {}).get("home") or {}
                            ml_val = ml_h_dict.get("value")
                            if ml_val is not None:
                                moneyline_home_line = ml_val
                            else:
                                dec_odds = ml_h_dict.get("odds")
                                moneyline_home_line = decimal_to_american(dec_odds)
                            break
                    
                    event_status = (info.get('status') or '').lower()
                    is_final_game = (event_status in ('closed', 'final'))

                    # Define row data
                    row_dict = {
                        'event_id': extracted_event_id,
                        'date': event_timestamp(info, date_str),
                        'sport': args.sport.upper(),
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

                    # Append to MD
                    row_str = [str(x) for x in row]
                    with open(md_filename, 'a') as f:
                        f.write("| " + " | ".join(row_str) + " |\n")

                    # Append to CSV
                    with open(csv_filename, 'a', newline='') as f:
                        writer = csv.writer(f)
                        writer.writerow(row)

                    processed_count += 1
                    # Live DB Enrichment right after receiving/parsing event JSON
                    if db_cur and enrich_fn:
                        if enrich_fn(
                            db_cur,
                            extracted_event_id,
                            event_data,
                            translations=translations,
                            db_dry_run=getattr(args, "db_dry_run", False),
                        ):
                            enriched_count += 1
                
                    # Sleep briefly to avoid getting rate limited by their API
                    if fetched:
                        time.sleep(args.delay)
        else:
            print(f"No valid event data found for {date_str}.")

    if db_conn:
        db_conn.close()
            
    print(f"\nAll done! Enriched {enriched_count} games in sports.data across {processed_count} Pikkit events. Check {csv_filename} for your complete dataset.")

    # Synchronize alternate CSV filenames (pikkit_{sport}.csv) and todays_splits copy
    if not args.clean and os.path.exists(csv_filename):
        alt_csv = os.path.join(repo_dir, "pikkit_splits", f"pikkit_{args.sport}.csv")
        todays_csv = os.path.join(todays_splits_dir, f"pikkit_{args.sport}.csv")
        for target_copy in (alt_csv, todays_csv):
            try:
                shutil.copy2(csv_filename, target_copy)
            except Exception:
                pass


if __name__ == "__main__":
    main()
