#!/usr/bin/env python3
import base64
import hashlib
import json
import requests
import os
import sys
import time
import tarfile
import tempfile
import shutil
import atexit
import argparse
import gzip
from datetime import datetime
from zoneinfo import ZoneInfo
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend
import psycopg2

from pikkit_alert_helper import send_pikkit_403_slack_alert
from importers.import_pikkit_raw_json import parse_single_pikkit_dict, DB_DSN
from pikkit_probe_event_range import find_matching_dk_game, UPDATE_TARGET_GAME_SQL, load_team_translations_map
from pikkit_get_league import get_pikkit_headers, fetch_event_list
from pikkit_lock import pikkit_lock, PikkitLockBusy, PikkitLockTimeout, enforce_pikkit_rate_limit
from pikkit_cache import find_cached_response, save_cached_response

# The hardcoded AES key used by Pikkit's frontend
PIKKIT_AES_PASSPHRASE = b"Darh6ZoeVhyLcfi8jAraxoLPouW8DTzoa4UMqFcexVMv8wbgtMyTbKfz3"


def load_dotenv():
    """Loads environment variables from .env.local, .env, and env.txt in the script directory."""
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    for filename in [".env.local", ".env", "env.txt"]:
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
            print(f"Error loading {filename}: {e}", file=sys.stderr)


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
        print(f"Error parsing/decrypting payload: {e}", file=sys.stderr)
        return {}


def fetch_all_events(session_id: str, date_str: str, offset: int = 0):
    """
    Fetches the list of all events for all sports for a given date.
    Returns the decrypted JSON containing leagues and events.
    """
    enforce_pikkit_rate_limit(min_interval=5.0)
    url = "https://prod-website.pikkit.app/events/all"
    headers = get_pikkit_headers(session_id)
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
            headers = get_pikkit_headers(new_session_id)
            enforce_pikkit_rate_limit()
            retry_res = requests.get(url, headers=headers, params=params)
            if retry_res.status_code == 200:
                return decrypt_pikkit_payload(retry_res.text.strip('\"'))
        print(f"Failed to fetch event list: HTTP 403 Forbidden", file=sys.stderr)
        return None
    else:
        print(f"Failed to fetch event list: HTTP {response.status_code}", file=sys.stderr)
        return None


def _fetch_event_pages_from(session_id: str, date_str: str, offset, pages: list, max_skips: int = 3) -> bool:
    """
    Appends pages starting at offset. Returns True if pagination finished (no league_offset left).
    Pikkit can return HTTP 500 for a single league page (e.g. 2026-10-03 offset 5) while later offsets
    work, so a failed offset is skipped (offset + 1) up to max_skips consecutive times.
    """
    skips = 0
    while True:
        data = fetch_all_events(session_id, date_str, offset or 0)
        if not data or "leagues" not in data:
            if offset and skips < max_skips:
                skips += 1
                print(f"⚠️  Event list page {offset} for {date_str} failed; skipping to offset {offset + 1}.", file=sys.stderr)
                offset += 1
                continue
            print(f"⚠️  Event list for {date_str} stopped early at league_offset {offset}; cache marked incomplete "
                  f"and will resume on the next run.", file=sys.stderr)
            return False
        skips = 0
        pages.append(data)
        offset = data.get("league_offset")
        if not offset:
            return True


