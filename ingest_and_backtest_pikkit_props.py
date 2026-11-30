#!/usr/bin/env python3
"""
ingest_and_backtest_pikkit_props.py

1. Ingests all cached Pikkit responses (`pikkit_splits/`, `pikkit_db/clean/`, and
   `~/tmp/responses/*.tar.gz`) into `sports.pikkit_prop_markets` with strict T-0 pre-game freeze.
2. Links `pk_event_id` -> `sports.data.id` (`pk_id` exact match + team/date fallback).
3. Grades historical player props (`NBA`, `NHL`, `NFL`, `MLB`, `WNBA`, `CFB`) via disk-cached
   ESPN summary boxscores (concurrent fetcher).
4. Runs the comprehensive Prop Goldmine backtest:
   - Standalone fades of uber-popular public Overs (by `paired_picks` & `over_pick_pct`, by sport & stat)
   - AI model ratio comparison (`0.50*OpenAI + 0.50*Claude` vs old `0.75*Gemini` vs `GPT-OSS`) on `temp.picks`
   - Capper vs Public Popularity Delta (`temp.picks` joined to `sports.pikkit_prop_markets`)
   - Confluence with gamewide sharp cash, total cash splits, and oriented line movement.
"""

import argparse
import collections
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import glob
import gzip
import json
import os
import re
import sys
import tarfile
import unicodedata
from typing import Any, Dict, List, Optional, Tuple

import psycopg2
from psycopg2.extras import RealDictCursor, execute_values
import requests

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

from pikkit_props_store import (
    ensure_pikkit_prop_table,
    extract_pikkit_props_from_event,
    upsert_pikkit_records_batch,
)

DB_DSN = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
BOX_CACHE_DIR = os.path.join(REPO_DIR, "cache_espn_boxscores")
REPORT_JSON_PATH = os.path.join(REPO_DIR, "todays_splits", "goldmine_props_backtest.json")

ESPN_SPORT_PATHS = {
    "NBA": ("basketball", "nba"),
    "WNBA": ("basketball", "wnba"),
    "NHL": ("hockey", "nhl"),
    "NFL": ("football", "nfl"),
    "CFB": ("football", "college-football"),
    "MLB": ("baseball", "mlb"),
}


def norm_name(s: str) -> str:
    if not s:
        return ""
    s_ascii = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode("ascii")
    s_clean = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b\.?", "", s_ascii.lower())
    s_clean = re.sub(r"[^a-z0-9]+", " ", s_clean).strip()
    return s_clean


def clean_team_words(s: str) -> set:
    s_clean = re.sub(r"[^a-z0-9\s]", " ", (s or "").lower())
    for compact, expanded in (
        ("trailblazers", "trail blazers portland"),
        ("bluejackets", "blue jackets columbus"),
        ("redwings", "red wings detroit"),
        ("mapleleafs", "maple leafs toronto"),
        ("goldenknights", "golden knights vegas"),
        ("whitesox", "white sox"),
        ("redsox", "red sox"),
        ("bluejays", "blue jays"),
        ("sixers", "76ers philadelphia"),
    ):
        if compact in s_clean:
            s_clean = s_clean.replace(compact, expanded)
    stop = {"the", "fc", "sc", "city", "state", "university", "college", "los", "las", "san", "new"}
    return {w for w in s_clean.split() if len(w) >= 3 and w not in stop}


