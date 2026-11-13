#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import os
import sys
import re
import time
import gzip
from datetime import datetime
import psycopg2
from subprocess import call
from bs4 import BeautifulSoup

def is_circa_sport(sport):
    if not sport:
        return False
    sport_upper = sport.upper().strip()
    # Baseball
    if "MLB" in sport_upper or "BASEBALL" in sport_upper:
        return True
    # WNBA
    if "WNBA" in sport_upper:
        return True
    # World Cup
    if "WORLD CUP" in sport_upper or "WORLDCUP" in sport_upper or "DK-WC" in sport_upper or "WC2026" in sport_upper or sport_upper == "WC" or sport_upper.startswith("WC ") or sport_upper.startswith("WC-"):
        return True
    # NFL
    if "NFL" in sport_upper or "XFB" in sport_upper:
        return True
    # UFC / MMA
    if "UFC" in sport_upper or "MMA" in sport_upper:
        return True
    # NBA
    if "NBA" in sport_upper:
        return True
    # CFB / College Football
    if "CFB" in sport_upper or "NCAAF" in sport_upper or "COLLEGE FOOTBALL" in sport_upper or "CBASE" in sport_upper:
        return True
    return False

def clean_pct(text):
    text = re.sub(r'[▲▼]', '', text).strip()
    match = re.search(r'(\d+)%', text)
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            return None
    return None

def clean_line(text):
    cleaned = text.replace('\u2212', '-').replace(',', '').strip().upper()
    if cleaned in {'', '-', 'N/A'}:
        return None
    if cleaned in {'PK', 'PICK', 'PICKEM', "PICK'EM", 'EVEN'}:
        return 0.0
    match = re.search(r'[+-]?\d+(?:\.\d+)?', cleaned)
    return float(match.group(0)) if match else None

def check_diff(db_val, scraped_val, name):
    if db_val is None and scraped_val is None:
        return None
    
    try:
        val1 = float(db_val) if db_val is not None else None
    except (ValueError, TypeError):
        val1 = None
        
    try:
        val2 = float(scraped_val) if scraped_val is not None else None
    except (ValueError, TypeError):
        val2 = None

    if val1 != val2:
        return f"{name}: DB={db_val}, Scraped={scraped_val}"
    return None

def scrape_latest_split(html_filepath):
    try:
        if html_filepath.endswith(".gz"):
            with gzip.open(html_filepath, 'rb') as f:
                content = f.read()
        else:
            with open(html_filepath, 'rb') as f:
                content = f.read()
        
        soup = BeautifulSoup(content, "html.parser")
        table = soup.find("table", class_="sp-hist-table")
        if not table:
            return None
        
        theads = table.find_all("thead")
        tbodies = table.find_all("tbody")
        if not tbodies:
            return None
            
        target_index = -1
        for idx, thead in enumerate(theads):
            header_text = thead.text.lower()
            if "changes" in header_text or "last" in header_text:
                target_index = idx
                break
                
        if target_index != -1 and target_index < len(tbodies):
            tbody = tbodies[target_index]
        else:
            tbody = tbodies[1] if len(tbodies) > 1 else tbodies[0]
        
        rows = tbody.find_all("tr")
        if len(rows) < 2:
            return None
        
        r1 = None
        r2 = None
        for i, row in enumerate(rows):
            if row.find("td", class_="sp-hist-meta"):
                r1 = row
                if i + 1 < len(rows):
                    r2 = rows[i + 1]
                break
        
        if not r1 or not r2:
            return None
        
        # Parse meta (date/time)
        meta_cell = r1.find("td", class_="sp-hist-meta")
        if not meta_cell:
            return None
        
        date_span = meta_cell.find("span", class_="sp-hist-date")
        time_span = meta_cell.find("span", class_="sp-hist-time-pill")
        
        date_text = date_span.text.strip() if date_span else ""
        time_text = time_span.text.strip() if time_span else ""
        record_time = f"{date_text} {time_text}".strip()
        
        # Parse teams
        away_team = r1.find("td", class_="sp-cell-team").text.strip()
        home_team = r2.find("td", class_="sp-cell-team").text.strip()
        
        # Parse splits columns
        # Index in r1:
        # 0: meta, 1: team name, 2: spread line, 3: spread handle, 4: spread bets,
        # 5: total line, 6: total handle, 7: total bets, 8: moneyline line, 9: moneyline handle, 10: moneyline bets
        r1_tds = r1.find_all("td")
        if len(r1_tds) < 11:
            return None

        r2_tds = r2.find_all("td") if r2 else []
        r2_has_meta = bool(r2_tds and "sp-hist-meta" in (r2_tds[0].get("class") or []))
        r2_offset = 0 if r2_has_meta else -1

        spread_line = clean_line(r2_tds[2 + r2_offset].text) if len(r2_tds) > 2 + r2_offset else None
        if spread_line is None and len(r1_tds) > 2:
            r1_sp = clean_line(r1_tds[2].text)
            spread_line = -r1_sp if r1_sp is not None else None

        spread_handle = clean_pct(r1_tds[3].text)
        spread_bets = clean_pct(r1_tds[4].text)

        total_line = clean_line(r2_tds[5 + r2_offset].text) if len(r2_tds) > 5 + r2_offset else clean_line(r1_tds[5].text)
        total_handle = clean_pct(r1_tds[6].text)
        total_bets = clean_pct(r1_tds[7].text)

        ml_line = clean_line(r2_tds[8 + r2_offset].text) if len(r2_tds) > 8 + r2_offset else None
        if ml_line is None and len(r1_tds) > 8:
            r1_ml = clean_line(r1_tds[8].text)
            if r1_ml is not None:
                ml_line = -r1_ml if abs(r1_ml) <= 105 else (- (r1_ml + 20) if r1_ml > 0 else (abs(r1_ml) - 20))

        ml_handle = clean_pct(r1_tds[9].text)
        ml_bets = clean_pct(r1_tds[10].text)

        return {
            "record_time": record_time,
            "away_team": away_team,
            "home_team": home_team,
            "spread_line": spread_line,
            "spread_handle": spread_handle,
            "spread_bets": spread_bets,
            "total_line": total_line,
            "total_handle": total_handle,
            "total_bets": total_bets,
            "ml_line": ml_line,
            "ml_handle": ml_handle,
            "ml_bets": ml_bets
        }
    except Exception as e:
        print(f"Error parsing splits history HTML: {e}")
        return None

