#!/usr/bin/env python3
"""
Script to fetch exact game start times for sports matches (e.g. low-volume sports, Tennis, Soccer, etc.)
from Sofascore (via API impersonation) or Gemini 2.5 Flash Search, and update sports.data timestamps.
Defaults to TODAY's date.
"""

import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from zoneinfo import ZoneInfo

import psycopg2
from dotenv import load_dotenv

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
    'CHC': 'Chicago Cubs', 'MIL': 'Milwaukee Brewers', 'STL': 'St. Louis Cardinals',
    'CIN': 'Cincinnati Reds', 'PIT': 'Pittsburgh Pirates', 'LAD': 'Los Angeles Dodgers',
    'LA': 'Los Angeles Dodgers', 'SD': 'San Diego Padres', 'SDG': 'San Diego Padres',
    'SF': 'San Francisco Giants', 'SFO': 'San Francisco Giants', 'ARI': 'Arizona Diamondbacks',
    'COL': 'Colorado Rockies', 'NYY': 'New York Yankees', 'BAL': 'Baltimore Orioles',
    'BOS': 'Boston Red Sox', 'TB': 'Tampa Bay Rays', 'TAM': 'Tampa Bay Rays',
    'TOR': 'Toronto Blue Jays', 'CLE': 'Cleveland Guardians', 'MIN': 'Minnesota Twins',
    'DET': 'Detroit Tigers', 'CWS': 'Chicago White Sox', 'CHW': 'Chicago White Sox',
    'KC': 'Kansas City Royals', 'KCR': 'Kansas City Royals', 'HOU': 'Houston Astros',
    'TEX': 'Texas Rangers', 'SEA': 'Seattle Mariners', 'OAK': 'Oakland Athletics',
    'ATH': 'Oakland Athletics', 'LAA': 'Los Angeles Angels'
}


def remove_accents(input_str):
    if not input_str:
        return ''
    nfkd = unicodedata.normalize('NFKD', input_str)
    return ''.join([c for c in nfkd if not unicodedata.combining(c)])


def clean_team_name(name, sport=''):
    if not name:
        return ''
    if (sport or '').upper() == 'MLB' and name in MLB_MAP:
        return MLB_MAP[name]
    name = re.sub(r'\[.*?\]', '', name).strip()
    name = remove_accents(name)
    name = re.sub(r'\bSaint\b', 'St.', name, flags=re.IGNORECASE)
    name = re.sub(r'\bSankt\b', 'St.', name, flags=re.IGNORECASE)
    name = re.sub(r'\bCape Verde\b', 'Cabo Verde', name, flags=re.IGNORECASE)
    return name


def get_sofascore_session():
    if HAS_CURL_CFFI:
        return cffi_requests.Session(impersonate='chrome')
    return cffi_requests.Session()