def load_or_fetch_event_pages(session_id: str, date_str: str, events_file: str,
                              use_cache: bool = True, allow_fetch: bool = True) -> list:
    """
    Loads the cached daily event list, or fetches it page by page. A cached list is incomplete when it
    is empty or its last page still carries a league_offset (a page fetch failed mid-pagination); in
    that case the remaining pages are fetched from that offset and the cache is re-saved. Pikkit tends
    to put leagues like NBA on the last page, so a truncated list silently drops whole sports.
    """
    pages = []
    if use_cache and os.path.exists(events_file):
        print(f"Loading cached events from {events_file}...")
        with gzip.open(events_file, 'rt', encoding='utf-8') as f:
            pages = json.load(f) or []
        resume_offset = pages[-1].get("league_offset") if pages else 0
        if pages and not resume_offset:
            return pages
        if not allow_fetch:
            print(f"⚠️  Cached event list for {date_str} is incomplete (league_offset {resume_offset}); "
                  f"not fetching in offline mode.", file=sys.stderr)
            return pages
        print(f"Cached event list for {date_str} is incomplete; resuming from league_offset {resume_offset}...")
    else:
        resume_offset = 0

    before = len(pages)
    _fetch_event_pages_from(session_id, date_str, resume_offset, pages)
    if len(pages) > before or not os.path.exists(events_file):
        with gzip.open(events_file, 'wt', encoding='utf-8') as f:
            json.dump(pages, f)
    return pages


def fetch_event_foryou(event_id: str, session_id: str, delay: float = 10.0):
    """
    Fetches the specific event data, including % bets and % tickets.
    """
    enforce_pikkit_rate_limit(min_interval=max(5.0, delay))
    url = f"https://prod-website.pikkit.app/event/foryou/{event_id}"
    headers = get_pikkit_headers(session_id)
    
    print(f"Fetching data for event: {event_id}...")
    response = None
    for attempt in range(2):
        try:
            response = requests.get(url, headers=headers, timeout=18)
            break
        except requests.RequestException as exc:
            print(f"  [pikkit] Transient network timeout/error on {event_id} (attempt {attempt + 1}/2): {exc}", file=sys.stderr)
            if attempt == 0:
                time.sleep(2.0)
    if response is None:
        return None

    if response.status_code == 200:
        encrypted_response = response.text.strip('\"')
        return decrypt_pikkit_payload(encrypted_response)
    elif response.status_code == 403:
        if send_pikkit_403_slack_alert("pikkit_get_today.py", f"Failed fetching event {event_id}: HTTP 403 Forbidden"):
            new_session_id = os.environ.get("PIKKIT_SESSION_ID", session_id)
            headers = get_pikkit_headers(new_session_id)
            enforce_pikkit_rate_limit()
            retry_res = requests.get(url, headers=headers)
            if retry_res.status_code == 200:
                return decrypt_pikkit_payload(retry_res.text.strip('\"'))
        print(f"Failed to fetch event data: HTTP 403 Forbidden", file=sys.stderr)
        return None
    else:
        print(f"Failed to fetch event data: HTTP {response.status_code}", file=sys.stderr)
        return None


from kickoff_cutoff import freeze_split_col_sql

_PK_UPSERT_PREGAME = "%(is_pregame_splits)s IS TRUE"

