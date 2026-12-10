#!/usr/bin/env python3
"""
backfill_action_network.py — Polite Action Network JSON.gz Spider + Data Lake + Dual-DB Backfill
=================================================================================================
Mirrors `backfill_covers_consensus.py` (v2) for Action Network's free public betting endpoint
(`https://api.actionnetwork.com/web/v2/scoreboard/publicbetting/<league>?bookIds=15,30,68,75,...`):

1. Raw Gzipped JSON Archive (`data_lake/action_network/raw_json/<YYYY>/<league>/<task_key>.json.gz`):
   - Cache-first: if `.json.gz` already exists on disk (>80 bytes), reads locally with 0 HTTP requests
     unless `--refetch` is passed.
   - Polite jittered sleep (`0.6s - 1.2s` + breather every 20 requests + exponential backoff on 429/403/503).

2. Structured Parsed Data Lake (`data_lake/action_network/parsed_history/<YYYY>/<league>_<task_key>.jsonl`):
   - Stores every historical game returned by Action Network with `action_id`, `num_bets`,
     `tickets_a`, `cash_a`, `gap_a`, `tickets_a_ml`, `cash_a_ml`, `tickets_a_t`, `cash_a_t`,
     pre-game lines (`home_spread`, `total_line`, `home_ml`), and final scores.

3. PostgreSQL `sports.data` (STRICTLY UPDATE-ONLY on Lightsail `5432` + Mac Studio Primary `15432`):
   - Preserves the verified legacy 2019–2020 schema orientation:
     * `tickets_a`, `cash_a`: AWAY % (Spread), `gap_a = tickets_a - cash_a`
     * `tickets_a_ml`, `cash_a_ml`: AWAY % (Moneyline, 2-way normalized)
     * `tickets_a_t`, `cash_a_t`: OVER % (Total)
   - Uses `COALESCE(col, %s)` so existing 2019–2020 records and live `T-0` frozen splits are never overwritten.
   - Goes back as far as Action Network retains `bet_info` per sport:
     * `NBA`: `2023-11-18` .. yesterday
     * `MLB`: `2024-03-20` .. yesterday
     * `WNBA`: `2024-05-01` .. yesterday
     * `NFL` & `CFB`: Seasons `2026`, `2025`, `2024` (queried by `season` + `week` + `seasonType` because
       Action Network ignores `?date=` on football scoreboards!)
     * `SOC`: `2024-08-01` .. yesterday
     * `NHL`: `2024-10-01` .. yesterday
     * `CBB`: `2024-11-01` .. yesterday
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import random
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import psycopg2
import requests

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

import update_covers as uc  # noqa: E402
from update_action_network import (  # noqa: E402
    BOOK_IDS_PARAM,
    HEADERS,
    NY_TZ,
    extract_action_splits_and_lines,
    find_existing_action_game,
    norm_alnum_team,
    parse_action_utc_start,
    resolve_action_team_name,
    strip_soccer_club_affixes,
)

LAKE_DIR = REPO_DIR / "data_lake" / "action_network"
RAW_JSON_DIR = LAKE_DIR / "raw_json"
PARSED_DIR = LAKE_DIR / "parsed_history"
CHECKPOINT_PATH = LAKE_DIR / "backfill_checkpoint.json"

# Earliest date Action Network v2 publicbetting retains non-zero `bet_info` splits per date-driven sport
EARLIEST_SPORT_DATE: Dict[str, dt.date] = {
    "NBA": dt.date(2023, 11, 18),
    "MLB": dt.date(2024, 3, 20),
    "WNBA": dt.date(2024, 5, 1),
    "SOC": dt.date(2024, 8, 1),
    "NHL": dt.date(2024, 10, 1),
    "CBB": dt.date(2024, 11, 1),
}

DATE_SPORT_SPECS: Dict[str, List[Tuple[str, Dict[str, str]]]] = {
    "NBA": [("nba", {})],
    "NHL": [("nhl", {})],
    "CBB": [("ncaab", {"division": "D1"})],
    "MLB": [("mlb", {})],
    "WNBA": [("wnba", {})],
    "SOC": [("soccer", {})],
}


class ThrottleAbortError(RuntimeError):
    """Raised when Action Network throttles us repeatedly so we checkpoint and stop politely."""


class PoliteJsonFetcher:
    def __init__(self, sleep_min: float = 0.55, sleep_max: float = 1.15, max_throttles: int = 4, refetch: bool = False):
        self.sleep_min = max(0.15, float(sleep_min))
        self.sleep_max = max(self.sleep_min, float(sleep_max))
        self.max_throttles = max(1, int(max_throttles))
        self.refetch = refetch
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self.http_requests_made = 0
        self.cache_hits = 0
        self.consecutive_throttles = 0

    def _polite_sleep(self) -> None:
        pause = random.uniform(self.sleep_min, self.sleep_max)
        if self.http_requests_made > 0 and self.http_requests_made % 20 == 0:
            pause += random.uniform(1.8, 3.5)
        time.sleep(pause)

    def fetch_and_archive_json_gz(
        self,
        league_slug: str,
        params: Dict[str, str],
        gz_path: Path,
    ) -> List[Dict[str, Any]]:
        if not self.refetch and gz_path.is_file() and gz_path.stat().st_size > 60:
            try:
                raw_bytes = gzip.decompress(gz_path.read_bytes())
                payload = json.loads(raw_bytes.decode("utf-8"))
                games = payload.get("games") if isinstance(payload, dict) else None
                if isinstance(games, list):
                    self.cache_hits += 1
                    return games
            except Exception:
                pass

        full_params = {"bookIds": BOOK_IDS_PARAM, **params}
        url = f"https://api.actionnetwork.com/web/v2/scoreboard/publicbetting/{league_slug}"

        for attempt in range(3):
            self._polite_sleep()
            try:
                resp = self.session.get(url, params=full_params, timeout=20)
                self.http_requests_made += 1

                if resp.status_code in (429, 403, 503):
                    self.consecutive_throttles += 1
                    wait = (12.0 * (2 ** attempt)) + random.uniform(2.0, 5.0)
                    print(
                        f"[backfill_action] ⚠️ HTTP {resp.status_code} "
                        f"(throttle #{self.consecutive_throttles}/{self.max_throttles}) on {league_slug} {params} — sleeping {wait:.1f}s",
                        flush=True,
                    )
                    if self.consecutive_throttles >= self.max_throttles:
                        raise ThrottleAbortError(f"Aborted politely after {self.consecutive_throttles} throttle responses.")
                    time.sleep(wait)
                    continue

                if resp.status_code == 404:
                    return []

                resp.raise_for_status()
                self.consecutive_throttles = 0
                payload = resp.json()
                games = payload.get("games") if isinstance(payload, dict) else None
                if not isinstance(games, list):
                    return []

                gz_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_gz = gz_path.with_suffix(".json.gz.tmp")
                tmp_gz.write_bytes(gzip.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8")))
                tmp_gz.replace(gz_path)
                return games
            except ThrottleAbortError:
                raise
            except Exception as exc:
                if attempt == 2:
                    print(f"[backfill_action] Error fetching {league_slug} {params}: {exc}", flush=True)
                else:
                    time.sleep(2.5 * (attempt + 1))
        return []


def _connect_db(host: str, port: int):
    conn = psycopg2.connect(
        dbname="sports",
        user="postgres",
        host=host,
        port=port,
        connect_timeout=8,
    )
    conn.autocommit = False
    return conn


def _load_checkpoint() -> Set[str]:
    if not CHECKPOINT_PATH.is_file():
        return set()
    try:
        data = json.loads(CHECKPOINT_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("completed"), list):
            return set(str(x) for x in data["completed"])
    except Exception:
        pass
    return set()


def _save_checkpoint(done_set: Set[str]) -> None:
    CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CHECKPOINT_PATH.with_suffix(".json.tmp")
    payload = {
        "updated_at": dt.datetime.now(NY_TZ).isoformat(),
        "completed_count": len(done_set),
        "completed": sorted(done_set),
    }
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(CHECKPOINT_PATH)


def _extract_scores_from_game(g: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    box = g.get("boxscore")
    if isinstance(box, dict):
        a_sc = box.get("total_away_points")
        h_sc = box.get("total_home_points")
        if a_sc is not None and h_sc is not None:
            try:
                return float(a_sc), float(h_sc)
            except (ValueError, TypeError):
                pass
    return None, None


def _parse_games_to_lake_records(
    raw_games: List[Dict[str, Any]],
    sport: str,
    league_slug: str,
    resolver: uc.CoversTeamResolver,
    cutoff_date: dt.date,
) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    for g in raw_games:
        action_id = str(g.get("id") or "").strip()
        if not action_id or action_id in seen_ids:
            continue
        seen_ids.add(action_id)

        teams = g.get("teams") or []
        t_by_id = {t.get("id"): t for t in teams if isinstance(t, dict) and t.get("id") is not None}
        away_obj = t_by_id.get(g.get("away_team_id"))
        home_obj = t_by_id.get(g.get("home_team_id"))
        if not away_obj or not home_obj:
            continue

        game_dt, time_confirmed = parse_action_utc_start(g.get("start_time"))
        if game_dt is None:
            continue

        # Backfill only completed/historical games strictly before `cutoff_date` (today ET)
        an_status = str(g.get("status") or "").strip().lower()
        if game_dt.date() >= cutoff_date and an_status not in ("complete", "completed", "closed", "final"):
            continue

        away_res, away_raw = resolve_action_team_name(sport, away_obj, resolver)
        home_res, home_raw = resolve_action_team_name(sport, home_obj, resolver)
        if not away_res or not home_res:
            continue

        mkt = extract_action_splits_and_lines(g, sport)
        away_sc, home_sc = _extract_scores_from_game(g)

        records.append({
            "action_id": action_id,
            "sport": sport,
            "league": league_slug,
            "game_date": game_dt.date().isoformat(),
            "start_time_et": game_dt.strftime("%Y-%m-%d %H:%M:%S"),
            "time_confirmed": bool(time_confirmed),
            "status": an_status,
            "away_raw": away_raw,
            "home_raw": home_raw,
            "away_abbr": str(away_obj.get("abbr") or "").strip(),
            "home_abbr": str(home_obj.get("abbr") or "").strip(),
            "away_short": str(away_obj.get("short_name") or "").strip(),
            "home_short": str(home_obj.get("short_name") or "").strip(),
            "away_resolved": away_res,
            "home_resolved": home_res,
            "num_bets": mkt.get("num_bets"),
            "tickets_a": mkt.get("tickets_a"),
            "cash_a": mkt.get("cash_a"),
            "gap_a": mkt.get("gap_a"),
            "tickets_a_ml": mkt.get("tickets_a_ml"),
            "cash_a_ml": mkt.get("cash_a_ml"),
            "tickets_a_t": mkt.get("tickets_a_t"),
            "cash_a_t": mkt.get("cash_a_t"),
            "home_spread": mkt.get("home_spread"),
            "total_line": mkt.get("total_line"),
            "home_ml": mkt.get("home_ml"),
            "away_score": away_sc,
            "home_score": home_sc,
        })
    return records


def _find_historical_game_fallback(
    cur,
    sport: str,
    gdate: dt.date,
    rec: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """
    Secondary fallback matcher for historical `sports.data` rows that may store either
    short nicknames (`Lakers`), full names (`Los Angeles Lakers`), or verbose sport headers
    (`STANLEY CUP FINAL - ...`, `CFB - ...`).
    """
    sp = sport.upper()
    if sp == "NHL":
        sport_clause = "(UPPER(sport) = 'NHL' OR UPPER(sport) LIKE 'STANLEY CUP%%')"
    elif sp == "CFB":
        sport_clause = "(UPPER(sport) IN ('CFB', 'NCAAF') OR UPPER(sport) LIKE 'CFB%%' OR UPPER(sport) LIKE 'FCS%%')"
    elif sp == "SOC":
        sport_clause = "LEFT(UPPER(sport), 3) = 'SOC'"
    else:
        sport_clause = "UPPER(sport) = %s"

    params: List[Any] = []
    if "%s" in sport_clause:
        params.append(sp)
    params.extend([gdate, gdate, gdate])

    cur.execute(
        f"""
        SELECT id, sport, date, away_team, home_team, status, is_final, start_time_confirmed
        FROM sports.data
        WHERE {sport_clause}
          AND date::date BETWEEN %s::date - 1 AND %s::date + 1
        ORDER BY CASE WHEN date::date = %s::date THEN 0 ELSE 1 END, id ASC
        """,
        tuple(params),
    )
    rows = cur.fetchall()
    if not rows:
        return None, False

    away_cands = {
        norm_alnum_team(x)
        for x in (
            rec.get("away_resolved"),
            rec.get("away_raw"),
            rec.get("away_short"),
            strip_soccer_club_affixes(rec.get("away_raw") or "") if sp == "SOC" else "",
        )
        if x
    }
    home_cands = {
        norm_alnum_team(x)
        for x in (
            rec.get("home_resolved"),
            rec.get("home_raw"),
            rec.get("home_short"),
            strip_soccer_club_affixes(rec.get("home_raw") or "") if sp == "SOC" else "",
        )
        if x
    }
    away_cands.discard("")
    home_cands.discard("")

    for r in rows:
        dba = norm_alnum_team(strip_soccer_club_affixes(r[3] or "") if sp == "SOC" else (r[3] or ""))
        dbh = norm_alnum_team(strip_soccer_club_affixes(r[4] or "") if sp == "SOC" else (r[4] or ""))
        if not dba or not dbh:
            continue
        if dba in away_cands and dbh in home_cands:
            return {
                "id": r[0], "sport": r[1], "date": r[2], "away_team": r[3], "home_team": r[4],
                "status": r[5], "is_final": r[6], "start_time_confirmed": r[7],
            }, False
        if dba in home_cands and dbh in away_cands:
            return {
                "id": r[0], "sport": r[1], "date": r[2], "away_team": r[3], "home_team": r[4],
                "status": r[5], "is_final": r[6], "start_time_confirmed": r[7],
            }, True

    return None, False


def _apply_records_to_db(
    conn,
    resolver: uc.CoversTeamResolver,
    sport: str,
    records: List[Dict[str, Any]],
) -> int:
    """
    Strictly UPDATE-only into `sports.data` (using `COALESCE` so existing 2019–2020 values
    and live `T-0` frozen splits are never overwritten).
    """
    if not records:
        return 0
    updated = 0
    with conn.cursor() as cur:
        for rec in records:
            has_splits = any(
                rec.get(k) is not None
                for k in ("tickets_a", "cash_a", "tickets_a_ml", "cash_a_ml", "tickets_a_t", "cash_a_t")
            )
            if not has_splits and not rec.get("action_id"):
                continue

            gdate = dt.date.fromisoformat(rec["game_date"])
            existing, is_inv, target_tbl = find_existing_action_game(
                cur,
                resolver,
                sport=sport,
                game_date=gdate,
                away_team=rec["away_resolved"],
                home_team=rec["home_resolved"],
                action_id=rec["action_id"],
                raw_away=rec.get("away_raw") or "",
                raw_home=rec.get("home_raw") or "",
            )
            if not existing:
                existing, is_inv = _find_historical_game_fallback(cur, sport, gdate, rec)
                target_tbl = "sports.data"
            if not existing or target_tbl != "sports.data":
                continue

            gid = existing["id"]

            def _orient(v: Optional[int]) -> Optional[int]:
                if v is None:
                    return None
                return (100 - int(v)) if is_inv else int(v)

            t_sp = _orient(rec.get("tickets_a"))
            c_sp = _orient(rec.get("cash_a"))
            g_sp = (t_sp - c_sp) if (t_sp is not None and c_sp is not None) else None
            t_ml = _orient(rec.get("tickets_a_ml"))
            c_ml = _orient(rec.get("cash_a_ml"))
            t_tot = rec.get("tickets_a_t")
            c_tot = rec.get("cash_a_t")

            sp_line = rec.get("home_spread")
            if sp_line is not None and is_inv:
                sp_line = -float(sp_line)
            ml_line = rec.get("home_ml")
            if ml_line is not None and is_inv:
                ml_line = None

            cur.execute(
                """
                UPDATE sports.data
                SET action_id = COALESCE(action_id, %s),
                    tickets_a = COALESCE(tickets_a, %s),
                    cash_a = COALESCE(cash_a, %s),
                    gap_a = COALESCE(gap_a, %s),
                    tickets_a_ml = COALESCE(tickets_a_ml, %s),
                    cash_a_ml = COALESCE(cash_a_ml, %s),
                    tickets_a_t = COALESCE(tickets_a_t, %s),
                    cash_a_t = COALESCE(cash_a_t, %s),
                    close_spread_pk = COALESCE(close_spread_pk, %s),
                    close_total_pk = COALESCE(close_total_pk, %s),
                    close_ml_pk = COALESCE(close_ml_pk, %s),
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s
                  AND (
                      action_id IS NULL
                      OR (tickets_a IS NULL AND %s IS NOT NULL)
                      OR (cash_a IS NULL AND %s IS NOT NULL)
                      OR (tickets_a_ml IS NULL AND %s IS NOT NULL)
                      OR (cash_a_ml IS NULL AND %s IS NOT NULL)
                      OR (tickets_a_t IS NULL AND %s IS NOT NULL)
                      OR (cash_a_t IS NULL AND %s IS NOT NULL)
                  )
                """,
                (
                    rec["action_id"],
                    t_sp,
                    c_sp,
                    g_sp,
                    t_ml,
                    c_ml,
                    t_tot,
                    c_tot,
                    sp_line,
                    rec.get("total_line"),
                    ml_line,
                    gid,
                    t_sp,
                    c_sp,
                    t_ml,
                    c_ml,
                    t_tot,
                    c_tot,
                ),
            )
            updated += cur.rowcount
    conn.commit()
    return updated


def _build_football_week_tasks(min_dt: dt.date, max_dt: dt.date, sports_filter: Optional[Set[str]]) -> List[Dict[str, Any]]:
    """
    Action Network's NFL and NCAAF endpoints ignore `?date=YYYYMMDD` and require
    `?season=<YYYY>&week=<W>&seasonType=reg|post`.
    Generates newest-first weekly tasks covering 2026, 2025, and 2024 seasons.
    """
    tasks: List[Dict[str, Any]] = []
    min_season = max(2024, min_dt.year)
    max_season = max_dt.year

    for season in range(max_season, min_season - 1, -1):
        if not sports_filter or "NFL" in sports_filter:
            # Postseason (weeks 5..1) then Regular Season (weeks 18..1)
            for stype, max_wk in (("post", 5), ("reg", 18)):
                if season == max_dt.year and stype == "post" and max_dt.month < 12:
                    continue
                for wk in range(max_wk, 0, -1):
                    t_key = f"NFL:{season}:{stype}:w{wk:02d}"
                    tasks.append({
                        "task_id": t_key,
                        "year": str(season),
                        "sport": "NFL",
                        "queries": [("nfl", {"season": str(season), "week": str(wk), "seasonType": stype})],
                        "file_stem": f"{season}_{stype}_w{wk:02d}",
                    })

        if not sports_filter or "CFB" in sports_filter:
            for stype, max_wk in (("post", 2), ("reg", 16)):
                if season == max_dt.year and stype == "post" and max_dt.month < 12:
                    continue
                for wk in range(max_wk, 0, -1):
                    t_key = f"CFB:{season}:{stype}:w{wk:02d}"
                    tasks.append({
                        "task_id": t_key,
                        "year": str(season),
                        "sport": "CFB",
                        "queries": [
                            ("ncaaf", {"season": str(season), "week": str(wk), "seasonType": stype, "division": "FBS"}),
                            ("ncaaf", {"season": str(season), "week": str(wk), "seasonType": stype, "division": "FCS"}),
                        ],
                        "file_stem": f"{season}_{stype}_w{wk:02d}",
                    })
    return tasks


def _build_date_slate_tasks(
    source_conn,
    min_dt: dt.date,
    max_dt: dt.date,
    sports_filter: Optional[Set[str]],
) -> List[Dict[str, Any]]:
    with source_conn.cursor() as cur:
        cur.execute(
            """
            SELECT date::date AS gdate,
                   CASE
                       WHEN UPPER(sport) LIKE 'STANLEY CUP%%' THEN 'NHL'
                       WHEN LEFT(UPPER(sport), 3) = 'SOC' THEN 'SOC'
                       ELSE UPPER(sport)
                   END AS canon_sport,
                   COUNT(*) AS game_cnt
            FROM sports.data
            WHERE date::date BETWEEN %s AND %s
              AND (
                  UPPER(sport) IN ('NBA', 'NHL', 'CBB', 'MLB', 'WNBA')
                  OR UPPER(sport) LIKE 'STANLEY CUP%%'
                  OR LEFT(UPPER(sport), 3) = 'SOC'
              )
            GROUP BY 1, 2
            ORDER BY 1 DESC, 2 ASC
            """,
            (min_dt, max_dt),
        )
        rows = cur.fetchall()

    tasks: List[Dict[str, Any]] = []
    for gdate, sp, cnt in rows:
        if sports_filter and sp not in sports_filter:
            continue
        earliest = EARLIEST_SPORT_DATE.get(sp)
        if earliest and gdate < earliest:
            continue
        specs = DATE_SPORT_SPECS.get(sp)
        if not specs:
            continue
        ymd = gdate.strftime("%Y%m%d")
        date_iso = gdate.isoformat()
        queries = [(slug, {"date": ymd, **extra}) for slug, extra in specs]
        tasks.append({
            "task_id": f"{date_iso}:{sp}",
            "year": date_iso[:4],
            "sport": sp,
            "queries": queries,
            "file_stem": date_iso,
            "db_games": cnt,
        })
    return tasks


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Polite Action Network JSON.gz spider + JSONL data lake + dual-DB (5432 & 15432) historical backfill."
    )
    parser.add_argument("--min-date", default="2023-11-18", help="Earliest YYYY-MM-DD date to spider (default: 2023-11-18)")
    parser.add_argument("--max-date", default=None, help="Latest YYYY-MM-DD date to spider (default: yesterday ET)")
    parser.add_argument("--sport", default=None, help="Optional comma-separated sport filter (e.g. NBA,NFL,CFB,MLB,NHL,CBB)")
    parser.add_argument("--max-tasks", type=int, default=0, help="Optional cap on tasks to run (0 = unlimited)")
    parser.add_argument("--sleep-min", type=float, default=0.55, help="Minimum polite sleep seconds between HTTP requests")
    parser.add_argument("--sleep-max", type=float, default=1.15, help="Maximum polite sleep seconds between HTTP requests")
    parser.add_argument("--max-throttles", type=int, default=4, help="Stop & checkpoint after N consecutive 429/403/503 responses")
    parser.add_argument("--refetch", action="store_true", help="Ignore cached .json.gz files and re-download")
    parser.add_argument("--ignore-checkpoint", action="store_true", help="Re-process tasks even if already in checkpoint")
    args = parser.parse_args()

    today_et = dt.datetime.now(NY_TZ).date()
    default_max = today_et - dt.timedelta(days=1)
    max_dt = dt.date.fromisoformat(args.max_date) if args.max_date else default_max
    min_dt = dt.date.fromisoformat(args.min_date)
    sports_filter = (
        {s.strip().upper() for s in args.sport.split(",") if s.strip()}
        if args.sport
        else None
    )

    local_conn = _connect_db("127.0.0.1", 5432)
    tunnel_conn = None
    from venv_python import is_standalone_mode
    if not is_standalone_mode():
        try:
            tunnel_conn = _connect_db("127.0.0.1", 15432)
            print("[backfill_action] Connected to BOTH Lightsail DB (5432) and Mac Studio Primary DB (15432).", flush=True)
        except Exception as exc:
            print(f"[backfill_action] Connected to Lightsail DB (5432) only (tunnel 15432 unavailable: {exc}).", flush=True)
    else:
        print("[backfill_action] Standalone mode: connected to local PostgreSQL (5432).", flush=True)

    local_resolver = uc.CoversTeamResolver(local_conn.cursor())
    tunnel_resolver = uc.CoversTeamResolver(tunnel_conn.cursor()) if tunnel_conn is not None else None

    source_conn = tunnel_conn if tunnel_conn is not None else local_conn
    fb_tasks = _build_football_week_tasks(min_dt, max_dt, sports_filter)
    date_tasks = _build_date_slate_tasks(source_conn, min_dt, max_dt, sports_filter)

    # Interleave newest season/dates first: run NFL/CFB weekly tasks alongside newest date slates
    all_tasks = fb_tasks + date_tasks
    done_set = set() if args.ignore_checkpoint else _load_checkpoint()
    pending = [t for t in all_tasks if t["task_id"] not in done_set]

    fetcher = PoliteJsonFetcher(
        sleep_min=args.sleep_min,
        sleep_max=args.sleep_max,
        max_throttles=args.max_throttles,
        refetch=args.refetch,
    )

    print(
        f"[backfill_action] Window [{min_dt} .. {max_dt}] | Total tasks={len(all_tasks)} | "
        f"Pending={len(pending)} | Sleep={args.sleep_min:.2f}-{args.sleep_max:.2f}s",
        flush=True,
    )

    processed = 0
    total_local_updated = 0
    total_tunnel_updated = 0
    total_lake_games = 0

    try:
        for task in pending:
            if args.max_tasks and processed >= args.max_tasks:
                break

            sp = task["sport"]
            year_str = task["year"]
            stem = task["file_stem"]
            merged_records: List[Dict[str, Any]] = []
            saw_future_games = False

            for q_idx, (slug, q_params) in enumerate(task["queries"]):
                div_sfx = f"_{q_params['division'].lower()}" if "division" in q_params else ""
                gz_path = RAW_JSON_DIR / year_str / slug / f"{stem}{div_sfx}.json.gz"
                raw_games = fetcher.fetch_and_archive_json_gz(slug, q_params, gz_path)
                for rg in raw_games:
                    g_dt, _ = parse_action_utc_start(rg.get("start_time"))
                    if g_dt is not None and g_dt.date() >= today_et:
                        saw_future_games = True
                recs = _parse_games_to_lake_records(
                    raw_games=raw_games,
                    sport=sp,
                    league_slug=slug,
                    resolver=local_resolver,
                    cutoff_date=today_et,
                )
                merged_records.extend(recs)

            if merged_records:
                out_jsonl = PARSED_DIR / year_str / f"{sp.lower()}_{stem}.jsonl"
                out_jsonl.parent.mkdir(parents=True, exist_ok=True)
                tmp_jsonl = out_jsonl.with_suffix(".jsonl.tmp")
                with tmp_jsonl.open("w", encoding="utf-8") as f:
                    for r in merged_records:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
                tmp_jsonl.replace(out_jsonl)

            total_lake_games += len(merged_records)
            with_splits = sum(
                1 for r in merged_records
                if any(r.get(k) is not None for k in ("tickets_a", "tickets_a_ml", "tickets_a_t"))
            )

            upd_local = 0
            upd_tunnel = 0
            if merged_records:
                try:
                    upd_local = _apply_records_to_db(local_conn, local_resolver, sp, merged_records)
                    total_local_updated += upd_local
                except Exception as exc:
                    local_conn.rollback()
                    print(f"[backfill_action] Local DB (5432) error on {task['task_id']}: {exc}", flush=True)
                    try:
                        local_conn = _connect_db("127.0.0.1", 5432)
                        local_resolver = uc.CoversTeamResolver(local_conn.cursor())
                    except Exception:
                        pass

                if tunnel_conn is not None and tunnel_resolver is not None:
                    try:
                        upd_tunnel = _apply_records_to_db(tunnel_conn, tunnel_resolver, sp, merged_records)
                        total_tunnel_updated += upd_tunnel
                    except Exception as exc:
                        try:
                            tunnel_conn.rollback()
                        except Exception:
                            pass
                        print(f"[backfill_action] Tunnel DB (15432) error on {task['task_id']}: {exc} — reconnecting...", flush=True)
                        try:
                            tunnel_conn = _connect_db("127.0.0.1", 15432)
                            tunnel_resolver = uc.CoversTeamResolver(tunnel_conn.cursor())
                            upd_tunnel = _apply_records_to_db(tunnel_conn, tunnel_resolver, sp, merged_records)
                            total_tunnel_updated += upd_tunnel
                        except Exception as exc2:
                            print(f"[backfill_action] Tunnel DB reconnect failed: {exc2}", flush=True)

            processed += 1
            if not saw_future_games:
                done_set.add(task["task_id"])
            if processed % 10 == 0:
                _save_checkpoint(done_set)

            print(
                f"[{processed}/{len(pending)}] {task['task_id']:18s} -> "
                f"lake={len(merged_records):3d} (splits={with_splits:3d}) | "
                f"upd local={upd_local:3d}, primary={upd_tunnel:3d} | "
                f"http={fetcher.http_requests_made} cache={fetcher.cache_hits}",
                flush=True,
            )

    except ThrottleAbortError as throttle_exc:
        _save_checkpoint(done_set)
        print(f"[backfill_action] 🛑 {throttle_exc} Checkpoint saved at {CHECKPOINT_PATH}.", flush=True)
        return 2
    except KeyboardInterrupt:
        _save_checkpoint(done_set)
        print(f"[backfill_action] Interrupted — checkpoint saved at {CHECKPOINT_PATH}.", flush=True)
        return 130

    _save_checkpoint(done_set)
    print(
        f"[backfill_action] DONE! Tasks={processed} | lake_games={total_lake_games} | "
        f"local_updated={total_local_updated} | primary_updated={total_tunnel_updated} | "
        f"http_requests={fetcher.http_requests_made} | gz_cache_hits={fetcher.cache_hits}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