def search_sofascore(session, home, away, sport, target_date):
    clean_h = clean_team_name(home, sport)
    clean_a = clean_team_name(away, sport)

    candidate_queries = []
    
    # 1. Full cleaned names
    candidate_queries.append(f"{clean_h} {clean_a}")

    # 2. First 2 words of names (e.g. for "Daniel Merida Aguilar" -> "Daniel Merida")
    h_words = clean_h.split()
    a_words = clean_a.split()
    if len(h_words) >= 2 and len(a_words) >= 2:
        candidate_queries.append(f"{' '.join(h_words[:2])} {' '.join(a_words[:2])}")

    # 3. Main words
    if len(h_words) > 0 and len(a_words) > 0:
        candidate_queries.append(f"{h_words[0]} {a_words[0]}")
    if len(h_words) > 1 and len(a_words) > 1:
        candidate_queries.append(f"{h_words[-1]} {a_words[-1]}")

    # 4. Trailing 's' fallback (e.g. FK Liepajas -> FK Liepaja)
    h_nos = re.sub(r's$', '', clean_h)
    a_nos = re.sub(r's$', '', clean_a)
    if h_nos != clean_h or a_nos != clean_a:
        candidate_queries.append(f"{h_nos} {a_nos}")

    # 5. Individual team searches as fallback
    candidate_queries.append(clean_h)
    candidate_queries.append(clean_a)

    seen_queries = set()

    for q in candidate_queries:
        if not q or q in seen_queries:
            continue
        seen_queries.add(q)

        url = f"https://api.sofascore.com/api/v1/search/all?q={cffi_requests.utils.quote(q)}"
        try:
            r = session.get(url, timeout=6)
            if r.status_code == 200:
                results = r.json().get('results', [])
                for item in results:
                    if item.get('type') == 'event':
                        entity = item.get('entity', {})
                        ts = entity.get('startTimestamp')
                        if not ts:
                            continue
                        dt_utc = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
                        dt_est = dt_utc.astimezone(ZoneInfo('America/New_York'))
                        
                        # Match strictly on the target date
                        if dt_est.date() == target_date:
                            event_id = entity.get('id')
                            if event_id:
                                try:
                                    det_resp = session.get(f"https://api.sofascore.com/api/v1/event/{event_id}", timeout=5)
                                    if det_resp.status_code == 200:
                                        entity = det_resp.json().get('event', entity)
                                except Exception:
                                    pass

                            ev_h = entity.get('homeTeam', {}).get('name', '')
                            ev_a = entity.get('awayTeam', {}).get('name', '')

                            status_obj = entity.get('status') or {}
                            status_type = (status_obj.get('type') or '').lower()
                            is_final = True if status_type in ('finished', 'ended') else (False if status_type in ('notstarted', 'inprogress', 'live', 'in_progress') else None)

                            h_score_obj = entity.get('homeScore') or {}
                            a_score_obj = entity.get('awayScore') or {}
                            h_score = h_score_obj.get('display') if h_score_obj.get('display') is not None else h_score_obj.get('current')
                            a_score = a_score_obj.get('display') if a_score_obj.get('display') is not None else a_score_obj.get('current')

                            return {
                                'source': 'sofascore',
                                'event_id': event_id,
                                'home': ev_h,
                                'away': ev_a,
                                'dt_est': dt_est,
                                'status_type': status_type,
                                'is_final': is_final,
                                'home_score': h_score,
                                'away_score': a_score,
                                'query': q
                            }
        except Exception as e:
            pass
        time.sleep(0.05)

    return None


def search_agy_fallback(home, away, sport, target_date):
    prompt = (
        f"What exact time (with timezone) was/is the {sport} match between '{home}' and '{away}' "
        f"played on {target_date.strftime('%B %d, %Y')}? "
        f"Reply in format: YYYY-MM-DD HH:MM EST"
    )

    agy_path = shutil.which("agy") or "/Users/joe/.local/bin/agy"
    if not os.path.exists(agy_path):
        return None

    try:
        res = subprocess.run(
            [agy_path, "--print", prompt, "--model=gemini-3.6-flash", "--effort=low", "--dangerously-skip-permissions"],
            capture_output=True, text=True, timeout=20
        )
        text = res.stdout or ""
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
                'raw_response': text
            }
    except Exception as e:
        print(f"   [agy CLI Error] {e}")

    return None


