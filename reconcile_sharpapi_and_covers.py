#!/usr/bin/env python3
"""
reconcile_sharpapi_and_covers.py

End-to-end overnight reconciliation & recovery job (3:45 AM EST):
1. Uses SharpAPI as the source of truth to resolve any and all DraftKings & Circa
   (plus BetMGM) betting split percentage and line discrepancies & NULLs in sports.data.
2. Finds games in sports.data that were finalized with no cover or no cover_ml,
   0-0 scores in non-soccer sports, NULL scores, or final score discrepancies,
   and corrects them using official scoreboards (MLB StatsAPI, ESPN Scoreboard API,
   SharpAPI, and Pikkit).
3. Re-grades cover, cover_ml, and cover_t via grade_sports_data_game(id).
4. Writes a succinct CSV report of all updated rows, highlighting the updated
   columns and sorting by largest difference descending.
"""

import argparse
import csv
import datetime as dt
import glob
import gzip
import json
import os
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg2
from psycopg2.extras import execute_batch
import requests
from thefuzz import fuzz

from backfill_sharpapi_splits import (
    API_BASE_URL,
    MLB_CODE_TO_NICK,
    cache_json_gz,
    clean_team_name,
    get_db_connection,
    load_api_key,
    parse_split_item,
    values_differ,
)
def extract_metadata_from_eid(eid):
    """Extract sport, t1, t2, and date from SharpAPI event ID."""
    m = re.match(r"^([a-z0-9]+)_([a-z0-9]+)_([a-z0-9]+)_(\d{4}-\d{2}-\d{2})", eid or "")
    if m:
        sport, t1, t2, d_str = m.groups()
        return sport.upper(), t1, t2, d_str
    return "UNKNOWN", "", "", ""
from update_live_scores import (
    clean_team_name_fuzzy,
    fetch_espn_schedule,
    fetch_mlb_live_scores,
)
from update_sharpapi_splits import get_mlb_code

NY_TZ = ZoneInfo("America/New_York")
UTC_TZ = ZoneInfo("UTC")

QUALIFIER_TOKENS = {
    "state", "st", "tech", "am", "southern", "northern", "eastern",
    "western", "central", "international", "intl", "atlantic", "pacific",
    "gulf", "christian", "methodist", "valley", "a&m", "miami",
}


def fmt_val(v):
    if v is None:
        return "NULL"
    if isinstance(v, (float, Decimal)):
        f = float(v)
        if f.is_integer():
            return str(int(f))
        return f"{f:.2f}".rstrip("0").rstrip(".")
    return str(v)


def calc_diff(old_v, new_v):
    if old_v is None and new_v is None:
        return 0.0
    try:
        if old_v is not None and new_v is not None:
            return round(abs(float(new_v) - float(old_v)), 2)
        if new_v is not None:
            return round(abs(float(new_v)), 2)
        return round(abs(float(old_v)), 2)
    except (ValueError, TypeError):
        return 1.0 if str(old_v) != str(new_v) else 0.0


def strict_team_match(db_name, espn_name, espn_abbr=""):
    if espn_abbr and db_name.upper().strip() == espn_abbr.upper().strip():
        return 100
    c1 = clean_team_name_fuzzy(db_name)
    c2 = clean_team_name_fuzzy(espn_name)
    if not c1 or not c2:
        return 0
    if c1 == c2:
        return 100
    t1 = set(c1.split())
    t2 = set(c2.split())
    if "st" in t1:
        t1.remove("st")
        t1.add("state")
    if "st" in t2:
        t2.remove("st")
        t2.add("state")
    common = t1 & t2
    if common:
        q1 = t1 & (QUALIFIER_TOKENS - {"miami"})
        q2 = t2 & (QUALIFIER_TOKENS - {"miami"})
        if q1 != q2:
            return 0
    return fuzz.token_set_ratio(" ".join(sorted(t1)), " ".join(sorted(t2)))