INSERT_PIKKIT_UPSERT_SQL = f"""
INSERT INTO sports.data (
    pk_id, sport, date, start_time_confirmed, home_team, away_team,
    close, total, close_ml,
    close_spread_pk, close_total_pk, close_ml_pk,
    tickets_pk, cash_pk, tickets_pk_t, cash_pk_t, tickets_pk_ml, cash_pk_ml,
    total_wagered_pk, num_bets_pk,
    lm_spread_change_pk, lm_total_change_pk, lm_ml_change_pk,
    home_score, away_score, home_reg_score, away_reg_score, is_final, is_overtime
) VALUES (
    %(pk_id)s, %(sport)s, %(game_date)s,
    CASE WHEN %(game_date)s IS NOT NULL AND %(game_date)s::time != '00:00:00' THEN TRUE ELSE FALSE END,
    %(home_team)s, %(away_team)s,
    %(close_spread_pk)s, %(close_total_pk)s, %(close_ml_pk)s,
    %(close_spread_pk)s, %(close_total_pk)s, %(close_ml_pk)s,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(tickets_pk)s::integer ELSE NULL END,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(cash_pk)s::integer ELSE NULL END,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(tickets_pk_t)s::integer ELSE NULL END,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(cash_pk_t)s::integer ELSE NULL END,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(tickets_pk_ml)s::integer ELSE NULL END,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(cash_pk_ml)s::integer ELSE NULL END,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(total_wagered_pk)s::double precision ELSE NULL END,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(num_bets_pk)s::integer ELSE NULL END,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(lm_spread_change_pk)s::double precision ELSE NULL END,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(lm_total_change_pk)s::double precision ELSE NULL END,
    CASE WHEN %(is_pregame_splits)s IS TRUE THEN %(lm_ml_change_pk)s::double precision ELSE NULL END,
    %(home_score)s, %(away_score)s, %(home_reg_score)s, %(away_reg_score)s, %(is_final)s, %(is_overtime)s
)
ON CONFLICT (home_team, away_team, date) DO UPDATE SET
    pk_id = COALESCE(EXCLUDED.pk_id, sports.data.pk_id),
    start_time_confirmed = CASE WHEN EXCLUDED.start_time_confirmed IS TRUE THEN TRUE ELSE sports.data.start_time_confirmed END,
    close = COALESCE(sports.data.close, EXCLUDED.close),
    total = COALESCE(sports.data.total, EXCLUDED.total),
    close_ml = COALESCE(sports.data.close_ml, EXCLUDED.close_ml),
    close_spread_pk = COALESCE(EXCLUDED.close_spread_pk, sports.data.close_spread_pk),
    close_total_pk = COALESCE(EXCLUDED.close_total_pk, sports.data.close_total_pk),
    close_ml_pk = COALESCE(EXCLUDED.close_ml_pk, sports.data.close_ml_pk),
    tickets_pk = {freeze_split_col_sql("tickets_pk", "EXCLUDED.tickets_pk", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    cash_pk = {freeze_split_col_sql("cash_pk", "EXCLUDED.cash_pk", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    tickets_pk_t = {freeze_split_col_sql("tickets_pk_t", "EXCLUDED.tickets_pk_t", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    cash_pk_t = {freeze_split_col_sql("cash_pk_t", "EXCLUDED.cash_pk_t", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    tickets_pk_ml = {freeze_split_col_sql("tickets_pk_ml", "EXCLUDED.tickets_pk_ml", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    cash_pk_ml = {freeze_split_col_sql("cash_pk_ml", "EXCLUDED.cash_pk_ml", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    total_wagered_pk = {freeze_split_col_sql("total_wagered_pk", "EXCLUDED.total_wagered_pk", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    num_bets_pk = {freeze_split_col_sql("num_bets_pk", "EXCLUDED.num_bets_pk", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    lm_spread_change_pk = {freeze_split_col_sql("lm_spread_change_pk", "EXCLUDED.lm_spread_change_pk", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    lm_total_change_pk = {freeze_split_col_sql("lm_total_change_pk", "EXCLUDED.lm_total_change_pk", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    lm_ml_change_pk = {freeze_split_col_sql("lm_ml_change_pk", "EXCLUDED.lm_ml_change_pk", alias="sports.data", pregame_cond=_PK_UPSERT_PREGAME, archive_backfill_cond=_PK_UPSERT_PREGAME)},
    home_score = COALESCE(EXCLUDED.home_score, sports.data.home_score),
    away_score = COALESCE(EXCLUDED.away_score, sports.data.away_score),
    home_reg_score = COALESCE(EXCLUDED.home_reg_score, sports.data.home_reg_score),
    away_reg_score = COALESCE(EXCLUDED.away_reg_score, sports.data.away_reg_score),
    is_final = CASE WHEN EXCLUDED.is_final THEN true ELSE sports.data.is_final END,
    is_overtime = COALESCE(EXCLUDED.is_overtime, sports.data.is_overtime)
RETURNING id, is_final;
"""


# NBA preseason exception to the DK-only seeding rule: DraftKings/VSiN never list preseason games,
# so Pikkit is allowed to INSERT NBA games dated inside this window (start inclusive, end exclusive).
# 2026 preseason: Oct 3 - Oct 19; regular season opens Oct 20, 2026. Override via env for future seasons.
NBA_PRESEASON_START = os.environ.get("NBA_PRESEASON_START", "2026-10-01")
NBA_REGULAR_SEASON_START = os.environ.get("NBA_REGULAR_SEASON_START", "2026-10-20")