def main():
    parser = argparse.ArgumentParser(description="Update start times of games in sports.data")
    parser.add_argument("--date", type=str, help="Target date YYYY-MM-DD")
    parser.add_argument("--sport", "-s", type=str, help="Filter by sport (e.g. CFL, TEN, SOC, MLB)")
    parser.add_argument("--today", action="store_true", help="Set target date to today only")
    parser.add_argument("--yesterday", action="store_true", help="Set target date to yesterday only")
    parser.add_argument("--days-ago", type=int, help="Days ago if --date not specified")
    parser.add_argument("--dry-run", action="store_true", help="Preview matches without modifying database")
    parser.add_argument("--force", action="store_true", help="Update games even if time is not 00:00:00")
    args = parser.parse_args()

    load_dotenv('.env.local')
    load_dotenv('.env')

    now_est = datetime.datetime.now(ZoneInfo('America/New_York'))
    today_est = now_est.date()

    if args.date:
        target_dates = [datetime.datetime.strptime(args.date, "%Y-%m-%d").date()]
    elif args.yesterday:
        target_dates = [(today_est - datetime.timedelta(days=1))]
    elif args.today:
        target_dates = [today_est]
    elif args.days_ago is not None:
        target_dates = [(today_est - datetime.timedelta(days=args.days_ago))]
    else:
        # Default: TODAY and TOMORROW
        target_dates = [today_est, today_est + datetime.timedelta(days=1)]

    sport_filter = args.sport.strip().upper() if args.sport else None

    print(f"=== Game Start Time Fetcher & Updater ===")
    print(f"Target Dates: {', '.join(str(d) for d in target_dates)}")
    if sport_filter:
        print(f"Sport Filter: {sport_filter}")
    print(f"Dry Run: {args.dry_run}")
    print(f"Force Update: {args.force}\n")

    conn = psycopg2.connect(DB_DSN)
    cur = conn.cursor()

    session = get_sofascore_session()

    update_sql = """
        UPDATE sports.data
        SET date = CASE WHEN date::time = '00:00:00' AND %s::time != '00:00:00' THEN %s ELSE date END,
            is_final = COALESCE(%s, is_final),
            home_score = COALESCE(%s, home_score),
            away_score = COALESCE(%s, away_score),
            modified_at = NOW()
        WHERE id = %s;
    """

    for target_date in target_dates:
        print(f"\n--- Checking games for target date: {target_date} ---")

        params = [target_date]
        sql_conditions = ["date::date = %s", "UPPER(sport) NOT IN ('BOX', 'BOXING')"]
        if not args.force:
            sql_conditions.append("(date::time = '00:00:00' OR is_final IS NOT TRUE)")
        if sport_filter:
            sql_conditions.append("UPPER(sport) = %s")
            params.append(sport_filter)

        query = f"SELECT id, sport, home_team, away_team, date FROM sports.data WHERE {' AND '.join(sql_conditions)} ORDER BY id ASC;"

        cur.execute(query, tuple(params))
        games = cur.fetchall()

        print(f"Found {len(games)} non-boxing games to check for {target_date}.\n")

        if not games:
            print(f"No pending/unfinalized games found for {target_date}.")
            continue

        matched_count = 0
        updated_count = 0

        for idx, (gid, sport, home, away, current_date) in enumerate(games, 1):
            sport_prefix = (sport or '').upper()
            if sport_prefix in ('BOX', 'BOXING'):
                print(f"[{idx}/{len(games)}] Game ID {gid} | [{sport}] {home} vs {away}... Skipped (Boxing)")
                continue
            print(f"[{idx}/{len(games)}] Game ID {gid} | [{sport}] {home} vs {away}...")

            # 1. Sofascore Search ALWAYS FIRST
            print(f"   [1/2] Searching Sofascore API...")
            result = search_sofascore(session, home, away, sport, target_date)

            # 2. agy CLI Fallback if Sofascore returns no match
            if not result:
                print(f"   [2/2] Sofascore found no match -> Falling back to agy CLI...")
                result = search_agy_fallback(home, away, sport, target_date)

            if result:
                matched_count += 1
                dt_est = result['dt_est']
                new_date_naive = dt_est.replace(tzinfo=None)
                is_final = result.get('is_final')
                h_score = result.get('home_score')
                a_score = result.get('away_score')

                status_str = f" | Status: {result.get('status_type', 'unknown')}"
                if is_final is True:
                    status_str += f" [FINAL {h_score}-{a_score}]"
                print(f"   -> MATCHED via {result['source']}! Start Time: {new_date_naive.strftime('%Y-%m-%d %H:%M:%S')} EST{status_str}")

                if not args.dry_run:
                    try:
                        cur.execute(update_sql, (new_date_naive, new_date_naive, is_final, h_score, a_score, gid))
                        if is_final is True:
                            try:
                                cur.execute("SELECT grade_sports_data_game(%s);", (gid,))
                            except Exception as grade_err:
                                print(f"   -> Grading warning for game {gid}: {grade_err}")
                        conn.commit()
                        updated_count += 1
                    except psycopg2.Error as db_err:
                        conn.rollback()
                        print(f"   -> DB UPDATE SKIPPED: ({db_err})")
            else:
                print(f"   -> NO MATCH FOUND")

        print("\n" + "=" * 50)
        print(f"Summary for {target_date}:")
        print(f"  Total Games Checked: {len(games)}")
        print(f"  Total Matched:       {matched_count}")
        print(f"  Total DB Updated:    {updated_count if not args.dry_run else 0} (Dry Run = {args.dry_run})")
        print("=" * 50)

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