def main():
    parser = argparse.ArgumentParser(description="Download and analyze betting splits line history pages from VSiN.")
    parser.add_argument("--days", type=int, default=7, help="Query games from the last N days (default: 7).")
    parser.add_argument("--port", type=str, default="9222", help="Chrome remote debugging port (default: 9222).")
    parser.add_argument("--sleep_time", type=int, default=10, help="Time to sleep between downloads (default: 10).")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be downloaded without actually downloading.")
    parser.add_argument("--limit", type=int, default=None, help="Limit the number of games to download/process.")
    parser.add_argument("--dk-only", action="store_true", help="Only download/process DraftKings (DK) splits history.")
    parser.add_argument("--circa-only", action="store_true", help="Only download/process Circa (CIRCA) splits history.")
    parser.add_argument("--import-db", "--import_db", action="store_true", dest="import_db", help="UPSERT latest scraped record into sports.data table.")
    parser.add_argument("--check-stale", "--check_stale", action="store_true", dest="check_stale", help="Select current DB values, compare them with scraped data, and print discrepancies.")
    parser.add_argument("--no-download", "--no_download", action="store_true", dest="no_download", help="Skip downloading files and parse existing files directly.")
    parser.add_argument("--sport", type=str, default="%WNBA%", help="Sport to query (default: WNBA).")
    
    args = parser.parse_args()

    if args.dk_only and args.circa_only:
        print("Error: Cannot specify both --dk-only and --circa-only.", file=sys.stderr)
        sys.exit(1)

    print(f"Connecting to database...")
    try:
        conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
    except Exception as e:
        print(f"Error: Unable to connect to the database: {e}", file=sys.stderr)
        sys.exit(1)
    
    conn.autocommit = True
    cur = conn.cursor()

    query = """
        SELECT id, sport, date, dk_id, away_team, home_team, is_final
        FROM sports.data
        WHERE date >= CURRENT_DATE - %s * INTERVAL '1 day'
          AND dk_id LIKE %s
        ORDER BY date DESC, id DESC
    """
    
    try:
        cur.execute(query, (args.days,args.sport))
        rows = cur.fetchall()
    except Exception as e:
        print(f"Error executing database query: {e}", file=sys.stderr)
        sys.exit(1)

    if not rows:
        print(f"No games with valid dk_id found in the last {args.days} days.")
        cur.close()
        conn.close()
        return

    print(f"Found {len(rows)} candidate games.")

    # Filter/Download loop
    processed_count = 0
    failure_count = 0

    for game_id, sport, game_date, dk_id, away_team, home_team, is_final in rows:
        if args.limit is not None and processed_count >= args.limit:
            print(f"Limit of {args.limit} reached. Stopping.")
            break

        date_str = game_date.strftime("%Y-%m-%d") if game_date else "unknown-date"
        print(f"\n--- Processing Game ID {game_id} ({date_str}): {away_team} @ {home_team} (Sport: {sport}, dk_id: {dk_id}) ---")

        downloads = []
        
        # DK URL and filename
        if not args.circa_only:
            dk_url = f"https://data.vsin.com/betting-splits/splits_history.php?gamecode={dk_id}&source=DK"
            dk_filename = os.path.join("selenium", f"dk-{dk_id}.html.gz")
            downloads.append(("DK", dk_url, dk_filename))
        
        # Circa URL and filename
        if not args.dk_only and is_circa_sport(sport):
            circa_url = f"https://data.vsin.com/betting-splits/splits_history.php?gamecode={dk_id}&source=CIRCA"
            circa_filename = os.path.join("selenium", f"circa-{dk_id}.html.gz")
            downloads.append(("CIRCA", circa_url, circa_filename))
        
        if not downloads:
            print("No sources selected or applicable for this game.")
            continue

        for source, url, output_file in downloads:
            file_exists = os.path.exists(output_file)
            
            if args.no_download:
                if not file_exists:
                    print(f"File not found: {output_file}. Skipping (no-download mode).")
                    continue
                print(f"Parsing local file (no-download mode): {output_file}")
            else:
                if args.dry_run:
                    print(f"[DRY-RUN] Would download {source} from: {url}")
                    print(f"[DRY-RUN] Target output: {output_file}")
                    continue
                
                file_mtime_after_start = False
                if file_exists and game_date:
                    try:
                        file_mtime_ts = os.path.getmtime(output_file)
                        game_start_ts = game_date.timestamp()
                        if file_mtime_ts >= game_start_ts:
                            file_mtime_after_start = True
                    except Exception:
                        pass

                if file_exists and is_final:
                    print(f"File already exists locally and game is final: {output_file}. Skipping download.")
                elif file_exists and file_mtime_after_start:
                    mtime_str = datetime.fromtimestamp(os.path.getmtime(output_file)).strftime("%Y-%m-%d %H:%M")
                    gdate_str = game_date.strftime("%Y-%m-%d %H:%M") if game_date else str(game_date)
                    print(f"File {output_file} modified ({mtime_str}) is >= match start time ({gdate_str}). Skipping download.")
                else:
                    print(f"Downloading {source} history split from {url}...")
                    print(f"Saving to: {output_file}")
                    
                    cmd = ["./test_dk_gz_cookie.py", url, output_file, str(args.port), str(args.sleep_time)]

                    exit_code = call(cmd)
                    if exit_code != 0:
                        print(f"Error: test_dk_gz_cookie.py failed with exit code {exit_code} for {source} download.")
                        failure_count += 1
                        if failure_count >= 2:
                            print("\nMultiple consecutive failures detected.")
                            print("Please ensure Google Chrome is running with remote debugging enabled on port 9222.")
                            print("You can run './open_chrome_debug.sh' to launch Chrome correctly.")
                        continue
                    else:
                        print(f"Successfully downloaded {source} for dk_id: {dk_id}")

            # Scrape latest split row (first row of history table)
            split_data = scrape_latest_split(output_file)
            if not split_data:
                print(f"Warning: Could not parse splits history from {output_file}")
                continue
            
            print(f"Latest Scraped Record ({source}):")
            print(f"  Date/Time: {split_data['record_time']}")
            print(f"  Away (Road): {split_data['away_team']}")
            print(f"  Home:        {split_data['home_team']}")
            print(f"  Road Splits:")
            print(f"    Spread Line: {split_data['spread_line']} | Handle: {split_data['spread_handle']}% | Bets: {split_data['spread_bets']}%")
            print(f"    Total Line:  {split_data['total_line']} | Handle: {split_data['total_handle']}% | Bets: {split_data['total_bets']}%")
            print(f"    Moneyline:   {split_data['ml_line']} | Handle: {split_data['ml_handle']}% | Bets: {split_data['ml_bets']}%")

            # Check Stale
            has_discrepancy = False
            if args.check_stale:
                if source == "DK":
                    check_query = """
                        SELECT tickets_dk, tickets_dk_t, tickets_dk_ml,
                               cash_dk, cash_dk_t, cash_dk_ml,
                               line_spread_dk, line_total_dk, line_moneyline_dk
                        FROM sports.data
                        WHERE dk_id = %s
                    """
                else:  # CIRCA
                    check_query = """
                        SELECT tickets_circa, tickets_circa_t, tickets_circa_ml,
                               cash_circa, cash_circa_t, cash_circa_ml
                        FROM sports.data
                        WHERE dk_id = %s
                    """
                
                try:
                    cur.execute(check_query, (dk_id,))
                    db_row = cur.fetchone()
                    if not db_row:
                        has_discrepancy = True
                        print(f"[STALE CHECK] Game with dk_id {dk_id} not found in database.")
                    else:
                        discrepancies = []
                        if source == "DK":
                            d_t_spr = check_diff(db_row[0], split_data["spread_bets"], "tickets_dk")
                            d_t_tot = check_diff(db_row[1], split_data["total_bets"], "tickets_dk_t")
                            d_t_ml  = check_diff(db_row[2], split_data["ml_bets"], "tickets_dk_ml")
                            d_c_spr = check_diff(db_row[3], split_data["spread_handle"], "cash_dk")
                            d_c_tot = check_diff(db_row[4], split_data["total_handle"], "cash_dk_t")
                            d_c_ml  = check_diff(db_row[5], split_data["ml_handle"], "cash_dk_ml")
                            d_l_spr = check_diff(db_row[6], split_data["spread_line"], "line_spread_dk")
                            d_l_tot = check_diff(db_row[7], split_data["total_line"], "line_total_dk")
                            d_l_ml  = check_diff(db_row[8], split_data["ml_line"], "line_moneyline_dk")
                            
                            for d in (d_t_spr, d_t_tot, d_t_ml, d_c_spr, d_c_tot, d_c_ml, d_l_spr, d_l_tot, d_l_ml):
                                if d: discrepancies.append(d)
                        else:  # CIRCA
                            d_t_spr = check_diff(db_row[0], split_data["spread_bets"], "tickets_circa")
                            d_t_tot = check_diff(db_row[1], split_data["total_bets"], "tickets_circa_t")
                            d_t_ml  = check_diff(db_row[2], split_data["ml_bets"], "tickets_circa_ml")
                            d_c_spr = check_diff(db_row[3], split_data["spread_handle"], "cash_circa")
                            d_c_tot = check_diff(db_row[4], split_data["total_handle"], "cash_circa_t")
                            d_c_ml  = check_diff(db_row[5], split_data["ml_handle"], "cash_circa_ml")
                            
                            for d in (d_t_spr, d_t_tot, d_t_ml, d_c_spr, d_c_tot, d_c_ml):
                                if d: discrepancies.append(d)
                                
                        if discrepancies:
                            has_discrepancy = True
                            print(f"[STALE CHECK] Discrepancies found for {away_team} @ {home_team} ({source}, dk_id: {dk_id}):")
                            for disc in discrepancies:
                                print(f"  - {disc}")
                        else:
                            print(f"[STALE CHECK] No discrepancies for {away_team} @ {home_team} ({source}, dk_id: {dk_id}).")
                except Exception as e:
                    print(f"Error checking stale database record: {e}")

            # Import/UPSERT DB
            if args.import_db:
                if args.check_stale and not has_discrepancy:
                    print(f"[IMPORT DB] Skipping DB update for {away_team} @ {home_team} ({source}) - no discrepancies found.")
                else:
                    if source == "DK":
                        import_query = """
                            UPDATE sports.data
                            SET cash_dk = %s,
                                cash_dk_ml = %s,
                                cash_dk_t = %s,
                                tickets_dk = %s,
                                tickets_dk_ml = %s,
                                tickets_dk_t = %s,
                                line_spread_dk = %s,
                                line_moneyline_dk = %s,
                                line_total_dk = %s,
                                modified_at = CURRENT_TIMESTAMP
                            WHERE dk_id = %s
                        """
                        params = (
                            split_data["spread_handle"],
                            split_data["ml_handle"],
                            split_data["total_handle"],
                            split_data["spread_bets"],
                            split_data["ml_bets"],
                            split_data["total_bets"],
                            split_data["spread_line"],
                            split_data["ml_line"],
                            split_data["total_line"],
                            dk_id
                        )
                    else:  # CIRCA
                        import_query = """
                            UPDATE sports.data
                            SET cash_circa = %s,
                                cash_circa_ml = %s,
                                cash_circa_t = %s,
                                tickets_circa = %s,
                                tickets_circa_ml = %s,
                                tickets_circa_t = %s,
                                modified_at = CURRENT_TIMESTAMP
                            WHERE dk_id = %s
                        """
                        params = (
                            split_data["spread_handle"],
                            split_data["ml_handle"],
                            split_data["total_handle"],
                            split_data["spread_bets"],
                            split_data["ml_bets"],
                            split_data["total_bets"],
                            dk_id
                        )
                    
                    try:
                        cur.execute(import_query, params)
                        print(f"[IMPORT DB] Successfully updated database for {away_team} @ {home_team} ({source}, dk_id: {dk_id}).")
                    except Exception as e:
                        print(f"Error importing record to database: {e}")

        processed_count += 1

    cur.close()
    conn.close()

    print("\n========================================")
    if args.dry_run:
        print("Dry run completed.")
    else:
        print(f"Processing finished. Processed games: {processed_count}, Failures: {failure_count}")

if __name__ == "__main__":
    main()