def is_nba_preseason(parsed: dict) -> bool:
    if (parsed.get("sport") or "").upper() != "NBA" or not parsed.get("game_date"):
        return False
    try:
        start = datetime.strptime(NBA_PRESEASON_START, "%Y-%m-%d")
        end = datetime.strptime(NBA_REGULAR_SEASON_START, "%Y-%m-%d")
    except ValueError:
        return False
    gd = parsed["game_date"]
    gd = gd.replace(tzinfo=None) if hasattr(gd, "tzinfo") and gd.tzinfo else gd
    return start <= gd < end


def apply_board_team_nicknames(parsed: dict, event_data: dict) -> None:
    """Board NBA/NFL/WNBA rows use team nicknames (e.g. 'Celtics', '76ers', 'Patriots'); NHL uses location/city."""
    ev = ((event_data or {}).get("info") or {}).get("event_info") or {}
    sport_up = (parsed.get("sport") or "").upper()
    for side in ("home", "away"):
        side_obj = ev.get(side) or {}
        full = (side_obj.get("full") or "").strip()
        nick = (side_obj.get("nickname") or "").strip()
        loc = (side_obj.get("location") or "").strip()
        if sport_up == "NHL":
            if "New York Rangers" in full:
                parsed[f"{side}_team"] = "NY Rangers"
            elif "New York Islanders" in full:
                parsed[f"{side}_team"] = "NY Islanders"
            elif loc:
                parsed[f"{side}_team"] = loc
        elif nick:
            if nick.lower() == "trail blazers":
                nick = "Trailblazers"
            parsed[f"{side}_team"] = nick


def restore_tennis_from_archive(db_cur, parsed, db_dry_run: bool = False):
    """
    Looks for the Pikkit tennis event in the sports.tennis archive (+/- 1 day, both players must
    match in the same orientation). On a match the game is moved back into sports.data so pk_id
    and splits can be filled in. Returns (id, away_team, home_team) or (None, None, None).
    """
    try:
        from archive_unlinked_tennis import find_archived_tennis_candidates, restore_archived_tennis_game
        from pikkit_probe_event_range import team_match_score
    except Exception as exc:
        print(f"   ↳ [DB] Tennis archive restore unavailable: {exc}", file=sys.stderr)
        return None, None, None

    try:
        from thefuzz import fuzz
    except Exception:
        fuzz = None

    def similar(a, b):
        # Token overlap alone can match a shared first name; also require overall name similarity
        if fuzz is None:
            return True
        return fuzz.token_sort_ratio(str(a).lower(), str(b).lower()) >= 80

    away = parsed.get("away_team") or ""
    home = parsed.get("home_team") or ""
    best, best_score = None, 0
    for t_id, t_home, t_away, _t_date, _dk in find_archived_tennis_candidates(db_cur, parsed["game_date"], days=1):
        s_away = team_match_score(t_away, away)
        s_home = team_match_score(t_home, home)
        if s_away > 0 and s_home > 0 and similar(t_away, away) and similar(t_home, home) and (s_away + s_home) > best_score:
            best, best_score = (t_id, t_away, t_home), s_away + s_home

    if not best:
        return None, None, None
    if db_dry_run:
        print(f"   ↳ [DB DRY RUN] Would restore archived tennis game {best[0]} from sports.tennis: {best[1]} @ {best[2]}")
        return None, None, None

    restored = restore_archived_tennis_game(db_cur, best[0])
    if not restored:
        return None, None, None
    r_id, r_home, r_away, _r_date = restored
    print(f"   ↳ [DB] 🎾 Restored archived tennis game {r_id} from sports.tennis to sports.data: {r_away} @ {r_home}")
    return r_id, r_away, r_home