def ingest_all_cached_pikkit_props(conn) -> Dict[str, int]:
    with conn.cursor() as cur:
        ensure_pikkit_prop_table(cur)
        conn.commit()

        # Load sports.data lookup maps
        cur.execute(
            """
            SELECT id, pk_id, UPPER(sport) AS sport, date, away_team, home_team
            FROM sports.data
            WHERE date >= '2026-04-01'
            """
        )
        by_pk_id: Dict[str, Tuple] = {}
        by_sport_date: Dict[Tuple[str, str], List[Tuple]] = collections.defaultdict(list)
        for gid, pk_id, sp, gdate, aw, hm in cur.fetchall():
            row_tup = (gid, sp, gdate, aw, hm)
            if pk_id:
                by_pk_id[str(pk_id).strip()] = row_tup
            if gdate and sp:
                by_sport_date[(sp, str(gdate)[:10])].append(row_tup)

    def match_sd_game(d: dict) -> Optional[Tuple]:
        info = d.get("info") or {}
        pid = str(info.get("_id") or "").strip()
        if pid and pid in by_pk_id:
            return by_pk_id[pid]
        ev_info = info.get("event_info") or {}
        lg = str(((ev_info.get("league") or {}).get("short") or "")).upper()
        sp_map = {"NBA": "NBA", "WNBA": "WNBA", "NHL": "NHL", "NFL": "NFL", "NCAAFB": "CFB", "MLB": "MLB", "NCAAM": "CBB"}
        sp = sp_map.get(lg, lg)
        st = info.get("start_time")
        if not st or not sp:
            return None
        try:
            from zoneinfo import ZoneInfo
            gd = dt.datetime.fromisoformat(st.replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York")).replace(tzinfo=None)
        except Exception:
            return None
        aw_full = ((ev_info.get("away") or {}).get("full") or "")
        hm_full = ((ev_info.get("home") or {}).get("full") or "")
        aw_w = clean_team_words(aw_full)
        hm_w = clean_team_words(hm_full)
        for d_off in (0, -1, 1):
            d_key = (gd.date() + dt.timedelta(days=d_off)).isoformat()
            for cand in by_sport_date.get((sp, d_key), []):
                c_aw = clean_team_words(cand[3])
                c_hm = clean_team_words(cand[4])
                if (aw_w & c_aw) and (hm_w & c_hm):
                    return cand
        return None

    # Gather files: process pre-game / archives FIRST or handle cleanly via UPSERT freeze!
    # Processing disk files + tar archives; UPSERT_PROPS_BATCH_SQL strictly preserves is_pregame=TRUE.
    seen_files = 0
    events_with_props = 0
    total_records = 0
    batch: List[Dict[str, Any]] = []

    def flush_batch():
        nonlocal total_records, batch
        if not batch:
            return
        # Deduplicate batch by (pk_event_id, market_key, line_value), preferring is_pregame & prop_market
        dedup: Dict[Tuple[str, str, float], Dict[str, Any]] = {}
        for r in batch:
            k = (r["pk_event_id"], r["market_key"], r["line_value"])
            prev = dedup.get(k)
            if not prev:
                dedup[k] = r
            else:
                if (r["is_pregame"] and not prev["is_pregame"]) or (
                    r["is_pregame"] == prev["is_pregame"] and r["source_type"] == "prop_market" and prev["source_type"] != "prop_market"
                ):
                    dedup[k] = r
        with conn.cursor() as c_up:
            total_records += upsert_pikkit_records_batch(c_up, list(dedup.values()))
        conn.commit()
        batch = []

    def process_dict(d: dict):
        nonlocal seen_files, events_with_props, batch
        seen_files += 1
        if not isinstance(d, dict):
            return
        if not d.get("popular_prop_markets") and not d.get("popular_picks") and not d.get("_pregame_snapshot"):
            return
        matched = match_sd_game(d)
        sd_id, sp_ov, gd_ov, aw_ov, hm_ov = matched if matched else (None, None, None, None, None)
        recs = extract_pikkit_props_from_event(
            d,
            sports_data_id=sd_id,
            sport_override=sp_ov,
            game_date_override=gd_ov,
            away_override=aw_ov,
            home_override=hm_ov,
        )
        if recs:
            events_with_props += 1
            batch.extend(recs)
            if len(batch) >= 4000:
                flush_batch()

    # 1. Scan tar archives first (rich historical pre-game responses)
    for apath in sorted(glob.glob(os.path.expanduser("~/tmp/responses/*.tar*"))):
        if not os.path.isfile(apath):
            continue
        print(f"[ingest] Scanning archive {apath}...")
        try:
            with tarfile.open(apath, "r:*") as tf:
                for member in tf:
                    if not member.isfile() or not os.path.basename(member.name).startswith("response_"):
                        continue
                    try:
                        fobj = tf.extractfile(member)
                        if not fobj:
                            continue
                        if member.name.endswith(".gz"):
                            with gzip.GzipFile(fileobj=fobj) as gzf:
                                d = json.load(gzf)
                        else:
                            d = json.loads(fobj.read().decode("utf-8", errors="replace"))
                        process_dict(d)
                    except Exception:
                        continue
        except Exception as exc:
            print(f"[ingest] Archive warning {apath}: {exc}", file=sys.stderr)

    # 2. Scan disk cache dirs (`pikkit_db/clean` and `pikkit_splits`)
    for sdir in (os.path.join(REPO_DIR, "pikkit_db", "clean"), os.path.join(REPO_DIR, "pikkit_splits")):
        if not os.path.isdir(sdir):
            continue
        files = sorted(glob.glob(os.path.join(sdir, "response_*.json*")))
        print(f"[ingest] Scanning {len(files)} files in {sdir}...")
        for fp in files:
            try:
                if fp.endswith(".gz"):
                    with gzip.open(fp, "rt", encoding="utf-8") as f:
                        d = json.load(f)
                else:
                    with open(fp, "r", encoding="utf-8") as f:
                        d = json.load(f)
                process_dict(d)
            except Exception:
                continue

    flush_batch()

    # Backfill sports_data_id for any rows whose pk_event_id matches sports.data.pk_id
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE sports.pikkit_prop_markets pm
            SET sports_data_id = d.id,
                sport = COALESCE(NULLIF(pm.sport, ''), UPPER(d.sport)),
                game_date = COALESCE(pm.game_date, d.date),
                away_team = COALESCE(NULLIF(pm.away_team, ''), d.away_team),
                home_team = COALESCE(NULLIF(pm.home_team, ''), d.home_team)
            FROM sports.data d
            WHERE pm.sports_data_id IS NULL
              AND d.pk_id = pm.pk_event_id
            """
        )
        conn.commit()

    return {
        "files_scanned": seen_files,
        "events_with_props": events_with_props,
        "records_upserted": total_records,
    }


def _fetch_json_cached(cache_rel: str, url: str, params: Optional[dict] = None, force_refresh: bool = False) -> dict:
    os.makedirs(BOX_CACHE_DIR, exist_ok=True)
    cpath = os.path.join(BOX_CACHE_DIR, cache_rel + ".json.gz")
    if not force_refresh and os.path.isfile(cpath) and os.path.getsize(cpath) > 20:
        try:
            with gzip.open(cpath, "rt", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    try:
        resp = requests.get(url, params=params, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
        if resp.status_code == 200:
            data = resp.json()
            tmp = cpath + ".tmp"
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, cpath)
            return data
    except Exception:
        pass
    return {}


def get_espn_scoreboard(sport: str, yyyymmdd: str) -> List[dict]:
    sp_path = ESPN_SPORT_PATHS.get(sport.upper())
    if not sp_path:
        return []
    url = f"https://site.api.espn.com/apis/site/v2/sports/{sp_path[0]}/{sp_path[1]}/scoreboard"
    params = {"dates": yyyymmdd, "limit": 200}
    if sport.upper() == "CFB":
        params["groups"] = "80"
    cache_key = f"sb_{sport.upper()}_{yyyymmdd}"
    data = _fetch_json_cached(cache_key, url, params=params)
    events = data.get("events") or []
    # If a cached scoreboard snapshot was saved mid-slate while games were still in progress
    # (completed == False), refresh it from ESPN so late games can be graded once finished.
    if events and any(not ((ev.get("status") or {}).get("type") or {}).get("completed") for ev in events):
        data = _fetch_json_cached(cache_key, url, params=params, force_refresh=True)
        events = data.get("events") or []
    return events


def get_espn_summary(sport: str, espn_event_id: str) -> dict:
    sp_path = ESPN_SPORT_PATHS.get(sport.upper())
    if not sp_path:
        return {}
    url = f"https://site.api.espn.com/apis/site/v2/sports/{sp_path[0]}/{sp_path[1]}/summary"
    return _fetch_json_cached(f"sum_{sport.upper()}_{espn_event_id}", url, params={"event": str(espn_event_id)})


def parse_boxscore_player_stats(sport: str, summary_json: dict) -> Dict[str, Dict[str, float]]:
    """Extracts normalized player_name -> {canonical_stat: float_value} from ESPN summary boxscore."""
    sp = sport.upper()
    out: Dict[str, Dict[str, float]] = {}
    players_groups = ((summary_json.get("boxscore") or {}).get("players")) or []
    if not players_groups:
        return out

    raw_by_player: Dict[str, Dict[str, Any]] = collections.defaultdict(dict)

    for t_grp in players_groups:
        for st_blk in (t_grp.get("statistics") or []):
            cat_name = str(st_blk.get("name") or st_blk.get("type") or "").strip().lower()
            labels = [str(l).strip().upper() for l in (st_blk.get("labels") or [])]
            for ath in (st_blk.get("athletes") or []):
                if ath.get("didNotPlay"):
                    continue
                disp = ((ath.get("athlete") or {}).get("displayName")) or ""
                p_norm = norm_name(disp)
                if not p_norm:
                    continue
                stats = ath.get("stats") or []
                if not stats or len(stats) != len(labels):
                    continue
                smap = dict(zip(labels, stats))
                p_entry = raw_by_player[p_norm]
                for k, v in smap.items():
                    if cat_name:
                        p_entry[f"{cat_name}.{k}"] = v
                    p_entry.setdefault(k, v)

    def fnum(val: Any) -> float:
        if val in (None, "", "--", "-"):
            return 0.0
        try:
            return float(val)
        except Exception:
            return 0.0

    def split_pair(val: Any, sep: str = "-") -> Tuple[float, float]:
        s = str(val or "")
        if sep in s:
            parts = s.split(sep, 1)
            return fnum(parts[0]), fnum(parts[1])
        return fnum(val), 0.0

    for p_norm, raw in raw_by_player.items():
        rec: Dict[str, float] = {}
        if sp in ("NBA", "WNBA"):
            min_str = str(raw.get("MIN") or "").strip()
            if min_str in ("0", "0:00", "--", ""):
                continue
            pts = fnum(raw.get("PTS"))
            reb = fnum(raw.get("REB"))
            ast = fnum(raw.get("AST"))
            stl = fnum(raw.get("STL"))
            blk = fnum(raw.get("BLK"))
            tov = fnum(raw.get("TO"))
            threes_m, _ = split_pair(raw.get("3PT"), "-")
            dd_cats = sum(1 for x in (pts, reb, ast, stl, blk) if x >= 10.0)
            rec = {
                "points": pts,
                "rebounds": reb,
                "assists": ast,
                "threes": threes_m,
                "steals": stl,
                "blocks": blk,
                "turnovers": tov,
                "pts_reb_ast": pts + reb + ast,
                "pts_reb": pts + reb,
                "pts_ast": pts + ast,
                "reb_ast": reb + ast,
                "stl_blk": stl + blk,
                "double_double": 1.0 if dd_cats >= 2 else 0.0,
                "triple_double": 1.0 if dd_cats >= 3 else 0.0,
            }
        elif sp == "NHL":
            g = fnum(raw.get("G"))
            a = fnum(raw.get("A"))
            sog = fnum(raw.get("S") if "S" in raw else raw.get("SOG"))
            bs = fnum(raw.get("BS"))
            sv = fnum(raw.get("SV"))
            rec = {
                "goals": g,
                "assists": a,
                "points": g + a,
                "shots": sog,
                "blocked_shots": bs,
                "saves": sv,
            }
        elif sp in ("NFL", "CFB"):
            p_yds = fnum(raw.get("passing.YDS"))
            p_td = fnum(raw.get("passing.TD"))
            p_int = fnum(raw.get("passing.INT"))
            comp, att = split_pair(raw.get("passing.C/ATT"), "/")
            ru_yds = fnum(raw.get("rushing.YDS"))
            ru_att = fnum(raw.get("rushing.CAR"))
            ru_td = fnum(raw.get("rushing.TD"))
            ru_long = fnum(raw.get("rushing.LONG"))
            re_yds = fnum(raw.get("receiving.YDS"))
            re_rec = fnum(raw.get("receiving.REC"))
            re_td = fnum(raw.get("receiving.TD"))
            re_long = fnum(raw.get("receiving.LONG"))
            kr_td = fnum(raw.get("kickreturns.TD")) + fnum(raw.get("puntreturns.TD"))
            fg_m, _ = split_pair(raw.get("kicking.FG"), "/")
            k_pts = fnum(raw.get("kicking.PTS"))
            rec = {
                "passing_yards": p_yds,
                "pass_tds": p_td,
                "interceptions": p_int,
                "pass_completions": comp,
                "pass_attempts": att,
                "rushing_yards": ru_yds,
                "rush_attempts": ru_att,
                "receiving_yards": re_yds,
                "receptions": re_rec,
                "rush_rec_yards": ru_yds + re_yds,
                "longest_rush": ru_long,
                "longest_rec": re_long,
                "touchdowns": ru_td + re_td + kr_td,
                "fg_made": fg_m,
                "kicking_points": k_pts,
            }
        elif sp == "MLB":
            has_bat = any(k.startswith("batting.") for k in raw)
            has_pit = any(k.startswith("pitching.") for k in raw)
            if has_bat:
                h = fnum(raw.get("batting.H"))
                r = fnum(raw.get("batting.R"))
                rbi = fnum(raw.get("batting.RBI"))
                hr = fnum(raw.get("batting.HR"))
                bb = fnum(raw.get("batting.BB"))
                bk = fnum(raw.get("batting.K") if "batting.K" in raw else raw.get("batting.SO"))
                rec.update({
                    "hits": h,
                    "runs": r,
                    "rbis": rbi,
                    "home_runs": hr,
                    "hits_runs_rbi": h + r + rbi,
                    "runs_rbi": r + rbi,
                    "batter_walks": bb,
                    "batter_strikeouts": bk,
                })
            if has_pit:
                ip_str = str(raw.get("pitching.IP") or "0")
                if "." in ip_str:
                    ip_whole, ip_rem = ip_str.split(".", 1)
                    outs = int(float(ip_whole)) * 3 + int(ip_rem[:1] or 0)
                else:
                    outs = int(fnum(ip_str)) * 3
                pk = fnum(raw.get("pitching.K") if "pitching.K" in raw else raw.get("pitching.SO"))
                ph = fnum(raw.get("pitching.H"))
                per = fnum(raw.get("pitching.ER"))
                pbb = fnum(raw.get("pitching.BB"))
                rec.update({
                    "pitcher_strikeouts": float(pk),
                    "strikeouts": float(pk),
                    "pitching_outs": float(outs),
                    "hits_allowed": float(ph),
                    "earned_runs": float(per),
                    "pitcher_walks": float(pbb),
                })
        if rec:
            out[p_norm] = rec

    return out


def grade_pikkit_props_via_espn(conn, lookback_days: int = 7) -> int:
    """Grades completed games in sports.pikkit_prop_markets using cached/concurrent ESPN boxscores."""
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT DISTINCT pm.pk_event_id,
                            UPPER(pm.sport) AS sport,
                            COALESCE(d.date, pm.game_date) AS gdate,
                            COALESCE(d.away_team, pm.away_team) AS away_team,
                            COALESCE(d.home_team, pm.home_team) AS home_team
            FROM sports.pikkit_prop_markets pm
            LEFT JOIN sports.data d ON d.id = pm.sports_data_id
            WHERE pm.over_outcome IS NULL
              AND UPPER(pm.sport) IN ('NBA', 'WNBA', 'NHL', 'NFL', 'CFB', 'MLB')
              AND COALESCE(d.date, pm.game_date) < (NOW() - INTERVAL '4 hours')
              AND COALESCE(d.date, pm.game_date) >= (NOW() - (%s || ' days')::interval)
            """,
            (str(lookback_days),),
        )
        events = [dict(r) for r in cur.fetchall()]

    if not events:
        return 0

    print(f"[grade] Resolving ESPN boxscores for {len(events)} ungraded completed prop events...")

    # 1. Fetch unique (sport, date_str) scoreboards concurrently
    needed_sbs = set()
    for ev in events:
        gd = ev["gdate"]
        if not gd:
            continue
        bdate = gd.date() if hasattr(gd, "date") else dt.date.fromisoformat(str(gd)[:10])
        needed_sbs.add((ev["sport"], bdate.strftime("%Y%m%d")))

    sb_map: Dict[Tuple[str, str], List[dict]] = {}
    with ThreadPoolExecutor(max_workers=16) as ex:
        fut_map = {ex.submit(get_espn_scoreboard, sp, dstr): (sp, dstr) for sp, dstr in needed_sbs}
        for f in as_completed(fut_map):
            sb_map[fut_map[f]] = f.result() or []

    # 2. Match each Pikkit event to its ESPN event_id
    event_to_espn: Dict[str, Tuple[str, str]] = {}
    for ev in events:
        gd = ev["gdate"]
        if not gd:
            continue
        bdate = gd.date() if hasattr(gd, "date") else dt.date.fromisoformat(str(gd)[:10])
        dstr = bdate.strftime("%Y%m%d")
        sp = ev["sport"]
        aw_w = clean_team_words(ev["away_team"])
        hm_w = clean_team_words(ev["home_team"])
        for sb_ev in sb_map.get((sp, dstr), []):
            if not ((sb_ev.get("status") or {}).get("type") or {}).get("completed"):
                continue
            ev_text = clean_team_words(sb_ev.get("name") or "")
            if (aw_w & ev_text) and (hm_w & ev_text):
                event_to_espn[ev["pk_event_id"]] = (sp, str(sb_ev["id"]))
                break

    print(f"[grade] Matched {len(event_to_espn)}/{len(events)} completed events to ESPN event IDs.")
    if not event_to_espn:
        return 0

    # 3. Fetch ESPN summaries concurrently
    unique_espn = set(event_to_espn.values())
    stats_by_espn: Dict[Tuple[str, str], Dict[str, Dict[str, float]]] = {}
    with ThreadPoolExecutor(max_workers=20) as ex:
        fut_sum = {ex.submit(get_espn_summary, sp, eid): (sp, eid) for sp, eid in unique_espn}
        for f in as_completed(fut_sum):
            key = fut_sum[f]
            summ = f.result() or {}
            stats_by_espn[key] = parse_boxscore_player_stats(key[0], summ)

    # 4. Grade all ungraded rows for matched events (reconnect if idle connection closed during HTTP fetches)
    if conn.closed:
        conn = psycopg2.connect(DB_DSN)
    else:
        try:
            with conn.cursor() as _chk:
                _chk.execute("SELECT 1")
        except Exception:
            conn = psycopg2.connect(DB_DSN)
    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(
            """
            SELECT id, pk_event_id, player_name, stat_type, line_value
            FROM sports.pikkit_prop_markets
            WHERE over_outcome IS NULL
              AND pk_event_id = ANY(%s)
            """,
            (list(event_to_espn.keys()),),
        )
        prop_rows = cur.fetchall()

    updates = []
    for pr in prop_rows:
        espn_key = event_to_espn.get(pr["pk_event_id"])
        if not espn_key:
            continue
        p_stats_map = stats_by_espn.get(espn_key) or {}
        if not p_stats_map:
            continue
        pn = norm_name(pr["player_name"])
        if not pn:
            continue
        ath_stats = p_stats_map.get(pn)
        if not ath_stats:
            # Fallback substring match if unique
            cands = [v for k, v in p_stats_map.items() if (pn in k or k in pn) and len(pn) >= 5]
            if len(cands) == 1:
                ath_stats = cands[0]
        if not ath_stats:
            continue
        st = pr["stat_type"]
        if st not in ath_stats:
            continue
        actual = float(ath_stats[st])
        line = float(pr["line_value"])
        if abs(actual - line) < 1e-6:
            outcome = None  # Push
        elif actual > line:
            outcome = 1
        else:
            outcome = 0
        updates.append((pr["id"], actual, outcome))

    if updates:
        with conn.cursor() as cur:
            execute_values(
                cur,
                """
                UPDATE sports.pikkit_prop_markets AS pm
                SET actual_stat = v.actual_stat::double precision,
                    over_outcome = v.over_outcome::smallint,
                    graded_at = NOW()
                FROM (VALUES %s) AS v(id, actual_stat, over_outcome)
                WHERE pm.id = v.id::int
                """,
                updates,
                page_size=1000,
            )
        conn.commit()
    print(f"[grade] Graded {len(updates)} individual player prop market lines via ESPN boxscores.")
    return len(updates)