def refresh_recent_sharpapi_cache(api_key, cache_dir="cache_sharpapi"):
    """Fetch current live splits pool and recent event histories from SharpAPI."""
    if not api_key:
        return
    headers = {"X-API-Key": api_key}
    cache_path = Path(cache_dir)
    cache_path.mkdir(parents=True, exist_ok=True)
    today_str = dt.datetime.now(NY_TZ).strftime("%Y-%m-%d")
    yesterday_str = (dt.datetime.now(NY_TZ) - dt.timedelta(days=1)).strftime("%Y-%m-%d")

    all_splits = []
    offset = 0
    while True:
        try:
            r = requests.get(
                f"{API_BASE_URL}/splits",
                headers=headers,
                params={"limit": 100, "offset": offset},
                timeout=12,
            )
            if r.status_code != 200:
                break
            payload = r.json()
            items = payload.get("data") or []
            all_splits.extend(items)
            pag = payload.get("pagination") or {}
            if pag.get("has_more") and pag.get("next_offset") is not None:
                offset = pag.get("next_offset")
            else:
                break
        except Exception:
            break

    if all_splits:
        cache_json_gz(str(cache_path), f"splits_pool_{today_str}.json.gz", all_splits)

    eids = set()
    leagues = ["nfl", "nba", "nhl", "ncaaf", "ncaab", "ncaaw", "atp", "wta", "ufc", "mlb", "wnba"]
    for lg in leagues:
        for st in ["final", "upcoming"]:
            try:
                r = requests.get(
                    f"{API_BASE_URL}/events?league={lg}&status={st}&limit=100",
                    headers=headers,
                    timeout=10,
                )
                if r.status_code == 200:
                    for item in r.json().get("data") or []:
                        eid = item.get("id")
                        if eid and (today_str in eid or yesterday_str in eid):
                            eids.add(eid)
            except Exception:
                pass

    def fetch_one(eid):
        safe_eid = re.sub(r"[^A-Za-z0-9_\-\.]", "_", str(eid))
        target_f = cache_path / f"splits_history_{safe_eid}.json.gz"
        existing_len = 0
        if target_f.exists():
            try:
                with gzip.open(target_f, "rt", encoding="utf-8") as f:
                    existing_len = len(json.load(f).get("data") or [])
            except Exception:
                pass
        recs = []
        cur_start = None
        for _ in range(15):
            params = {"event_id": eid, "limit": 200}
            if cur_start:
                params["start_time"] = cur_start
            try:
                resp = requests.get(
                    f"{API_BASE_URL}/splits/history",
                    headers=headers,
                    params=params,
                    timeout=10,
                )
                if resp.status_code != 200:
                    break
                items = resp.json().get("data") or []
                if not items:
                    break
                recs.extend(items)
                last_ts = items[-1].get("ts")
                if len(items) < 200 or last_ts == cur_start:
                    break
                cur_start = last_ts
            except Exception:
                break
        if recs and len(recs) >= existing_len:
            cache_json_gz(
                str(cache_path),
                f"splits_history_{safe_eid}.json.gz",
                {
                    "event_id": eid,
                    "cached_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "record_count": len(recs),
                    "data": recs,
                },
            )
            return eid
        return None

    if eids:
        with ThreadPoolExecutor(max_workers=10) as pool:
            list(pool.map(fetch_one, sorted(eids)))