def enrich_db_with_event(db_cur, event_id: str, event_data: dict, translations=None, upsert: bool = False, db_dry_run: bool = False) -> bool:
    """
    Enriches PostgreSQL sports.data row immediately upon grabbing response.
    If upsert is True, inserts new row into sports.data if no matching game is found.
    """
    if not db_cur or not event_data:
        return False
    try:
        parsed = parse_single_pikkit_dict(event_data)
        if not parsed:
            return False

        if (parsed.get("sport") or "").upper() == "MLB":
            try:
                from mlb_team_map import normalize_mlb_team
                if parsed.get("away_team"):
                    parsed["away_team"] = normalize_mlb_team(parsed["away_team"])
                if parsed.get("home_team"):
                    parsed["home_team"] = normalize_mlb_team(parsed["home_team"])
            except Exception:
                pass

        matched_id, m_away, m_home = find_matching_dk_game(db_cur, parsed, translations=translations)

        # Tennis: if not on the board, pull a matching game back out of the sports.tennis archive
        if not matched_id and (parsed.get("sport") or "").upper() in ("TEN", "TENNIS") and parsed.get("game_date"):
            matched_id, m_away, m_home = restore_tennis_from_archive(db_cur, parsed, db_dry_run=db_dry_run)
        is_final = parsed.get("is_final")
        h_score = parsed.get("home_score")
        a_score = parsed.get("away_score")
        final_str = f" [FINAL {h_score}-{a_score}]" if is_final else ""
        vol_str = ""
        tot_wag = parsed.get("total_wagered_pk")
        num_b = parsed.get("num_bets_pk")
        if tot_wag is not None or num_b is not None:
            vol_str = f" | Vol: ${tot_wag or 0:,.0f} ({num_b or 0} bets)"

        lm_parts = []
        if parsed.get("lm_spread_change_pk") is not None:
            val = parsed["lm_spread_change_pk"]
            lm_parts.append(f"Spd: {val:+.1%}" if abs(val) <= 1 else f"Spd: {val:+.0f}%")
        if parsed.get("lm_total_change_pk") is not None:
            val = parsed["lm_total_change_pk"]
            lm_parts.append(f"Tot: {val:+.1%}" if abs(val) <= 1 else f"Tot: {val:+.0f}%")
        if parsed.get("lm_ml_change_pk") is not None:
            val = parsed["lm_ml_change_pk"]
            lm_parts.append(f"ML: {val:+.1%}" if abs(val) <= 1 else f"ML: {val:+.0f}%")
        lm_str = f" | LM: [{', '.join(lm_parts)}]" if lm_parts else ""

        if matched_id:
            parsed["target_id"] = matched_id
            if db_dry_run:
                print(f"   ↳ [DB DRY RUN] Would update DK Game ID {matched_id}: {m_away} @ {m_home} (pk_id {event_id}){final_str}{vol_str}{lm_str}")
                return True

            db_cur.execute(UPDATE_TARGET_GAME_SQL, parsed)
            try:
                from pikkit_props_store import upsert_pikkit_event_props
                upsert_pikkit_event_props(
                    db_cur,
                    event_data,
                    sports_data_id=matched_id,
                    sport=parsed.get("sport"),
                    game_date=parsed.get("game_date"),
                    away_team=m_away,
                    home_team=m_home,
                )
            except Exception as prop_exc:
                print(f"   ↳ [DB Prop Store Warning]: {prop_exc}", file=sys.stderr)
            if is_final and h_score is not None and a_score is not None:
                try:
                    db_cur.execute("SELECT grade_sports_data_game(%s)", (matched_id,))
                except Exception:
                    pass

            print(f"   ↳ [DB] Enriched DK Game ID {matched_id}: {m_away} @ {m_home} (pk_id {event_id}){final_str}{vol_str}{lm_str}")
            return True
        else:
            sp_up = (parsed.get("sport") or "").upper()
            if (is_nba_preseason(parsed) or sp_up in ("TEN", "TENNIS")) and parsed.get("game_date"):
                if sp_up == "NBA":
                    apply_board_team_nicknames(parsed, event_data)
                parsed["sport"] = "TEN" if sp_up == "TENNIS" else sp_up
                if db_dry_run:
                    print(f"   ↳ [DB DRY RUN] Would seed {parsed['sport']} event {event_id}: {parsed.get('away_team')} @ {parsed.get('home_team')} ({parsed.get('game_date')})")
                    return True
                db_cur.execute(INSERT_PIKKIT_UPSERT_SQL, parsed)
                ins = db_cur.fetchone()
                new_id = ins[0] if ins else None
                print(f"   ↳ [DB] 🌱 Seeded {parsed['sport']} Game ID {new_id}: {parsed.get('away_team')} @ {parsed.get('home_team')} (pk_id {event_id}){final_str}{vol_str}{lm_str}")
                return True
            # Strictly UPDATE-only: Pikkit is never allowed to INSERT games into sports.data (ONLY DK/Covers/Action seeds games).
            print(f"   ↳ [DB] Skipping insert (DK-only seeding rule) — no matching DK game in sports.data for {parsed.get('away_team')} @ {parsed.get('home_team')} ({parsed.get('sport')})")
    except Exception as db_err:
        print(f"   ↳ [DB Error]: {db_err}", file=sys.stderr)
    return False


