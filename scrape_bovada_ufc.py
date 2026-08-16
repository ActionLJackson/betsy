#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Scrapes UFC/MMA betting odds, point spreads, moneylines, and total rounds from Bovada
and updates sports.data in PostgreSQL.

Endpoint: https://www.bovada.lv/services/sports/event/v2/events/A/description/ufc-mma
"""

import sys
import datetime as dt
import zoneinfo
import difflib
import psycopg2
from curl_cffi import requests

BOVADA_UFC_URL = "https://www.bovada.lv/services/sports/event/v2/events/A/description/ufc-mma"
TZ_EST = zoneinfo.ZoneInfo("America/New_York")


def get_db_connection():
    try:
        conn = psycopg2.connect("dbname='sports' user='postgres' host='localhost' port='5432'")
        conn.autocommit = True
        return conn
    except Exception as e:
        print(f"Error connecting to PostgreSQL database: {e}")
        sys.exit(1)


def match_fighter_name(n1, n2):
    if not n1 or not n2:
        return False
    c1 = n1.lower().strip()
    c2 = n2.lower().strip()
    if c1 == c2:
        return True
    if difflib.SequenceMatcher(None, c1, c2).ratio() >= 0.75:
        return True
    w1 = c1.split()
    w2 = c2.split()
    if w1 and w2 and w1[-1] == w2[-1] and (len(w1) == 1 or len(w2) == 1 or w1[0][0] == w2[0][0]):
        return True
    return False


def fetch_bovada_ufc_events():
    session = requests.Session(impersonate="chrome")
    try:
        resp = session.get(BOVADA_UFC_URL, timeout=12)
        if resp.status_code != 200:
            print(f"Bovada API returned HTTP {resp.status_code}")
            return []
        return resp.json()
    except Exception as e:
        print(f"Error fetching Bovada API: {e}")
        return []


def parse_bovada_ufc_fights(data):
    fights = []
    for section in data:
        path_desc = section.get("path", [{}])[0].get("description", "")
        if "UFC" not in path_desc.upper() and "MMA" not in path_desc.upper():
            continue

        events = section.get("events", [])
        for ev in events:
            desc = ev.get("description", "")
            if " vs " not in desc and " vs. " not in desc:
                continue

            # Parse competitors
            competitors = ev.get("competitors", [])
            home_name = None
            away_name = None
            for comp in competitors:
                if comp.get("home"):
                    home_name = comp.get("name")
                else:
                    away_name = comp.get("name")

            if not home_name or not away_name:
                parts = desc.replace(" vs. ", " vs ").split(" vs ")
                if len(parts) == 2:
                    away_name, home_name = parts[0].strip(), parts[1].strip()
                else:
                    continue

            start_ts = ev.get("startTime")
            if start_ts:
                dt_utc = dt.datetime.fromtimestamp(start_ts / 1000.0, tz=dt.timezone.utc)
                dt_est = dt_utc.astimezone(TZ_EST)
                event_date = dt_est.date()
            else:
                event_date = dt.date.today()

            spread_home = None
            spread_away = None
            ml_home = None
            ml_away = None
            total_rounds = None

            for dg in ev.get("displayGroups", []):
                for m in dg.get("markets", []):
                    m_desc = m.get("description", "")
                    outcomes = m.get("outcomes", [])

                    # Point Spread (Judges point spread handicaps e.g. -3.5, +3.5, -5.5, -9.5)
                    if m_desc in ("Point Spread", "Alternate Point Spread") and (spread_home is None or m_desc == "Point Spread"):
                        for o in outcomes:
                            name = o.get("description", "")
                            handicap = o.get("price", {}).get("handicap")
                            if handicap is not None:
                                try:
                                    h_val = float(handicap)
                                    if home_name and home_name.lower() in name.lower():
                                        spread_home = h_val
                                    elif away_name and away_name.lower() in name.lower():
                                        spread_away = h_val
                                except (ValueError, TypeError):
                                    pass

                    # Moneyline (Fight Winner)
                    if m_desc in ("Fight Winner", "Moneyline", "3-Way Moneyline") and ml_home is None:
                        for o in outcomes:
                            name = o.get("description", "")
                            price_us = o.get("price", {}).get("american")
                            if price_us:
                                try:
                                    p_val = int(str(price_us).replace("EVEN", "100"))
                                    if home_name and home_name.lower() in name.lower():
                                        ml_home = p_val
                                    elif away_name and away_name.lower() in name.lower():
                                        ml_away = p_val
                                except (ValueError, TypeError):
                                    pass

                    # Total Rounds (Over/Under)
                    if "Total Rounds" in m_desc and total_rounds is None:
                        for o in outcomes:
                            handicap = o.get("price", {}).get("handicap")
                            if handicap:
                                try:
                                    total_rounds = float(handicap)
                                    break
                                except (ValueError, TypeError):
                                    pass

            fights.append({
                "away_name": away_name,
                "home_name": home_name,
                "event_date": event_date,
                "spread_away": spread_away,
                "spread_home": spread_home,
                "ml_away": ml_away,
                "ml_home": ml_home,
                "total_rounds": total_rounds,
            })
    return fights


def update_bovada_ufc_in_db(fights, dry_run=False):
    conn = get_db_connection()
    cur = conn.cursor()

    updated_count = 0
    not_found_count = 0

    for f in fights:
        away_name = f["away_name"]
        home_name = f["home_name"]
        event_date = f["event_date"]
        spread_away = f["spread_away"]
        spread_home = f["spread_home"]
        ml_away = f["ml_away"]
        ml_home = f["ml_home"]
        total_rounds = f["total_rounds"]

        # 1. Look up existing candidate fights in sports.data within a 1-day window
        cur.execute("""
            SELECT id, away_team, home_team, sport, date, close, close_ml, close_t, total
            FROM sports.data
            WHERE date::date BETWEEN (%s::date - INTERVAL '1 day') AND (%s::date + INTERVAL '1 day')
              AND UPPER(sport) IN ('UFC', 'MMA')
            ORDER BY CASE WHEN UPPER(sport) = 'UFC' THEN 0 ELSE 1 END, id ASC
        """, (event_date, event_date))
        candidates = cur.fetchall()

        matched_row = None
        is_reversed = False

        for cand in candidates:
            cand_id, cand_away, cand_home, cand_sport, cand_date, cand_close, cand_close_ml, cand_close_t, cand_total = cand
            # Direct match
            if match_fighter_name(away_name, cand_away) and match_fighter_name(home_name, cand_home):
                matched_row = cand
                is_reversed = False
                break
            # Reversed match
            if match_fighter_name(home_name, cand_away) and match_fighter_name(away_name, cand_home):
                matched_row = cand
                is_reversed = True
                break

        if matched_row:
            cand_id, cand_away, cand_home, cand_sport, cand_date, cand_close, cand_close_ml, cand_close_t, cand_total = matched_row
            
            # If reversed, target values flip
            target_spread = spread_away if is_reversed else spread_home
            target_ml = ml_away if is_reversed else ml_home

            if dry_run:
                print(f"[DRY RUN] Would update ID {cand_id} ({cand_away} @ {cand_home}) | Spread: {target_spread} | ML: {target_ml} | Tot: {total_rounds}")
            else:
                cur.execute("""
                    UPDATE sports.data
                    SET close = COALESCE(%s, close),
                        close_ml = COALESCE(close_ml, %s),
                        close_t = COALESCE(close_t, %s),
                        total = COALESCE(total, %s)
                    WHERE id = %s
                    RETURNING id
                """, (target_spread, target_ml, total_rounds, total_rounds, cand_id))
                res = cur.fetchone()
                if res:
                    print(f"✅ [Bovada] Updated ID {cand_id}: {cand_away} @ {cand_home} | Spread: {target_spread} | ML: {target_ml} | Tot: {total_rounds}")
                    updated_count += 1
        else:
            print(f"⚠️ [Bovada] No DB match found: {away_name} vs {home_name} on {event_date}")
            not_found_count += 1

    cur.close()
    conn.close()
    print(f"\nBovada UFC update complete: {updated_count} updated, {not_found_count} unmapped.")


def main():
    dry_run = "--dry-run" in sys.argv
    print(f"=== Running Bovada UFC / MMA Odds & Spread Monitor ({'DRY RUN' if dry_run else 'LIVE'}) ===")
    data = fetch_bovada_ufc_events()
    if not data:
        print("No event data returned from Bovada.")
        return

    fights = parse_bovada_ufc_fights(data)
    print(f"Extracted {len(fights)} UFC/MMA bouts from Bovada.")
    update_bovada_ufc_in_db(fights, dry_run=dry_run)


if __name__ == "__main__":
    main()