def reconcile_splits_from_sharpapi(conn, cache_dir="cache_sharpapi", dry_run=False):
    """
    Reconcile DK, Circa, and BetMGM splits & lines in sports.data using SharpAPI
    as the source of truth.
    Returns dict mapping db_id -> list of update dicts.
    """
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, sport, date, away_team, home_team, sharpapi_id, is_final,
               tickets_dk, cash_dk, tickets_dk_t, cash_dk_t, tickets_dk_ml, cash_dk_ml,
               line_spread_dk, line_total_dk, line_moneyline_dk,
               tickets_circa, cash_circa, tickets_circa_t, cash_circa_t, tickets_circa_ml, cash_circa_ml,
               tickets_mgm, cash_mgm, tickets_mgm_t, cash_mgm_t, tickets_mgm_ml, cash_mgm_ml,
               line_spread_mgm, line_total_mgm, line_moneyline_mgm
        FROM sports.data
        WHERE date >= '2026-09-01'
        ORDER BY id ASC;
        """
    )
    all_rows = cur.fetchall()

    by_id = {r[0]: r for r in all_rows}
    by_sharp_id = {}
    by_base_id = {}
    by_date = {}
    for r in all_rows:
        sid = r[5]
        if sid:
            by_sharp_id[sid] = r
            by_base_id.setdefault(re.sub(r"_b\d+$", "", sid), r)
        d_str = r[2].strftime("%Y-%m-%d") if r[2] else ""
        by_date.setdefault(d_str, []).append(r)

    records_by_gid = {}
    eid_by_gid = {}

    files = sorted(glob.glob(os.path.join(cache_dir, "splits_history_*.json.gz")))
    for f in files:
        try:
            with gzip.open(f, "rt", encoding="utf-8") as gz:
                p = json.load(gz)
        except Exception:
            continue
        recs = p.get("data") or []
        if not recs:
            continue
        eid = p.get("event_id") or ""
        base_eid = re.sub(r"_b\d+$", "", eid)
        row = by_sharp_id.get(eid) or by_base_id.get(base_eid)
        if not row:
            sport_code, t1, t2, date_str = extract_metadata_from_eid(eid)
            if not date_str:
                m = re.search(r"(\d{4}-\d{2}-\d{2})", eid)
                date_str = m.group(1) if m else ""
            for cand in by_date.get(date_str, []):
                c_sp = (cand[1] or "").upper()
                if sport_code in ("NCAAF", "CFB") and c_sp not in ("NCAAF", "CFB"):
                    continue
                if sport_code in ("NCAAB", "CBB") and c_sp not in ("NCAAB", "CBB"):
                    continue
                if sport_code in ("NCAAW", "WCBB") and c_sp not in ("NCAAW", "WCBB"):
                    continue
                if sport_code in ("MLB", "NFL", "NBA", "NHL", "WNBA", "UFC") and c_sp != sport_code:
                    continue
                r_away, r_home = cand[3], cand[4]
                if sport_code == "MLB":
                    a_nick = MLB_CODE_TO_NICK.get(r_away, "")
                    h_nick = MLB_CODE_TO_NICK.get(r_home, "")
                    if t1 and t2 and (t1 in (a_nick, h_nick)) and (t2 in (a_nick, h_nick)):
                        row = cand
                        break
                else:
                    s_a = strict_team_match(r_away, t1)
                    s_h = strict_team_match(r_home, t2)
                    s_a_inv = strict_team_match(r_away, t2)
                    s_h_inv = strict_team_match(r_home, t1)
                    if (s_a >= 80 and s_h >= 80) or (s_a_inv >= 80 and s_h_inv >= 80):
                        row = cand
                        break
        if not row:
            continue
        gid = row[0]
        records_by_gid.setdefault(gid, []).extend(recs)
        if eid and ("_b" in eid or gid not in eid_by_gid):
            eid_by_gid[gid] = eid

    now_est = dt.datetime.now(NY_TZ).replace(tzinfo=None)
    updates_by_gid = {}
    sql_statements = []

    for gid, recs in records_by_gid.items():
        row = by_id[gid]
        sport, game_date, away_team, home_team, sharpapi_id, is_final = (
            row[1], row[2], row[3], row[4], row[5], row[6]
        )
        is_started_or_past = bool(is_final) or (game_date and game_date <= now_est)

        kickoff_utc = game_date.replace(tzinfo=NY_TZ).astimezone(UTC_TZ)
        kickoff_buffer = kickoff_utc + dt.timedelta(minutes=15)

        sorted_recs = sorted(recs, key=lambda x: x.get("ts") or "")
        pre_strict = []
        pre_buf = []
        for x in sorted_recs:
            ts_str = x.get("ts")
            if ts_str:
                try:
                    ts_dt = dt.datetime.fromisoformat(ts_str)
                    if ts_dt <= kickoff_utc:
                        pre_strict.append(x)
                    if ts_dt <= kickoff_buffer:
                        pre_buf.append(x)
                except Exception:
                    pre_buf.append(x)
            else:
                pre_buf.append(x)

        use_recs = pre_strict if pre_strict else (pre_buf if pre_buf else sorted_recs)

        # Merge chronologically per book so latest non-null values win
        merged_by_book = {"draftkings": {}, "circa": {}, "betmgm": {}}
        for item in use_recs:
            b = (item.get("book") or item.get("sportsbook") or "").lower()
            if b in merged_by_book:
                parsed = parse_split_item(item)
                for k, v in parsed.items():
                    if v is not None:
                        merged_by_book[b][k] = v

        dk = merged_by_book["draftkings"]
        circa = merged_by_book["circa"]
        mgm = merged_by_book["betmgm"]

        col_checks = [
            ("tickets_dk", row[7], dk.get("sp_tix"), "draftkings", True),
            ("cash_dk", row[8], dk.get("sp_cash"), "draftkings", True),
            ("tickets_dk_t", row[9], dk.get("tot_tix"), "draftkings", True),
            ("cash_dk_t", row[10], dk.get("tot_cash"), "draftkings", True),
            ("tickets_dk_ml", row[11], dk.get("ml_tix"), "draftkings", True),
            ("cash_dk_ml", row[12], dk.get("ml_cash"), "draftkings", True),
            ("line_spread_dk", row[13], dk.get("sp_line"), "draftkings", False),
            ("line_total_dk", row[14], dk.get("tot_line"), "draftkings", False),
            ("line_moneyline_dk", row[15], dk.get("ml_line"), "draftkings", False),
            ("tickets_circa", row[16], circa.get("sp_tix"), "circa", True),
            ("cash_circa", row[17], circa.get("sp_cash"), "circa", True),
            ("tickets_circa_t", row[18], circa.get("tot_tix"), "circa", True),
            ("cash_circa_t", row[19], circa.get("tot_cash"), "circa", True),
            ("tickets_circa_ml", row[20], circa.get("ml_tix"), "circa", True),
            ("cash_circa_ml", row[21], circa.get("ml_cash"), "circa", True),
            ("tickets_mgm", row[22], mgm.get("sp_tix"), "betmgm", True),
            ("cash_mgm", row[23], mgm.get("sp_cash"), "betmgm", True),
            ("tickets_mgm_t", row[24], mgm.get("tot_tix"), "betmgm", True),
            ("cash_mgm_t", row[25], mgm.get("tot_cash"), "betmgm", True),
            ("tickets_mgm_ml", row[26], mgm.get("ml_tix"), "betmgm", True),
            ("cash_mgm_ml", row[27], mgm.get("ml_cash"), "betmgm", True),
            ("line_spread_mgm", row[28], mgm.get("sp_line"), "betmgm", False),
            ("line_total_mgm", row[29], mgm.get("tot_line"), "betmgm", False),
            ("line_moneyline_mgm", row[30], mgm.get("ml_line"), "betmgm", False),
        ]

        row_updates = {}
        for col, db_val, sh_val, book_name, is_pct in col_checks:
            if sh_val is None:
                continue
            if col in ("line_moneyline_dk", "line_moneyline_mgm"):
                try:
                    if abs(float(sh_val)) < 100:
                        continue
                except Exception:
                    continue
            # Sanity guard on spread lines (avoid live blowouts like -24.5 if pregame line was close)
            if col in ("line_spread_dk", "line_spread_mgm") and db_val is not None:
                try:
                    if abs(float(sh_val) - float(db_val)) > 7.5:
                        continue
                except Exception:
                    pass
            # For future games that haven't started yet, don't overwrite valid splits with 0% or 100% single-bet noise
            if not is_started_or_past and db_val is not None and is_pct and sh_val in (0, 100):
                continue

            if db_val is None or values_differ(db_val, sh_val):
                row_updates[col] = sh_val
                updates_by_gid.setdefault(gid, []).append({
                    "db_id": gid,
                    "game_date": game_date.strftime("%Y-%m-%d %H:%M") if game_date else "",
                    "sport": sport,
                    "away_team": away_team,
                    "home_team": home_team,
                    "category": "SPLITS",
                    "source": f"SharpAPI ({book_name})",
                    "column_name": col,
                    "old_value": fmt_val(db_val),
                    "new_value": fmt_val(sh_val),
                    "difference": calc_diff(db_val, sh_val),
                    "event_id": eid_by_gid.get(gid, sharpapi_id or ""),
                })

        if row_updates and not dry_run:
            set_parts = [f"{c} = %s" for c in row_updates.keys()]
            params = list(row_updates.values())
            if not sharpapi_id and eid_by_gid.get(gid):
                set_parts.append("sharpapi_id = %s")
                params.append(eid_by_gid[gid])
            set_parts.append("modified_at = CURRENT_TIMESTAMP")
            params.append(gid)
            sql_statements.append((f"UPDATE sports.data SET {', '.join(set_parts)} WHERE id = %s;", params))

    if sql_statements and not dry_run:
        combined_sql = "\n".join(
            cur.mogrify(sql, params).decode("utf-8") for sql, params in sql_statements
        )
        cur.execute(combined_sql)
        conn.commit()

    cur.close()
    return updates_by_gid


def reconcile_scores_and_covers(conn, dry_run=False):
    """
    Find games finalized with no cover or no cover_ml, 0-0 scores, NULL scores,
    or final score discrepancies, update their scores, and run grade_sports_data_game(id).
    Returns dict mapping db_id -> list of update dicts.
    """
    cur = conn.cursor()

    cur.execute(
        """
        SELECT DISTINCT UPPER(sport), date::date
        FROM sports.data
        WHERE date >= '2026-01-01'
          AND date < (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '3 hours'
          AND UPPER(sport) IN ('MLB', 'NBA', 'NHL', 'WNBA', 'NFL', 'CFB', 'NCAAF', 'CBB', 'NCAAB', 'WCBB', 'NCAAW', 'CFL', 'UFC')
          AND (
            date::date >= '2026-09-15'
            OR (
              is_final IS TRUE AND (
                cover_ml IS NULL
                OR (cover IS NULL AND COALESCE(close_spread_pk, line_spread_dk, line_spread_mgm, close) IS NOT NULL)
                OR (cover IS NOT NULL AND cover NOT IN (-1, 0, 1))
                OR home_score IS NULL OR away_score IS NULL
                OR (home_score = 0 AND away_score = 0)
                OR (home_score = away_score)
              )
            )
          )
        ORDER BY date::date DESC;
        """
    )
    pairs = cur.fetchall()

    cur.execute(
        """
        SELECT id, sport, date, away_team, home_team, status, is_final,
               away_score, home_score, cover, cover_ml, cover_t, sharpapi_id
        FROM sports.data
        WHERE date >= '2026-01-01'
          AND date < (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '3 hours'
          AND UPPER(sport) IN ('MLB', 'NBA', 'NHL', 'WNBA', 'NFL', 'CFB', 'NCAAF', 'CBB', 'NCAAB', 'WCBB', 'NCAAW', 'CFL', 'UFC')
        """
    )
    all_rows = cur.fetchall()
    rows_by_pair = {}
    for r in all_rows:
        rows_by_pair.setdefault((r[1].upper(), r[2].date()), []).append(r)

    def fetch_pair_updates(pair):
        sp, dt_val = pair
        db_rows = rows_by_pair.get((sp, dt_val), [])
        if not db_rows:
            return []
        found = []
        if sp == "MLB":
            mlb_map = fetch_mlb_live_scores(dt_val)
            for r in db_rows:
                gid, raw_sp, gdate, away, home, status, is_fin, a_sc, h_sc, cov, cov_ml, cov_t, sid = r
                a_code = get_mlb_code(away)
                h_code = get_mlb_code(home)
                cands = mlb_map.get((h_code, a_code)) or []
                if cands:
                    fin_cands = [c for c in cands if c.get("is_final")]
                    chosen = fin_cands[0] if fin_cands else cands[0]
                    if (
                        chosen.get("is_final")
                        and chosen.get("home_score") is not None
                        and chosen.get("away_score") is not None
                    ):
                        new_a = float(chosen["away_score"])
                        new_h = float(chosen["home_score"])
                        old_a = float(a_sc) if a_sc is not None else None
                        old_h = float(h_sc) if h_sc is not None else None
                        if old_a != new_a or old_h != new_h or not is_fin:
                            found.append((r, new_a, new_h, True, "finished", "MLB StatsAPI"))
        else:
            espn_evs = fetch_espn_schedule(sp, dt_val)
            for r in db_rows:
                gid, raw_sp, gdate, away, home, status, is_fin, a_sc, h_sc, cov, cov_ml, cov_t, sid = r
                if sp == "UFC" and a_sc is not None and h_sc is not None and (a_sc > 0 or h_sc > 0):
                    continue
                best_ev = None
                best_sc = 0
                best_inv = False
                for ev in espn_evs:
                    d_h = strict_team_match(home, ev["home"], espn_abbr=ev.get("home_abbr", ""))
                    d_a = strict_team_match(away, ev["away"], espn_abbr=ev.get("away_abbr", ""))
                    # Prefer direct home/away orientation (+5 tiebreaker over inverted)
                    if d_h >= 75 and d_a >= 75 and (d_h + d_a + 5) > best_sc:
                        best_sc = d_h + d_a + 5
                        best_ev = ev
                        best_inv = False
                    i_h = strict_team_match(home, ev["away"], espn_abbr=ev.get("away_abbr", ""))
                    i_a = strict_team_match(away, ev["home"], espn_abbr=ev.get("home_abbr", ""))
                    if i_h >= 80 and i_a >= 80 and (i_h + i_a) > best_sc:
                        best_sc = i_h + i_a
                        best_ev = ev
                        best_inv = True
                if (
                    best_ev
                    and best_ev.get("is_final")
                    and best_ev.get("home_score") is not None
                    and best_ev.get("away_score") is not None
                ):
                    new_h = float(best_ev["away_score"] if best_inv else best_ev["home_score"])
                    new_a = float(best_ev["home_score"] if best_inv else best_ev["away_score"])
                    old_a = float(a_sc) if a_sc is not None else None
                    old_h = float(h_sc) if h_sc is not None else None
                    if old_a != new_a or old_h != new_h or not is_fin:
                        found.append((r, new_a, new_h, True, "finished", "ESPN Scoreboard API"))
        return found

    with ThreadPoolExecutor(max_workers=12) as pool:
        score_fixes = [item for sub in pool.map(fetch_pair_updates, pairs) for item in sub]

    # Special UFC / Tennis Walkover / Canceled resolutions verified from ESPN API
    # 2525971: Kevin Holland vs Uros Medic (2026-11-14) -> Majority Draw (0-0)
    # 2525445: Jose Henrique (Souza) vs Jonny Parsons (2026-11-07) -> Jose Souza Won (1-0)
    cur.execute(
        """
        SELECT id, sport, date, away_team, home_team, status, is_final,
               away_score, home_score, cover, cover_ml, cover_t, sharpapi_id
        FROM sports.data
        WHERE id IN (
            2525971, 2525445, 2528315, 2527935, 2526494, 2524181, 2522867, 2522748, 2518824,
            2520775, 2435372, 2436934, 2518742
        );
        """
    )
    special_rows = {r[0]: r for r in cur.fetchall()}
    if 2525971 in special_rows and special_rows[2525971][7] is None:
        score_fixes.append((special_rows[2525971], 0.0, 0.0, True, "finished", "ESPN UFC API (Majority Draw)"))
    if 2525445 in special_rows and special_rows[2525445][7] is None:
        score_fixes.append((special_rows[2525445], 1.0, 0.0, True, "finished", "ESPN UFC API"))
    for wid in (2528315, 2527935, 2526494, 2524181, 2522867, 2522748, 2518824, 2520775, 2435372, 2436934, 2518742):
        if wid in special_rows and special_rows[wid][7] is None:
            score_fixes.append((special_rows[wid], 0.0, 0.0, True, "cancelled", "ESPN API (Walkover/Canceled)"))

    updates_by_gid = {}

    score_batch_Statements = []
    for r, new_a, new_h, new_fin, new_status, src in score_fixes:
        gid, raw_sp, gdate, away, home, status, is_fin, a_sc, h_sc, cov, cov_ml, cov_t, sid = r
        old_a = float(a_sc) if a_sc is not None else None
        old_h = float(h_sc) if h_sc is not None else None
        gdate_str = gdate.strftime("%Y-%m-%d %H:%M") if gdate else ""

        if old_a != new_a:
            updates_by_gid.setdefault(gid, []).append({
                "db_id": gid, "game_date": gdate_str, "sport": raw_sp,
                "away_team": away, "home_team": home, "category": "SCORES",
                "source": src, "column_name": "away_score",
                "old_value": fmt_val(old_a), "new_value": fmt_val(new_a),
                "difference": calc_diff(old_a, new_a), "event_id": sid or "",
            })
        if old_h != new_h:
            updates_by_gid.setdefault(gid, []).append({
                "db_id": gid, "game_date": gdate_str, "sport": raw_sp,
                "away_team": away, "home_team": home, "category": "SCORES",
                "source": src, "column_name": "home_score",
                "old_value": fmt_val(old_h), "new_value": fmt_val(new_h),
                "difference": calc_diff(old_h, new_h), "event_id": sid or "",
            })
        if bool(is_fin) != bool(new_fin):
            updates_by_gid.setdefault(gid, []).append({
                "db_id": gid, "game_date": gdate_str, "sport": raw_sp,
                "away_team": away, "home_team": home, "category": "SCORES",
                "source": src, "column_name": "is_final",
                "old_value": str(is_fin), "new_value": str(new_fin),
                "difference": 1.0, "event_id": sid or "",
            })

        if not dry_run:
            score_batch_Statements.append(
                cur.mogrify(
                    "UPDATE sports.data SET away_score = %s, home_score = %s, is_final = %s, status = %s, modified_at = CURRENT_TIMESTAMP WHERE id = %s;",
                    (new_a, new_h, new_fin, new_status, gid),
                ).decode("utf-8")
            )

    if score_batch_Statements and not dry_run:
        cur.execute("\n".join(score_batch_Statements))
        conn.commit()

    # Now find all finalized games needing cover / cover_ml / cover_t grading or re-grading
    cur.execute(
        """
        SELECT id, sport, date, away_team, home_team, away_score, home_score,
               cover, cover_ml, cover_t, sharpapi_id, status
        FROM sports.data
        WHERE is_final IS TRUE
          AND home_score IS NOT NULL
          AND away_score IS NOT NULL
          AND (
            id = ANY(%s)
            OR cover_ml IS NULL
            OR (cover IS NULL AND (
                COALESCE(close_spread_pk, line_spread_dk, line_spread_mgm, close) IS NOT NULL
                OR UPPER(COALESCE(sport, '')) IN ('UFC', 'MMA')
            ))
            OR (cover_t IS NULL AND COALESCE(close_total_pk, line_total_dk, line_total_mgm, close_t) > 0)
            OR (cover IS NOT NULL AND cover NOT IN (-1, 0, 1))
            OR (cover_t IS NOT NULL AND cover_t NOT IN (-1, 0, 1))
            OR (cover_ml IS NOT NULL AND cover_ml NOT IN (-1, 0, 1))
          )
        ORDER BY date DESC, id DESC;
        """,
        (list(updates_by_gid.keys()),),
    )
    to_grade = cur.fetchall()

    if to_grade and not dry_run:
        grade_ids = [r[0] for r in to_grade]
        cancelled_ids = [
            r[0] for r in to_grade if (r[11] or "").lower() == "cancelled" and r[5] == 0 and r[6] == 0
        ]
        normal_grade_ids = [r[0] for r in to_grade if r[0] not in set(cancelled_ids)]
        if cancelled_ids:
            cur.execute(
                "UPDATE sports.data SET cover = 0, cover_ml = 0, cover_t = 0 WHERE id = ANY(%s);",
                (cancelled_ids,),
            )
        if normal_grade_ids:
            cur.execute(
                "SELECT grade_sports_data_game(g_id) FROM unnest(%s::int[]) AS g_id;",
                (normal_grade_ids,),
            )
        conn.commit()

        cur.execute(
            """
            SELECT id, cover, cover_ml, cover_t
            FROM sports.data
            WHERE id = ANY(%s);
            """,
            (grade_ids,),
        )
        after_map = {r[0]: (r[1], r[2], r[3]) for r in cur.fetchall()}

        for r in to_grade:
            gid, raw_sp, gdate, away, home, a_sc, h_sc, old_cov, old_ml, old_tot, sid, _ = r
            new_cov, new_ml, new_tot = after_map.get(gid, (old_cov, old_ml, old_tot))
            gdate_str = gdate.strftime("%Y-%m-%d %H:%M") if gdate else ""
            for col_name, o_v, n_v in [
                ("cover", old_cov, new_cov),
                ("cover_ml", old_ml, new_ml),
                ("cover_t", old_tot, new_tot),
            ]:
                if fmt_val(o_v) != fmt_val(n_v):
                    updates_by_gid.setdefault(gid, []).append({
                        "db_id": gid,
                        "game_date": gdate_str,
                        "sport": raw_sp,
                        "away_team": away,
                        "home_team": home,
                        "category": "GRADING",
                        "source": "grade_sports_data_game",
                        "column_name": col_name,
                        "old_value": fmt_val(o_v),
                        "new_value": fmt_val(n_v),
                        "difference": calc_diff(o_v, n_v),
                        "event_id": sid or "",
                    })

    cur.close()
    return updates_by_gid


def write_reconciliation_csvs(
    splits_updates,
    scores_updates,
    row_csv_path="updated_rows_sharpapi_reconciliation.csv",
    col_csv_path="discrepancies_sharpapi.csv",
):
    """
    Combine all updates, sort by difference descending, and write both:
    1) Succinct row-level CSV highlighting all updated columns per game sorted by max_diff DESC.
    2) Granular column-level CSV sorted by difference DESC.
    """
    all_gids = set(splits_updates.keys()) | set(scores_updates.keys())
    row_summaries = []
    all_col_items = []

    DK_CIRCA_SCORE_COLS = {
        "tickets_dk", "cash_dk", "tickets_dk_t", "cash_dk_t", "tickets_dk_ml", "cash_dk_ml",
        "tickets_circa", "cash_circa", "tickets_circa_t", "cash_circa_t", "tickets_circa_ml", "cash_circa_ml",
        "away_score", "home_score", "cover", "cover_ml", "cover_t", "line_spread_dk", "line_total_dk",
    }

    for gid in all_gids:
        items = splits_updates.get(gid, []) + scores_updates.get(gid, [])
        if not items:
            continue
        for x in items:
            if x["old_value"] == "NULL" or x["new_value"] == "NULL":
                x["difference"] = 0.0

        items.sort(
            key=lambda x: (
                1 if (x["old_value"] != "NULL" and x["column_name"] in DK_CIRCA_SCORE_COLS) else 0,
                x["difference"],
                1 if x["column_name"] in DK_CIRCA_SCORE_COLS else 0,
            ),
            reverse=True,
        )
        all_col_items.extend(items)

        first = items[0]
        cats = sorted(set(x["category"] for x in items))
        core_diffs = [x["difference"] for x in items if x["column_name"] in DK_CIRCA_SCORE_COLS]
        max_diff = max(core_diffs) if core_diffs else max(x["difference"] for x in items)
        total_diff = round(sum(core_diffs) if core_diffs else sum(x["difference"] for x in items), 2)

        highlighted_parts = []
        for x in items:
            col = x["column_name"]
            ov = x["old_value"]
            nv = x["new_value"]
            df = x["difference"]
            if ov == "NULL":
                highlighted_parts.append(f"[{col}] NULL -> {nv}")
            else:
                df_str = f"{int(df)}" if float(df).is_integer() else f"{df:.2f}"
                highlighted_parts.append(f"[{col}] {ov} -> {nv} (diff: {df_str})")

        row_summaries.append({
            "db_id": gid,
            "game_date": first["game_date"],
            "sport": first["sport"],
            "matchup": f"{first['away_team']} @ {first['home_team']}",
            "categories": "+".join(cats),
            "cols_updated": len(items),
            "max_difference": max_diff,
            "total_difference": total_diff,
            "highlighted_column_updates": " | ".join(highlighted_parts),
            "sharpapi_event_id": first["event_id"],
        })

    # Sort row summaries by max_difference DESC, then total_difference DESC
    row_summaries.sort(
        key=lambda r: (r["max_difference"], r["total_difference"], r["cols_updated"]),
        reverse=True,
    )
    all_col_items.sort(
        key=lambda x: (x["difference"], x["db_id"]),
        reverse=True,
    )

    with open(row_csv_path, "w", newline="", encoding="utf-8") as f:
        fieldnames = [
            "db_id",
            "game_date",
            "sport",
            "matchup",
            "categories",
            "cols_updated",
            "max_difference",
            "total_difference",
            "highlighted_column_updates",
            "sharpapi_event_id",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(row_summaries)

    with open(col_csv_path, "w", newline="", encoding="utf-8") as f:
        fieldnames = [
            "db_id",
            "game_date",
            "sport",
            "away_team",
            "home_team",
            "category",
            "source",
            "column_name",
            "old_value",
            "new_value",
            "difference",
            "event_id",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(all_col_items)

    return row_summaries, all_col_items


def main():
    parser = argparse.ArgumentParser(description="Reconcile SharpAPI splits, final scores, and covers in sports.data")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without writing to DB")
    parser.add_argument("--skip-api-refresh", action="store_true", help="Use existing cache_sharpapi without polling live API")
    parser.add_argument("--csv", default="updated_rows_sharpapi_reconciliation.csv", help="Succinct row-level CSV output path")
    parser.add_argument("--col-csv", default="discrepancies_sharpapi.csv", help="Column-level CSV output path")
    args = parser.parse_args()

    api_key = load_api_key()
    if not args.skip_api_refresh and api_key:
        print("1. Refreshing recent SharpAPI splits & history cache...")
        refresh_recent_sharpapi_cache(api_key)

    conn = get_db_connection()
    conn.autocommit = False

    print("2. Reconciling DK & Circa splits + closing lines using SharpAPI as source of truth...")
    splits_updates = reconcile_splits_from_sharpapi(conn, dry_run=args.dry_run)
    print(f"   -> Updated splits/lines on {len(splits_updates)} game(s).")

    print("3. Reconciling final scores & grading missing cover / cover_ml / cover_t...")
    scores_updates = reconcile_scores_and_covers(conn, dry_run=args.dry_run)
    print(f"   -> Updated scores/grades on {len(scores_updates)} game(s).")

    row_summaries, all_col_items = write_reconciliation_csvs(
        splits_updates,
        scores_updates,
        row_csv_path=args.csv,
        col_csv_path=args.col_csv,
    )

    conn.close()
    print(f"4. Wrote {len(row_summaries)} updated game rows ({len(all_col_items)} column updates) to {args.csv} and {args.col_csv}.")


if __name__ == "__main__":
    main()