def _run_today_main(args):
    ignore_sports = set(s.strip().lower() for s in args.ignore_sports.split(',') if s.strip())

    load_dotenv()
    session_id = os.environ.get("PIKKIT_SESSION_ID", "6a13c476e4196d0e9023b741")
    if getattr(args, "date", None):
        date_str = args.date.strip()
    else:
        current_date = datetime.now(ZoneInfo("America/New_York")).date()
        date_str = current_date.strftime("%Y-%m-%d")

    repo_dir = os.path.dirname(os.path.realpath(__file__))
    os.makedirs(os.path.join(repo_dir, "pikkit_splits"), exist_ok=True)
    os.makedirs(os.path.join(repo_dir, "pikkit_db/clean"), exist_ok=True)

    db_conn = None
    db_cur = None
    translations = None
    try:
        db_conn = psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN))
        db_conn.autocommit = True
        db_cur = db_conn.cursor()
        print("🗄️  Connected to PostgreSQL (sports.data) for live enrichment.")
        translations = load_team_translations_map(db_cur)
    except Exception as e:
        print(f"Warning: Could not connect to DB: {e}", file=sys.stderr)

    events_file = os.path.join(repo_dir, f"pikkit_splits/pikkit_events_{date_str}.json.gz")
    use_list_cache = not (args.no_cache or getattr(args, "refresh_list", False))
    allow_list_fetch = not (args.dry_run and not args.fill_online)
    all_data = load_or_fetch_event_pages(
        session_id, date_str, events_file,
        use_cache=use_list_cache,
        allow_fetch=allow_list_fetch,
    )

    # Pikkit's /events/all endpoint frequently omits NCAAM (College Basketball) or caps it to featured games.
    # Supplement all_data with the dedicated /league/events?league=ncaam feed during CBB season (Oct-Apr).
    allowed_leagues = None
    raw_sport_filter = getattr(args, "sport", None)
    if raw_sport_filter:
        allowed_leagues = set()
        _sport_alias_map = {
            "cbb": {"cbb", "ncaam", "ncaab", "college basketball"},
            "ncaam": {"cbb", "ncaam", "ncaab", "college basketball"},
            "ncaab": {"cbb", "ncaam", "ncaab", "college basketball"},
            "cfb": {"cfb", "ncaaf", "college football"},
            "ncaaf": {"cfb", "ncaaf", "college football"},
            "nba": {"nba"},
            "nfl": {"nfl"},
            "nhl": {"nhl"},
            "mlb": {"mlb"},
            "wnba": {"wnba"},
            "ufc": {"ufc", "mma"},
            "ten": {"ten", "tennis", "atp", "wta"},
            "soc": {"soc", "soccer", "epl", "mls", "ucl", "laliga", "seriea", "bundesliga", "ligue1"},
        }
        for tok in str(raw_sport_filter).split(","):
            k = tok.strip().lower()
            if k:
                allowed_leagues |= _sport_alias_map.get(k, {k})

    try:
        target_month = int(date_str.split("-")[1])
    except Exception:
        target_month = 11
    want_ncaam = (allowed_leagues is None or bool({"cbb", "ncaam", "ncaab"} & allowed_leagues))
    if want_ncaam and target_month in (10, 11, 12, 1, 2, 3, 4) and not ({"ncaam", "ncaab", "cbb"} & ignore_sports):
        ncaam_file = os.path.join(repo_dir, f"pikkit_splits/pikkit_events_ncaam_{date_str}.json.gz")
        ncaam_events = None
        if use_list_cache and os.path.exists(ncaam_file):
            try:
                with gzip.open(ncaam_file, "rt", encoding="utf-8") as nf:
                    ncaam_events = json.load(nf)
            except Exception:
                ncaam_events = None
        if not ncaam_events and allow_list_fetch:
            ncaam_events = fetch_event_list(session_id, date_str, "ncaam")
            if ncaam_events:
                try:
                    with gzip.open(ncaam_file, "wt", encoding="utf-8") as nf:
                        json.dump(ncaam_events, nf)
                except Exception:
                    pass
        if ncaam_events and isinstance(ncaam_events, list):
            existing_eids = {
                it.get("value", {}).get("_id")
                for d in all_data if isinstance(d, dict)
                for lg in d.get("leagues", []) if isinstance(lg, list)
                for it in lg if isinstance(it, dict) and it.get("type") == "event"
            }
            extra_ncaam = [
                it for it in ncaam_events
                if isinstance(it, dict) and it.get("type") == "event"
                and it.get("value", {}).get("_id") not in existing_eids
            ]
            if extra_ncaam:
                all_data.append({
                    "leagues": [
                        [{"type": "header", "value": "NCAAM"}, *extra_ncaam]
                    ]
                })

    processed_count = 0
    enriched_count = 0

    for data in all_data:
        leagues = data.get("leagues", [])
        if not leagues:
            continue

        for league_events in leagues:
            league_name = "unknown"
            for item in league_events:
                if item.get("type") == "header":
                    league_name = item.get("value", "").lower()
                elif item.get("type") == "event":
                    event_id = item.get("value", {}).get("_id")
                    if not event_id:
                        continue

                    if league_name == "unknown":
                        league_obj = item.get("value", {}).get("event_info", {}).get("league", {})
                        league_name = league_obj.get("short", "unknown").lower()

                    if league_name in ignore_sports:
                        continue
                    if allowed_leagues is not None and league_name not in allowed_leagues:
                        continue

                    event_data = None
                    cached_path = None
                    if not args.no_cache:
                        event_data, cached_path = find_cached_response(event_id)

                    # Do not reuse a stale early-day cached file when running online:
                    # only keep cached data in offline mode, or if fetched within the last 10m,
                    # or if the event was already finalized after a full game duration.
                    if event_data and not (args.dry_run and not args.fill_online):
                        if event_data.get("community") is None:
                            event_data = None
                        else:
                            keep_cache = False
                            try:
                                if cached_path and os.path.isfile(cached_path):
                                    mtime = os.path.getmtime(cached_path)
                                    if (time.time() - mtime) < 600:
                                        keep_cache = True
                                    else:
                                        ev_info = event_data.get("info") if isinstance(event_data.get("info"), dict) else {}
                                        ev_status = str(ev_info.get("status") or "").strip().lower()
                                        st_raw = ev_info.get("start_time")
                                        if ev_status in ("closed", "final", "finished", "completed", "ended") and st_raw:
                                            dt_utc = datetime.fromisoformat(str(st_raw).replace("Z", "+00:00"))
                                            if mtime >= (dt_utc.timestamp() + 3 * 3600):
                                                keep_cache = True
                            except Exception:
                                keep_cache = False
                            if not keep_cache:
                                event_data = None

                    if not event_data:
                        if args.dry_run and not args.fill_online:
                            continue
                        event_data = fetch_event_foryou(event_id, session_id, delay=args.delay)
                        time.sleep(args.delay)

                    if event_data:
                        processed_count += 1
                        # Save cache as compressed .json.gz
                        try:
                            save_cached_response(event_id, event_data, target_dir=os.path.join(repo_dir, "pikkit_splits"))
                        except Exception:
                            pass

                        # Live DB Enrichment
                        if db_cur:
                            if enrich_db_with_event(
                                db_cur, event_id, event_data,
                                translations=translations,
                                upsert=getattr(args, "upsert", False),
                                db_dry_run=getattr(args, "db_dry_run", False)
                            ):
                                enriched_count += 1

    if db_conn:
        if not getattr(args, "db_dry_run", False):
            if enriched_count > 0 and db_cur:
                try:
                    db_cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS sports.source_feed_status (
                            source_key TEXT PRIMARY KEY,
                            last_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            note TEXT
                        );
                        INSERT INTO sports.source_feed_status (source_key, last_updated_at)
                        VALUES ('pk', NOW())
                        ON CONFLICT (source_key) DO UPDATE SET last_updated_at = NOW();
                        """
                    )
                except Exception as hb_exc:
                    print(f"[pikkit_get_today] Warning updating source_feed_status: {hb_exc}")
            try:
                from pikkit_props_store import sync_pikkit_props_to_temp_picks
                sync_res = sync_pikkit_props_to_temp_picks(db_conn, days=14)
                print(f"   ↳ [Prop Sync] Synced Pikkit prop columns onto temp.picks: {sync_res}")
            except Exception as sync_exc:
                print(f"   ↳ [Prop Sync Warning]: {sync_exc}", file=sys.stderr)
        db_conn.close()

    print(f"\nAll done! Enriched/Upserted {enriched_count} games in sports.data across {processed_count} Pikkit events.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fetch Pikkit today data and enrich DB directly")
    parser.add_argument("--ignore_sports", type=str, default="golf", help="Comma-separated list of sports to ignore (default: golf)")
    parser.add_argument("--dry-run", "--dry_run", dest="dry_run", action="store_true", help="Only use cache, do not pull new events from API")
    parser.add_argument("--db-dry-run", "--db_dry_run", dest="db_dry_run", action="store_true", help="Simulate DB updates/upserts without modifying PostgreSQL")
    parser.add_argument("--upsert", action="store_true", help="Upsert (insert new rows) for games not already found in DB")
    parser.add_argument("--refresh-list", "--refresh_list", dest="refresh_list", action="store_true", help="Refresh daily /events/all list online while reusing cached individual event responses")
    parser.add_argument("--fill_online", "--fill_online", dest="fill_online", action="store_true", help="If cache misses, pull from online")
    parser.add_argument("--no-cache", "--no_cache", dest="no_cache", action="store_true", help="Force fetching data online even if cache file exists")
    parser.add_argument("--delay", type=float, default=10.0, help="Delay in seconds between API requests (default: 10.0s)")
    parser.add_argument("--date", type=str, default=None, help="Target date in YYYY-MM-DD format (defaults to today in America/New_York)")
    parser.add_argument("--sport", type=str, default=None, help="Optional comma-separated sport/league filter (e.g. NBA,CBB,NHL,NFL)")
    parser.add_argument("--wait-lock", action="store_true", help="Wait for active Pikkit lock instead of exiting immediately")

    args = parser.parse_args()

    needs_api = not (args.dry_run and not args.fill_online)
    if needs_api:
        try:
            lock_timeout = 300.0 if args.wait_lock else 30.0
            with pikkit_lock(blocking=bool(args.wait_lock), timeout=lock_timeout, caller="pikkit_get_today"):
                _run_today_main(args)
        except (PikkitLockBusy, Exception) as lock_exc:
            if lock_exc.__class__.__name__ in ("PikkitLockBusy", "PikkitLockTimeout"):
                print(f"[pikkit_get_today] Pikkit lock busy/timeout ({lock_exc}). Skipping.", file=sys.stderr)
                sys.exit(0)
            raise
    else:
        _run_today_main(args)