def calc_pnl_1u_flat(won: bool, dec_odds: Optional[float], default_dec: float = 1.8696) -> float:
    """1.0u flat stake P&L at actual decimal odds (clamped to realistic prop bounds if missing)."""
    d = float(dec_odds) if (dec_odds is not None and 1.30 <= float(dec_odds) <= 3.60) else default_dec
    return (d - 1.0) if won else -1.0


def summarize_bets(bets: List[Tuple[bool, Optional[float]]]) -> Dict[str, Any]:
    if not bets:
        return {"n": 0, "wins": 0, "losses": 0, "win_pct": 0.0, "net_u": 0.0, "roi_pct": 0.0}
    wins = sum(1 for w, _ in bets if w)
    losses = len(bets) - wins
    net_u = sum(calc_pnl_1u_flat(w, od) for w, od in bets)
    return {
        "n": len(bets),
        "wins": wins,
        "losses": losses,
        "win_pct": round(100.0 * wins / len(bets), 2),
        "net_u": round(net_u, 2),
        "roi_pct": round(100.0 * net_u / len(bets), 2),
    }


def run_goldmine_backtest(conn) -> Dict[str, Any]:
    report: Dict[str, Any] = {"generated_at": dt.datetime.now().isoformat()}

    with conn.cursor(cursor_factory=RealDictCursor) as cur:
        # Inventory summary
        cur.execute(
            """
            SELECT COUNT(*) AS total_rows,
                   COUNT(*) FILTER (WHERE is_pregame IS TRUE AND source_type = 'prop_market') AS pregame_two_way_rows,
                   COUNT(DISTINCT pk_event_id) FILTER (WHERE is_pregame IS TRUE AND source_type = 'prop_market') AS pregame_events,
                   COUNT(*) FILTER (WHERE is_pregame IS TRUE AND source_type = 'prop_market' AND over_outcome IS NOT NULL) AS graded_pregame_two_way
            FROM sports.pikkit_prop_markets
            """
        )
        inv = dict(cur.fetchone())
        report["inventory"] = inv
        print(f"\n=== PROP GOLDMINE INVENTORY ===\n  {inv}")

        # Fetch all graded pre-game two-way standard props (1.55 <= under_odds_dec <= 2.45 so we only test real standard O/U lines, zero alt-line bias!)
        cur.execute(
            """
            SELECT pm.*,
                   d.tickets_dk_t, d.cash_dk_t, d.tickets_circa_t, d.cash_circa_t,
                   d.tickets_pk_t, d.cash_pk_t, d.lm_total_change_pk,
                   d.tickets_dk, d.cash_dk, d.tickets_circa, d.cash_circa,
                   d.tickets_pk, d.cash_pk, d.lm_spread_change_pk, d.lm_ml_change_pk
            FROM sports.pikkit_prop_markets pm
            LEFT JOIN sports.data d ON d.id = pm.sports_data_id
            WHERE pm.is_pregame IS TRUE
              AND pm.source_type = 'prop_market'
              AND pm.over_outcome IS NOT NULL
              AND pm.paired_picks >= 10
              AND (pm.under_odds_dec IS NULL OR (pm.under_odds_dec >= 1.55 AND pm.under_odds_dec <= 2.45))
              AND (pm.over_odds_dec IS NULL OR (pm.over_odds_dec >= 1.55 AND pm.over_odds_dec <= 2.45))
            """
        )
        graded_props = [dict(r) for r in cur.fetchall()]

        # ------------------------------------------------------------------
        # 1. HYPOTHESIS A: Standalone Fade of Uber-Popular Public Overs
        # ------------------------------------------------------------------
        fade_grid = []
        for min_picks in (25, 50, 100, 200, 350):
            for min_over_pct in (65.0, 75.0, 82.0, 88.0, 92.0):
                sub = [
                    (r["over_outcome"] == 0, r["under_odds_dec"])
                    for r in graded_props
                    if (r["paired_picks"] or 0) >= min_picks and (r["over_pick_pct"] or 0) >= min_over_pct
                ]
                if len(sub) >= 15:
                    st = summarize_bets(sub)
                    st.update({"min_picks": min_picks, "min_over_pct": min_over_pct})
                    fade_grid.append(st)

        # Breakdown by Sport for Uber-Popular Public Overs (paired_picks >= 75, over_pick_pct >= 80%)
        fade_by_sport = {}
        for sp in ("NBA", "NHL", "NFL", "MLB"):
            sub = [
                (r["over_outcome"] == 0, r["under_odds_dec"])
                for r in graded_props
                if r["sport"] == sp and (r["paired_picks"] or 0) >= 75 and (r["over_pick_pct"] or 0) >= 80.0
            ]
            if sub:
                fade_by_sport[sp] = summarize_bets(sub)

        # Breakdown by Stat Type (paired_picks >= 75, over_pick_pct >= 80%)
        fade_by_stat = {}
        stat_groups = collections.defaultdict(list)
        for r in graded_props:
            if (r["paired_picks"] or 0) >= 75 and (r["over_pick_pct"] or 0) >= 80.0:
                stat_groups[f"{r['sport']}:{r['stat_type']}"].append((r["over_outcome"] == 0, r["under_odds_dec"]))
        for sk, sbets in sorted(stat_groups.items(), key=lambda x: -len(x[1])):
            if len(sbets) >= 12:
                fade_by_stat[sk] = summarize_bets(sbets)

        # Also check Fading Props that made the Game-Wide Top `popular_picks` list as an Over!
        pop_banner_fade = summarize_bets([
            (r["over_outcome"] == 0, r["under_odds_dec"])
            for r in graded_props
            if r.get("pop_pick_side") == "over" and (r.get("over_pick_pct") or 0) >= 75.0
        ])

        # Also check Confluence with Gamewide Sharp Under Total Flow!
        def game_favors_under(r: dict) -> bool:
            c_tot = r.get("cash_circa_t")
            dk_gap = (r.get("cash_dk_t") - r.get("tickets_dk_t")) if (r.get("cash_dk_t") is not None and r.get("tickets_dk_t") is not None) else 0
            pk_gap = (r.get("cash_pk_t") - r.get("tickets_pk_t")) if (r.get("cash_pk_t") is not None and r.get("tickets_pk_t") is not None) else 0
            lm_t = r.get("lm_total_change_pk") or 0.0
            return bool(
                (c_tot is not None and float(c_tot) <= 45.0)
                or dk_gap <= -10
                or pk_gap <= -10
                or float(lm_t) <= -3.5
            )

        fade_plus_game_under = {}
        for min_picks in (50, 100, 150):
            for min_over_pct in (75.0, 82.0, 88.0):
                sub = [
                    (r["over_outcome"] == 0, r["under_odds_dec"])
                    for r in graded_props
                    if (r["paired_picks"] or 0) >= min_picks
                    and (r["over_pick_pct"] or 0) >= min_over_pct
                    and game_favors_under(r)
                ]
                if len(sub) >= 12:
                    fade_plus_game_under[f"picks>={min_picks}_over>={int(min_over_pct)}%_plus_sharp_under"] = summarize_bets(sub)

        report["standalone_uber_popular_fade_grid"] = fade_grid
        report["standalone_fade_by_sport"] = fade_by_sport
        report["standalone_fade_by_stat"] = fade_by_stat
        report["popular_picks_banner_over_fade"] = pop_banner_fade
        report["fade_plus_gamewide_sharp_under"] = fade_plus_game_under

        # ------------------------------------------------------------------
        # 2. HYPOTHESIS B: AI Model Weighting Comparison on Graded Props (`temp.picks`)
        # ------------------------------------------------------------------
        cur.execute(
            """
            SELECT p.mid, UPPER(COALESCE(p.sport, d.sport, '')) AS sport,
                   p.expert_name, p.pick_text, p.result, p.sports_data_id,
                   p.score_openai, p.score_claude, p.score_gemini, p.score_gpt_oss, p.average_score,
                   d.tickets_dk_t, d.cash_dk_t, d.tickets_circa_t, d.cash_circa_t,
                   d.tickets_pk_t, d.cash_pk_t, d.lm_total_change_pk,
                   d.tickets_dk, d.cash_dk, d.tickets_circa, d.cash_circa, d.lm_ml_change_pk
            FROM temp.picks p
            LEFT JOIN sports.data d ON d.id = p.sports_data_id
            WHERE p.prop IS TRUE
              AND p.result IS NOT NULL
            """
        )
        capper_props = [dict(r) for r in cur.fetchall()]

        def extract_am_odds_to_dec(pt: str) -> float:
            m = re.search(r"([+-]\d{3,4})\b", pt or "")
            if m:
                am = int(m.group(1))
                if am > 0:
                    return 1.0 + am / 100.0
                if am < 0:
                    return 1.0 + 100.0 / abs(am)
            return 1.8696  # -115 realistic prop default

        ai_formulas = {}
        for thresh in (6.8, 7.0, 7.2, 7.5):
            # 1) 0.50 * OpenAI + 0.50 * Claude (Joe's new prop formula)
            f_oc = []
            # 2) Old 0.75 * Gemini + 0.25 * Avg
            f_gem75 = []
            # 3) GPT-OSS standalone
            f_oss = []
            # 4) OpenAI standalone
            f_oai = []
            # 5) Claude standalone
            f_cld = []

            for cp in capper_props:
                won = bool(cp["result"])
                dec = extract_am_odds_to_dec(cp["pick_text"])
                oai = float(cp["score_openai"]) if cp["score_openai"] is not None else None
                cld = float(cp["score_claude"]) if cp["score_claude"] is not None else None
                gem = float(cp["score_gemini"]) if cp["score_gemini"] is not None else None
                oss = float(cp["score_gpt_oss"]) if cp["score_gpt_oss"] is not None else None
                avg = float(cp["average_score"]) if cp["average_score"] is not None else None

                if oai is not None and cld is not None and (0.50 * oai + 0.50 * cld) >= thresh:
                    f_oc.append((won, dec))
                if gem is not None and (0.75 * gem + 0.25 * (avg if avg is not None else gem)) >= thresh:
                    f_gem75.append((won, dec))
                if oss is not None and abs(oss - 5.0) > 0.01 and oss >= thresh:
                    f_oss.append((won, dec))
                if oai is not None and oai >= thresh:
                    f_oai.append((won, dec))
                if cld is not None and cld >= thresh:
                    f_cld.append((won, dec))

            ai_formulas[f"thresh_{thresh}"] = {
                "0.50_OpenAI_0.50_Claude": summarize_bets(f_oc),
                "old_0.75_Gemini_0.25_Avg": summarize_bets(f_gem75),
                "GPT_OSS_only": summarize_bets(f_oss),
                "OpenAI_only": summarize_bets(f_oai),
                "Claude_only": summarize_bets(f_cld),
            }
        report["ai_model_formula_comparison"] = ai_formulas

        # Also Over vs Under split inside temp.picks graded props + AI >= 7.0
        over_capper_bets = []
        under_capper_bets = []
        under_capper_oc70 = []
        over_capper_oc70 = []
        for cp in capper_props:
            pt = cp["pick_text"] or ""
            dec = extract_am_odds_to_dec(pt)
            won = bool(cp["result"])
            is_under = bool(re.search(r"\b(Under|U\s*\d)", pt, re.IGNORECASE))
            is_over = bool(re.search(r"\b(Over|O\s*\d|\d+\+)", pt, re.IGNORECASE)) and not is_under
            oai = float(cp["score_openai"]) if cp["score_openai"] is not None else None
            cld = float(cp["score_claude"]) if cp["score_claude"] is not None else None
            oc_sc = (0.50 * oai + 0.50 * cld) if (oai is not None and cld is not None) else (oai if oai is not None else cld)

            if is_under:
                under_capper_bets.append((won, dec))
                if oc_sc is not None and oc_sc >= 7.0:
                    under_capper_oc70.append((won, dec))
            elif is_over:
                over_capper_bets.append((won, dec))
                if oc_sc is not None and oc_sc >= 7.0:
                    over_capper_oc70.append((won, dec))

        report["capper_direction_and_ai"] = {
            "all_capper_overs": summarize_bets(over_capper_bets),
            "all_capper_unders": summarize_bets(under_capper_bets),
            "capper_overs_with_0.50OAI_0.50CLD_ge_7.0": summarize_bets(over_capper_oc70),
            "capper_unders_with_0.50OAI_0.50CLD_ge_7.0": summarize_bets(under_capper_oc70),
        }

        # ------------------------------------------------------------------
        # 3. HYPOTHESIS C & D: Capper Props Joined to Pikkit Prop Popularity
        # ------------------------------------------------------------------
        cur.execute(
            """
            SELECT sports_data_id, player_name, stat_type, line_value,
                   market_total_picks, over_picks, under_picks, paired_picks,
                   over_pick_pct, pop_pick_side, pop_pick_count
            FROM sports.pikkit_prop_markets
            WHERE sports_data_id IS NOT NULL
              AND is_pregame IS TRUE
            """
        )
        pm_by_sd: Dict[int, List[dict]] = collections.defaultdict(list)
        for r in cur.fetchall():
            pm_by_sd[r["sports_data_id"]].append(dict(r))

        matched_capper_contrarian = []
        matched_capper_contrarian_ai = []
        matched_capper_public_chalk = []
        matched_capper_low_attention_over = []

        for cp in capper_props:
            sd_id = cp.get("sports_data_id")
            if not sd_id or sd_id not in pm_by_sd:
                continue
            pt = cp.get("pick_text") or ""
            is_under = bool(re.search(r"\b(Under|U\s*\d)", pt, re.IGNORECASE))
            is_over = bool(re.search(r"\b(Over|O\s*\d|\d+\+)", pt, re.IGNORECASE)) and not is_under
            if not (is_under or is_over):
                continue
            pt_norm = norm_name(pt)
            best_pm = None
            for pm in pm_by_sd[sd_id]:
                pn = norm_name(pm.get("player_name") or "")
                if pn and len(pn) >= 5 and pn in pt_norm:
                    if best_pm is None or (pm.get("paired_picks") or 0) > (best_pm.get("paired_picks") or 0):
                        best_pm = pm
            if not best_pm or best_pm.get("over_pick_pct") is None:
                continue

            over_pct = float(best_pm["over_pick_pct"])
            paired = int(best_pm.get("paired_picks") or 0)
            capper_side_pct = (100.0 - over_pct) if is_under else over_pct
            # Popularity delta = (opposing public pct - capper side pct) -> positive means capper is contrarian!
            pop_delta = (100.0 - capper_side_pct) - capper_side_pct  # e.g. public 85% Over, capper Under (15%) -> delta = +70!

            won = bool(cp["result"])
            dec = extract_am_odds_to_dec(pt)
            oai = float(cp["score_openai"]) if cp["score_openai"] is not None else None
            cld = float(cp["score_claude"]) if cp["score_claude"] is not None else None
            oc_sc = (0.50 * oai + 0.50 * cld) if (oai is not None and cld is not None) else (oai if oai is not None else cld)

            if pop_delta >= 30.0 and paired >= 25:  # Capper side has <= 35% of tickets (public >= 65% on other side)
                matched_capper_contrarian.append((won, dec))
                if oc_sc is not None and oc_sc >= 6.8:
                    matched_capper_contrarian_ai.append((won, dec))
            elif pop_delta <= -40.0 and paired >= 75:  # Capper riding uber-popular >=70% public Over
                matched_capper_public_chalk.append((won, dec))
            elif is_over and paired < 60 and (oc_sc is not None and oc_sc >= 7.0):
                matched_capper_low_attention_over.append((won, dec))

        report["capper_vs_pikkit_popularity_delta"] = {
            "contrarian_capper_delta_ge_plus30_pct": summarize_bets(matched_capper_contrarian),
            "contrarian_capper_plus_0.50OAI_0.50CLD_ge_6.8": summarize_bets(matched_capper_contrarian_ai),
            "capper_riding_uber_popular_public_over": summarize_bets(matched_capper_public_chalk),
            "capper_under_radar_over_low_public_picks_plus_AI_ge_7.0": summarize_bets(matched_capper_low_attention_over),
        }

    os.makedirs(os.path.dirname(REPORT_JSON_PATH), exist_ok=True)
    with open(REPORT_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print("\n=== SAVED FULL BACKTEST REPORT TO ===", REPORT_JSON_PATH)
    print(json.dumps(report, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser(description="Ingest cached Pikkit props, grade via ESPN boxscores, and run Goldmine backtest")
    parser.add_argument("--skip-ingest", action="store_true", help="Skip scanning cached JSON files")
    parser.add_argument("--skip-grade", action="store_true", help="Skip ESPN boxscore grading")
    args = parser.parse_args()

    conn = psycopg2.connect(DB_DSN)
    try:
        if not args.skip_ingest:
            ing_stats = ingest_all_cached_pikkit_props(conn)
            print(f"[ingest] Completed: {ing_stats}")
        if not args.skip_grade:
            grade_pikkit_props_via_espn(conn)
        if conn.closed:
            conn = psycopg2.connect(DB_DSN)
        else:
            try:
                with conn.cursor() as _chk:
                    _chk.execute("SELECT 1")
            except Exception:
                conn = psycopg2.connect(DB_DSN)
        run_goldmine_backtest(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
