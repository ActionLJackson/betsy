#!/usr/bin/env python3
"""
update_dk_prop_splits.py

1. Queries SharpAPI `/api/v1/odds` (DraftKings + FanDuel `is_main_line=true` player props)
   for today's active leagues on `sports.data` while strictly respecting the 12 req/min limit.
2. Enriches `sports.pikkit_prop_markets` and `temp.picks` with DraftKings prop lines, odds,
   FanDuel/Pikkit consensus lines, `dk_line_diff` (cushion), and `dk_edge_pct`.
3. Promotes "Highly Differential Props from DK" (`expert_name = 'DK Differential'`,
   `prop_source = 'dk_diff'`) into `temp.picks` when DraftKings hangs a material line/juice
   differential vs. FanDuel/Pikkit or offers playable Under juice on an ultra-popular Pikkit
   public Over prop.
4. Syncs Pikkit pre-game crowd splits (`pk_over_pct`, `pk_under_pct`, `pk_total_picks`,
   `pk_crowd_delta`) and `score_50_50` (`0.50 * OpenAI + 0.50 * Claude`) across `temp.picks`.
5. Optionally runs `run_pick_pipeline.py --providers openai,claude` on upcoming unscored
   curated props (`DrChao`, `DK Differential`, `VSiN`, `JD`).
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import psycopg2
import requests

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from pikkit_props_store import (
    ensure_pikkit_prop_table,
    ensure_temp_picks_prop_columns,
    sync_pikkit_props_to_temp_picks,
)
from update_sharpapi_splits import (
    API_BASE_URL,
    LEAGUE_TO_SPORT,
    get_db_connection,
    load_api_key,
    match_game_in_db,
)

STATE_PATH = REPO_DIR / ".dk_prop_scan_state.json"

SPORT_TO_SHARP_LEAGUE_MARKETS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "NBA": ("nba", ("player_points", "player_rebounds", "player_assists", "player_threes")),
    "WNBA": ("wnba", ("player_points", "player_rebounds", "player_assists")),
    "NHL": ("nhl", ("player_shots_on_goal", "player_points")),
    "NFL": ("nfl", ("player_passing_yards", "player_rushing_yards", "player_receiving_yards", "player_receptions")),
    "MLB": ("mlb", ("pitcher_strikeouts", "batter_total_bases", "batter_hits")),
}

SHARP_STAT_TO_CANON: Dict[str, str] = {
    "points": "points",
    "player_points": "points",
    "rebounds": "rebounds",
    "player_rebounds": "rebounds",
    "assists": "assists",
    "player_assists": "assists",
    "threes": "threes",
    "three_pointers": "threes",
    "made_threes": "threes",
    "player_threes": "threes",
    "shots_on_goal": "shots",
    "shots": "shots",
    "player_shots_on_goal": "shots",
    "passing_yards": "passing_yards",
    "player_passing_yards": "passing_yards",
    "rushing_yards": "rushing_yards",
    "player_rushing_yards": "rushing_yards",
    "receiving_yards": "receiving_yards",
    "player_receiving_yards": "receiving_yards",
    "receptions": "receptions",
    "player_receptions": "receptions",
    "strikeouts": "pitcher_strikeouts",
    "pitcher_strikeouts": "pitcher_strikeouts",
    "total_bases": "total_bases",
    "batter_total_bases": "total_bases",
    "hits": "hits",
    "batter_hits": "hits",
}

STAT_LABELS: Dict[str, str] = {
    "points": "Points",
    "rebounds": "Rebounds",
    "assists": "Assists",
    "threes": "3-Pointers",
    "shots": "Shots on Goal",
    "passing_yards": "Passing Yards",
    "rushing_yards": "Rushing Yards",
    "receiving_yards": "Receiving Yards",
    "receptions": "Receptions",
    "pitcher_strikeouts": "Strikeouts",
    "total_bases": "Total Bases",
    "hits": "Hits",
}


def norm_player(name: str) -> str:
    clean = re.sub(r"\b(jr|sr|ii|iii|iv)\b", "", (name or "").lower())
    return re.sub(r"[^a-z]+", " ", clean).strip()


def american_to_implied(odds_am: Optional[int]) -> Optional[float]:
    if odds_am is None or odds_am == 0:
        return None
    val = float(odds_am)
    if val < 0:
        return (-val) / ((-val) + 100.0)
    return 100.0 / (val + 100.0)


def stable_prop_mid(sd_id: int, player_norm: str, stat_canon: str, direction: str) -> int:
    raw = f"dk_diff|{sd_id}|{player_norm}|{stat_canon}|{direction}"
    digest = hashlib.md5(raw.encode("utf-8")).hexdigest()
    digits = "".join(ch for ch in digest if ch.isdigit())[:7]
    return int(digits or str(int(digest[:7], 16))[:7])


def load_scan_state() -> Dict[str, Any]:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"cursor_idx": 0}


def save_scan_state(state: Dict[str, Any]) -> None:
    try:
        STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception:
        pass


def fetch_sharp_prop_page(
    api_key: str,
    league: str,
    market: str,
    offset: int = 0,
    limit: int = 200,
) -> Tuple[List[Dict[str, Any]], bool]:
    headers = {"X-API-Key": api_key}
    params = {
        "league": league,
        "market": market,
        "is_main_line": "true",
        "is_live": "false",
        "limit": str(limit),
        "offset": str(offset),
    }
    for attempt in range(2):
        try:
            resp = requests.get(f"{API_BASE_URL}/odds", params=params, headers=headers, timeout=15)
            if resp.status_code == 429 and attempt == 0:
                time.sleep(8.0)
                continue
            if resp.status_code != 200:
                return [], False
            payload = resp.json()
            rows = payload.get("data") or []
            has_more = bool((payload.get("pagination") or {}).get("has_more"))
            return rows, has_more
        except Exception as exc:
            print(f"[dk_props] Request error ({league}/{market} offset={offset}): {exc}")
            return [], False
    return [], False


MAX_SANE_MAIN_LINE_GAP: Dict[str, float] = {
    "points": 6.5,
    "rebounds": 4.0,
    "assists": 4.0,
    "threes": 2.5,
    "shots": 2.5,
    "pitcher_strikeouts": 2.5,
    "receptions": 2.5,
    "total_bases": 2.5,
    "hits": 2.0,
    "passing_yards": 45.0,
    "rushing_yards": 20.0,
    "receiving_yards": 20.0,
}


def is_valid_pikkit_main_line(
    pk_line: Optional[float],
    pk_over_am: Optional[int],
    pk_under_am: Optional[int],
    pk_source_type: str = "",
) -> bool:
    """
    Returns True ONLY when Pikkit's recorded prop line has genuine ~50/50 main-line juice,
    rejecting watered-down SGP/parlay alternate milestones (e.g. Over 14.5 @ -441, Under 24.5 @ -3085,
    or +200 escalator milestones).
    """
    if pk_line is None:
        return False
    src = (pk_source_type or "").strip().lower()
    if pk_over_am is not None and pk_under_am is not None:
        if pk_over_am == 0 or pk_under_am == 0:
            return False
        return (-155 <= int(pk_over_am) <= 130) and (-155 <= int(pk_under_am) <= 130)
    # Single-sided odds on 'popular_pick' rows are almost always SGP alt milestones
    if src == "popular_pick":
        return False
    single_am = pk_over_am if pk_over_am is not None else pk_under_am
    if single_am is None or single_am == 0:
        return False
    return -130 <= int(single_am) <= 110


def compute_dk_differential_metrics(
    stat_canon: str,
    dk_line: float,
    dk_over_am: Optional[int],
    dk_under_am: Optional[int],
    fd_line: Optional[float],
    fd_over_am: Optional[int],
    fd_under_am: Optional[int],
    pk_line: Optional[float],
    pk_over_pct: Optional[float],
    pk_slips: int,
    pk_over_am: Optional[int] = None,
    pk_under_am: Optional[int] = None,
    pk_source_type: str = "",
) -> Dict[str, Any]:
    """
    Evaluates both OVER and UNDER directions on DraftKings vs FanDuel main line (primary)
    or verified two-way Pikkit main line (fallback when FD is unavailable). Never averages
    FanDuel with Pikkit and never compares DraftKings main lines against Pikkit alt/SGP milestones.
    """
    max_gap = MAX_SANE_MAIN_LINE_GAP.get(stat_canon, 5.0)
    has_valid_fd = (
        fd_line is not None
        and fd_over_am is not None
        and fd_under_am is not None
        and -175 <= int(fd_over_am) <= 150
        and -175 <= int(fd_under_am) <= 150
        and abs(float(dk_line) - float(fd_line)) <= max_gap
    )
    has_valid_pk = (
        is_valid_pikkit_main_line(pk_line, pk_over_am, pk_under_am, pk_source_type)
        and pk_line is not None
        and abs(float(dk_line) - float(pk_line)) <= max_gap
    )

    if has_valid_fd:
        consensus_line: Optional[float] = float(fd_line)
    elif has_valid_pk and pk_line is not None:
        consensus_line = float(pk_line)
    else:
        consensus_line = None

    # Typical value of 1.0 stat unit in win-probability percentage points by stat category
    unit_prob_weight = {
        "points": 5.5,
        "rebounds": 9.5,
        "assists": 10.5,
        "threes": 15.0,
        "shots": 14.5,
        "pitcher_strikeouts": 11.5,
        "receptions": 13.0,
        "total_bases": 14.0,
        "hits": 16.0,
        "passing_yards": 0.45,
        "rushing_yards": 0.95,
        "receiving_yards": 0.95,
    }.get(stat_canon, 6.0)

    candidates = []
    for side in ("UNDER", "OVER"):
        dk_am = dk_under_am if side == "UNDER" else dk_over_am
        if dk_am is None:
            continue
        dk_imp = american_to_implied(dk_am)
        if dk_imp is None:
            continue

        line_cushion: Optional[float] = None
        price_edge_pct: Optional[float] = None

        if has_valid_fd and fd_line is not None and fd_over_am is not None and fd_under_am is not None:
            fd_o_imp = american_to_implied(fd_over_am) or 0.5238
            fd_u_imp = american_to_implied(fd_under_am) or 0.5238
            vig_sum = fd_o_imp + fd_u_imp
            fd_fair_side = (fd_u_imp / vig_sum) if side == "UNDER" else (fd_o_imp / vig_sum)
            line_cushion = (dk_line - fd_line) if side == "UNDER" else (fd_line - dk_line)
            est_win_prob = min(0.82, max(0.18, fd_fair_side + (line_cushion * unit_prob_weight / 100.0)))
            price_edge_pct = round((est_win_prob - dk_imp) * 100.0, 2)
        elif has_valid_pk and pk_line is not None:
            line_cushion = (dk_line - pk_line) if side == "UNDER" else (pk_line - dk_line)
            if pk_over_am is not None and pk_under_am is not None:
                pk_o_imp = american_to_implied(pk_over_am) or 0.5238
                pk_u_imp = american_to_implied(pk_under_am) or 0.5238
                vig_sum = pk_o_imp + pk_u_imp
                pk_fair_side = (pk_u_imp / vig_sum) if side == "UNDER" else (pk_o_imp / vig_sum)
            else:
                pk_fair_side = 0.50
            est_win_prob = min(0.80, max(0.20, pk_fair_side + (line_cushion * unit_prob_weight / 100.0)))
            price_edge_pct = round((est_win_prob - dk_imp) * 100.0, 2)

        # Check promotion eligibility
        qualifies = False
        reason_tag = ""
        playable_juice = dk_am >= -135

        min_line_floor = {
            "points": 8.5,
            "passing_yards": 165.5,
            "rushing_yards": 28.5,
            "receiving_yards": 28.5,
            "rebounds": 3.5,
            "assists": 2.5,
            "threes": 1.5,
            "shots": 2.5,
            "pitcher_strikeouts": 4.5,
        }.get(stat_canon, 1.5)

        ref_lbl = f"FD {consensus_line}" if has_valid_fd else f"PK {consensus_line}"
        if playable_juice and dk_line >= min_line_floor and line_cushion is not None and price_edge_pct is not None:
            if stat_canon in ("passing_yards", "rushing_yards", "receiving_yards"):
                min_diff = 8.0 if stat_canon == "passing_yards" else 4.0
                if line_cushion >= min_diff and price_edge_pct >= 3.5:
                    qualifies = True
                    reason_tag = f"DK {line_cushion:+.1f} yd cushion vs {ref_lbl}"
            elif stat_canon == "points":
                if line_cushion >= 1.0 and price_edge_pct >= 3.5:
                    qualifies = True
                    reason_tag = f"DK {line_cushion:+.1f} pt cushion vs {ref_lbl}"
            else:
                if line_cushion >= 1.0 and price_edge_pct >= 4.0:
                    qualifies = True
                    reason_tag = f"DK {line_cushion:+.1f} line cushion vs {ref_lbl}"
                elif line_cushion >= 0.5 and price_edge_pct >= 6.5:
                    qualifies = True
                    reason_tag = f"DK +{price_edge_pct:.1f}% edge vs {ref_lbl}"

            # Same-line major DraftKings price outlier vs FanDuel (>= 6.5% EV edge)
            if not qualifies and has_valid_fd and fd_line is not None and abs(dk_line - fd_line) < 0.05 and price_edge_pct >= 6.5 and dk_am >= -125:
                qualifies = True
                fd_comp_am = fd_under_am if side == "UNDER" else fd_over_am
                reason_tag = f"DK {dk_am:+d} vs FD {fd_comp_am:+d} (+{price_edge_pct:.1f}% edge)"

        # Pikkit Ultra-Popular Public Over Crowd Fade with playable DK Under juice
        # ONLY valid when Pikkit's crowd split is on the SAME line (within 1.0 stat unit of DK's line),
        # never when public bettors took a watered-down alt milestone!
        same_line_crowd = (
            pk_line is not None
            and abs(float(dk_line) - float(pk_line)) <= (3.5 if "yards" in stat_canon else 1.0)
            and float(dk_line) >= float(pk_line)
        )
        if (
            playable_juice
            and dk_line >= min_line_floor
            and not qualifies
            and side == "UNDER"
            and pk_over_pct is not None
            and dk_am >= -130
            and same_line_crowd
        ):
            if (pk_over_pct >= 85.0 and pk_slips >= 25) or (pk_over_pct >= 65.0 and pk_slips >= 350):
                qualifies = True
                crowd_edge = round((pk_over_pct - 50.0) * 0.22, 1)
                price_edge_pct = max(price_edge_pct, crowd_edge) if price_edge_pct is not None else crowd_edge
                if line_cushion is None and pk_line is not None:
                    line_cushion = round(float(dk_line) - float(pk_line), 2)
                    consensus_line = float(pk_line)
                reason_tag = f"DK {dk_am:+d} Fade {pk_over_pct:.0f}% Public Over ({pk_slips} slips)"

        candidates.append({
            "direction": side,
            "dk_odds_am": dk_am,
            "consensus_line": consensus_line,
            "dk_line_diff": round(line_cushion, 2) if line_cushion is not None else None,
            "dk_edge_pct": price_edge_pct,
            "qualifies": qualifies,
            "reason_tag": reason_tag,
        })

    if not candidates:
        return {"qualifies": False, "dk_line_diff": None, "dk_edge_pct": None, "consensus_line": consensus_line}

    candidates.sort(
        key=lambda c: (
            1 if c["qualifies"] else 0,
            c["dk_edge_pct"] if c["dk_edge_pct"] is not None else -999.0,
            c["dk_line_diff"] if c["dk_line_diff"] is not None else -999.0,
        ),
        reverse=True,
    )
    return candidates[0]


def run_upcoming_curated_prop_ai(conn, ai_limit: int = 3, dry_run: bool = False) -> int:
    """
    Finds upcoming unscored curated props and runs `run_pick_pipeline.py --providers openai,claude`:
      - Respected VSiN cappers (`is_capper_allowed_for_ai_service_plays`) + specialists (`chao`, `jd`, `user_ai`):
        evaluated up to 4 hours before game time (with Pikkit prop data included as context).
      - Pikkit / DK / Goldmine / Propawinnabaego props (`dk_diff`, `pikkit_fade`):
        WAIT until <= 35 minutes (~half an hour) before game time, and ONLY once!
    """
    if ai_limit <= 0:
        return 0

    import fcntl
    lock_fd = None
    if not dry_run:
        try:
            lock_fd = open("/tmp/betsy_prop_ai.lock", "w")
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_fd.write(str(os.getpid()))
            lock_fd.flush()
        except BlockingIOError:
            print("[dk_props] Another curated prop OpenAI+Claude scorer is already running; skipping duplicate run.")
            return 0
        except Exception:
            lock_fd = None

    from service_plays_filter import is_capper_allowed_for_ai_service_plays

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT p.mid, p.sport, p.expert_name, p.pick_text, p.vsingameid,
                   p.sports_data_id, p.prop_source,
                   COALESCE(p.dk_edge_pct, 0) AS dk_edge,
                   COALESCE(p.pk_crowd_delta, 0) AS crowd_delta,
                   d.date, d.away_team, d.home_team, d.sport AS g_sport
            FROM temp.picks p
            JOIN sports.data d ON d.id = p.sports_data_id
            WHERE p.prop IS TRUE
              AND COALESCE(d.is_final, FALSE) IS FALSE
              AND LOWER(COALESCE(d.status, 'upcoming')) NOT IN ('inprogress', 'live', 'halftime', 'finished', 'final', 'closed')
              AND d.date >= (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '5 minutes'
              AND (
                  (
                      COALESCE(p.prop_source, 'vsin') IN ('dk_diff', 'pikkit_fade')
                      AND d.start_time_confirmed IS TRUE
                      AND d.date <= (NOW() AT TIME ZONE 'America/New_York') + INTERVAL '35 minutes'
                  )
                  OR (
                      COALESCE(p.prop_source, 'vsin') IN ('chao', 'jd', 'vsin', 'user_ai')
                      AND d.date <= (NOW() AT TIME ZONE 'America/New_York') + INTERVAL '240 minutes'
                  )
              )
              AND (p.score_openai IS NULL OR p.score_claude IS NULL)
              AND NOT EXISTS (
                  SELECT 1 FROM pg_locks
                  WHERE locktype = 'advisory'
                    AND classid = 774100
                    AND objid = (p.mid::bigint & 2147483647)::int
              )
            ORDER BY
              CASE COALESCE(p.prop_source, 'vsin')
                WHEN 'chao' THEN 1
                WHEN 'jd' THEN 2
                WHEN 'vsin' THEN 3
                WHEN 'dk_diff' THEN 4
                WHEN 'pikkit_fade' THEN 5
                ELSE 6
              END ASC,
              (COALESCE(p.dk_edge_pct, 0) + GREATEST(COALESCE(p.pk_crowd_delta, 0), 0) * 0.15) DESC,
              d.date ASC
            LIMIT %s
            """,
            (max(ai_limit * 4, 15),),
        )
        raw_queue = cur.fetchall()

    queue = []
    for row in raw_queue:
        exp_name = row[2] or ""
        p_src = (row[6] or "vsin").strip().lower()
        if p_src == "vsin" and not is_capper_allowed_for_ai_service_plays(exp_name, conn=conn):
            continue
        queue.append(row)
        if len(queue) >= ai_limit:
            break

    ran = 0
    for (
        mid, sp, exp_name, ptxt, vsin_gid,
        sd_id, p_src, dk_edge, crowd_delta,
        g_date, away, home, g_sport,
    ) in queue:
        eff_sport = (sp or g_sport or "NBA").strip().upper()
        game_date_str = g_date.strftime("%Y-%m-%d") if hasattr(g_date, "strftime") else str(g_date)[:10]
        print(
            f"[dk_props] 🤖 Scoring curated prop mid={mid} ({exp_name} / {p_src}) "
            f"with OpenAI + Claude: {ptxt}"
        )
        if dry_run:
            ran += 1
            continue

        cmd = [
            sys.executable,
            str(REPO_DIR / "run_pick_pipeline.py"),
            "--pick", ptxt,
            "--expert", exp_name or "DK Differential",
            "--game-id", vsin_gid or f"{eff_sport}_{sd_id}",
            "--mid", str(mid),
            "--sports-data-id", str(sd_id),
            "--date", game_date_str,
            "--sport", eff_sport,
            "--providers", "openai,claude",
            "--skip-slack",
            "--max-age", "864000",
        ]
        res = subprocess.run(cmd, cwd=str(REPO_DIR), timeout=1200, check=False)
        if res.returncode == 0:
            ran += 1
    return ran


def main() -> int:
    parser = argparse.ArgumentParser(description="Ingest DK player prop differentials, sync Pikkit prop telemetry, and run OpenAI+Claude on curated props.")
    parser.add_argument("--max-requests", type=int, default=8, help="Max SharpAPI requests in this cycle (respects 12 req/min)")
    parser.add_argument("--full", action="store_true", help="Sweep up to 20 pages across all active prop markets")
    parser.add_argument("--run-ai", action="store_true", help="Run OpenAI + Claude pipeline on unscored upcoming curated props")
    parser.add_argument("--ai-limit", type=int, default=3, help="Max curated props to score with OpenAI+Claude per cycle")
    parser.add_argument("--sync-only", action="store_true", help="Only run DB Pikkit/temp.picks sync without calling SharpAPI")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    conn = get_db_connection()
    with conn.cursor() as cur:
        ensure_pikkit_prop_table(cur)
        ensure_temp_picks_prop_columns(cur)

    if args.sync_only:
        sync_stats = sync_pikkit_props_to_temp_picks(conn, days=35)
        print(f"[dk_props] Sync-only complete: {sync_stats}")
        conn.close()
        return 0

    api_key = load_api_key()
    now_et = dt.datetime.now(ZoneInfo("America/New_York"))
    today_str = now_et.strftime("%Y-%m-%d")
    tomorrow_str = (now_et + dt.timedelta(days=1)).strftime("%Y-%m-%d")

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, sport, date, away_team, home_team, dk_id, sharpapi_id, pk_id
            FROM sports.data
            WHERE date::date IN (%s::date, %s::date)
              AND COALESCE(is_final, FALSE) IS FALSE
              AND sport IN ('NBA', 'WNBA', 'NHL', 'NFL', 'MLB')
            ORDER BY date ASC
            """,
            (today_str, tomorrow_str),
        )
        board_games = cur.fetchall()

    active_sports = []
    for row in board_games:
        if row[1] in SPORT_TO_SHARP_LEAGUE_MARKETS and row[1] not in active_sports:
            active_sports.append(row[1])

    tasks: List[Tuple[str, str, str]] = []
    for sp in active_sports:
        lg, mkts = SPORT_TO_SHARP_LEAGUE_MARKETS[sp]
        for mkt in mkts:
            tasks.append((sp, lg, mkt))

    max_reqs = 20 if args.full else max(1, args.max_requests)
    raw_prop_odds: List[Dict[str, Any]] = []

    if api_key and tasks:
        state = load_scan_state()
        start_idx = int(state.get("cursor_idx", 0)) % len(tasks)
        ordered_tasks = tasks[start_idx:] + tasks[:start_idx]

        reqs_made = 0
        next_idx = start_idx
        for t_offset, (sp, lg, mkt) in enumerate(ordered_tasks):
            if reqs_made >= max_reqs:
                break
            page_offset = 0
            while reqs_made < max_reqs and page_offset <= 400:
                if reqs_made > 0:
                    time.sleep(5.2)
                rows, has_more = fetch_sharp_prop_page(api_key, lg, mkt, offset=page_offset, limit=200)
                reqs_made += 1
                if rows:
                    raw_prop_odds.extend(rows)
                if not has_more or len(rows) < 200:
                    break
                page_offset += 200
            next_idx = (start_idx + t_offset + 1) % len(tasks)

        state["cursor_idx"] = next_idx
        state["updated_at"] = now_et.isoformat()
        save_scan_state(state)
        print(f"[dk_props] Fetched {len(raw_prop_odds)} main-line prop rows across {reqs_made} SharpAPI calls.")
    else:
        print("[dk_props] No active major-league prop games or API key unavailable; running Pikkit/DB sync.")

    # Match events to sports.data IDs
    event_to_game: Dict[str, Tuple[Any, ...]] = {}
    with conn.cursor() as cur:
        for item in raw_prop_odds:
            eid = str(item.get("event_id") or "").strip()
            if not eid:
                continue
            base_eid = re.sub(r"_b\d+$", "", eid)
            if base_eid in event_to_game:
                continue
            ext_dk = str(item.get("external_event_id") or "").strip()
            raw_away = item.get("away_team") or ""
            raw_home = item.get("home_team") or ""
            lg = (item.get("league") or "").lower()
            sp = LEAGUE_TO_SPORT.get(lg, (item.get("sport") or "").upper())
            ev_start = str(item.get("event_start_time") or "")[:10] or today_str

            matched = None
            if ext_dk:
                for bg in board_games:
                    if bg[5] and ext_dk in str(bg[5]):
                        matched = bg
                        break
            if not matched:
                for bg in board_games:
                    if bg[6] and (base_eid in str(bg[6]) or str(bg[6]) in base_eid):
                        matched = bg
                        break
            if not matched and raw_away and raw_home:
                for cand_date in (today_str, ev_start, tomorrow_str):
                    m_res = match_game_in_db(cur, sp, raw_away, raw_home, cand_date, eid=eid)
                    if m_res:
                        for bg in board_games:
                            if bg[0] == m_res[0]:
                                matched = bg
                                break
                    if matched:
                        break
            event_to_game[base_eid] = matched

    # Group DK & FD main-line props per (sd_id, player_norm, stat_canon)
    grouped: Dict[Tuple[int, str, str], Dict[str, Any]] = {}
    for item in raw_prop_odds:
        if not item.get("is_main_line") or item.get("is_live"):
            continue
        book = (item.get("sportsbook") or "").lower()
        if book not in ("draftkings", "fanduel"):
            continue
        eid = re.sub(r"_b\d+$", "", str(item.get("event_id") or "").strip())
        bg = event_to_game.get(eid)
        if not bg:
            continue
        sd_id = int(bg[0])
        p_raw = (item.get("player_name") or "").strip()
        p_norm = norm_player(p_raw)
        if not p_norm:
            continue
        raw_stat = (item.get("stat_category") or item.get("market_type") or "").lower()
        stat_canon = SHARP_STAT_TO_CANON.get(raw_stat)
        if not stat_canon:
            continue
        try:
            line_f = float(item.get("line"))
            odds_i = int(item.get("odds_american"))
        except (TypeError, ValueError):
            continue
        sel = (item.get("selection_type") or item.get("selection") or "").lower()
        if sel not in ("over", "under"):
            continue

        key = (sd_id, p_norm, stat_canon)
        entry = grouped.setdefault(
            key,
            {
                "game": bg,
                "player_name": p_raw,
                "player_norm": p_norm,
                "stat_canon": stat_canon,
                "dk": {},
                "fd": {},
            },
        )
        b_dict = entry["dk"] if book == "draftkings" else entry["fd"]
        b_dict["line"] = line_f
        b_dict[f"{sel}_am"] = odds_i

    # Load Pikkit prop markets for matched games so we can join Pikkit lines/crowds with DK/FD
    sd_ids = list({bg[0] for bg in board_games})
    pk_lookup_all: Dict[Tuple[int, str, str], List[Tuple[Any, ...]]] = {}
    if sd_ids:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, sports_data_id, player_name, stat_type, line_value,
                       over_pick_pct, COALESCE(paired_picks, market_total_picks, pop_pick_count, 0) AS slips,
                       over_odds_am, under_odds_am, COALESCE(source_type, '') AS source_type
                FROM sports.pikkit_prop_markets
                WHERE sports_data_id = ANY(%s)
                ORDER BY
                    CASE WHEN over_odds_am IS NOT NULL AND under_odds_am IS NOT NULL THEN 0 ELSE 1 END ASC,
                    CASE WHEN COALESCE(source_type, '') = 'popular_pick' THEN 1 ELSE 0 END ASC,
                    COALESCE(paired_picks, market_total_picks, pop_pick_count, 0) DESC
                """,
                (sd_ids,),
            )
            for pm_row in cur.fetchall():
                pm_sd = int(pm_row[1])
                pm_pnorm = norm_player(pm_row[2] or "")
                pm_stat = str(pm_row[3] or "")
                if pm_pnorm:
                    pk_lookup_all.setdefault((pm_sd, pm_pnorm, pm_stat), []).append(pm_row)

    promoted_count = 0
    enriched_pm_count = 0

    with conn.cursor() as cur:
        for (sd_id, p_norm, stat_canon), entry in grouped.items():
            dk = entry["dk"]
            if "line" not in dk:
                continue
            fd = entry["fd"]
            bg = entry["game"]
            sport = bg[1]
            away_team = bg[3]
            home_team = bg[4]
            dk_id = bg[5] or f"{today_str.replace('-', '')}{sport}{sd_id}"

            pm_rows = pk_lookup_all.get((sd_id, p_norm, stat_canon), [])
            pm_match = pm_rows[0] if pm_rows else None
            pk_line = float(pm_match[4]) if (pm_match and pm_match[4] is not None) else None
            pk_over_pct = float(pm_match[5]) if (pm_match and pm_match[5] is not None) else None
            pk_slips = int(pm_match[6] or 0) if pm_match else 0
            pk_over_am = int(pm_match[7]) if (pm_match and pm_match[7] is not None) else None
            pk_under_am = int(pm_match[8]) if (pm_match and pm_match[8] is not None) else None
            pk_src_type = str(pm_match[9] or "") if pm_match else ""

            metrics = compute_dk_differential_metrics(
                stat_canon=stat_canon,
                dk_line=dk["line"],
                dk_over_am=dk.get("over_am"),
                dk_under_am=dk.get("under_am"),
                fd_line=fd.get("line"),
                fd_over_am=fd.get("over_am"),
                fd_under_am=fd.get("under_am"),
                pk_line=pk_line,
                pk_over_pct=pk_over_pct,
                pk_slips=pk_slips,
                pk_over_am=pk_over_am,
                pk_under_am=pk_under_am,
                pk_source_type=pk_src_type,
            )

            if pm_rows and not args.dry_run:
                for row_pm in pm_rows:
                    r_pk_line = float(row_pm[4]) if row_pm[4] is not None else None
                    r_pk_opct = float(row_pm[5]) if row_pm[5] is not None else None
                    r_pk_slips = int(row_pm[6] or 0)
                    r_pk_oam = int(row_pm[7]) if row_pm[7] is not None else None
                    r_pk_uam = int(row_pm[8]) if row_pm[8] is not None else None
                    r_pk_src = str(row_pm[9] or "")
                    row_metrics = compute_dk_differential_metrics(
                        stat_canon=stat_canon,
                        dk_line=dk["line"],
                        dk_over_am=dk.get("over_am"),
                        dk_under_am=dk.get("under_am"),
                        fd_line=fd.get("line"),
                        fd_over_am=fd.get("over_am"),
                        fd_under_am=fd.get("under_am"),
                        pk_line=r_pk_line,
                        pk_over_pct=r_pk_opct,
                        pk_slips=r_pk_slips,
                        pk_over_am=r_pk_oam,
                        pk_under_am=r_pk_uam,
                        pk_source_type=r_pk_src,
                    )
                    u_pct = round(100.0 - r_pk_opct, 2) if r_pk_opct is not None else None
                    c_diff = round(abs(2.0 * r_pk_opct - 100.0), 2) if r_pk_opct is not None else None
                    cur.execute(
                        """
                        UPDATE sports.pikkit_prop_markets
                        SET dk_line = %s,
                            dk_over_odds_am = %s,
                            dk_under_odds_am = %s,
                            fd_line = %s,
                            fd_over_odds_am = %s,
                            fd_under_odds_am = %s,
                            dk_line_diff = %s,
                            dk_edge_pct = %s,
                            under_pick_pct = COALESCE(%s, under_pick_pct),
                            crowd_diff_pct = COALESCE(%s, crowd_diff_pct),
                            updated_at = NOW()
                        WHERE id = %s
                        """,
                        (
                            dk["line"],
                            dk.get("over_am"),
                            dk.get("under_am"),
                            fd.get("line"),
                            fd.get("over_am"),
                            fd.get("under_am"),
                            row_metrics.get("dk_line_diff"),
                            row_metrics.get("dk_edge_pct"),
                            u_pct,
                            c_diff,
                            int(row_pm[0]),
                        ),
                    )
                    enriched_pm_count += 1

            # Also enrich any existing VSiN / DrChao / JD prop in temp.picks matching this player+stat+game
            if not args.dry_run:
                cur.execute(
                    """
                    UPDATE temp.picks
                    SET dk_prop_line = %s,
                        dk_prop_odds = CASE
                            WHEN prop_direction = 'UNDER' THEN COALESCE(%s, dk_prop_odds)
                            WHEN prop_direction = 'OVER' THEN COALESCE(%s, dk_prop_odds)
                            ELSE dk_prop_odds
                        END,
                        dk_consensus_line = %s,
                        dk_line_diff = CASE
                            WHEN prop_direction = 'UNDER' THEN ROUND((%s - %s)::numeric, 2)
                            WHEN prop_direction = 'OVER' THEN ROUND((%s - %s)::numeric, 2)
                            ELSE %s
                        END,
                        dk_edge_pct = COALESCE(dk_edge_pct, %s)
                    WHERE sports_data_id = %s
                      AND prop IS TRUE
                      AND LOWER(COALESCE(player_name, '')) = LOWER(%s)
                      AND COALESCE(prop_stat_type, '') = %s
                    """,
                    (
                        dk["line"],
                        dk.get("under_am"),
                        dk.get("over_am"),
                        metrics.get("consensus_line"),
                        dk["line"], metrics.get("consensus_line"),
                        metrics.get("consensus_line"), dk["line"],
                        metrics.get("dk_line_diff"),
                        metrics.get("dk_edge_pct"),
                        sd_id,
                        entry["player_name"],
                        stat_canon,
                    ),
                )

            # ONLY record a Pikkit/DK prop as a pick in `temp.picks` when:
            #   1. The game is within the ~30-minute pre-game window ([-5, 35] minutes before kickoff), AND
            #   2. The prop meets the criteria to analyze for #goldmine-props or #propawinnabaego!
            from pikkit_props_store import (
                does_pikkit_prop_qualify_for_pregame_analysis,
                upsert_qualifying_prop_to_temp_picks,
            )
            g_dt = bg[2]
            now_et_naive = now_et.replace(tzinfo=None)
            in_t30m_window = False
            if isinstance(g_dt, dt.datetime) and g_dt.time() != dt.time(0, 0):
                mins_to_start = (g_dt.replace(tzinfo=None) - now_et_naive).total_seconds() / 60.0
                in_t30m_window = (-5.0 <= mins_to_start <= 35.0)

            qual_dir = None
            if in_t30m_window and pm_match is not None:
                qual_dir = does_pikkit_prop_qualify_for_pregame_analysis(
                    sport=sport,
                    stat_canon=stat_canon,
                    line_val=dk["line"],
                    over_odds_am=dk.get("over_am"),
                    under_odds_am=dk.get("under_am"),
                    over_pick_pct=pk_over_pct,
                    paired_picks=pk_slips,
                )

            if in_t30m_window and qual_dir:
                direction = qual_dir
                dk_odds_am = (dk.get("under_am") if direction == "UNDER" else dk.get("over_am")) or metrics.get("dk_odds_am") or -110
                stat_label = STAT_LABELS.get(stat_canon, stat_canon.replace("_", " ").title())
                mid = stable_prop_mid(sd_id, p_norm, stat_canon, direction)
                pick_text = (
                    f"{away_team} at {home_team} {entry['player_name']} "
                    f"{direction} {dk['line']:g} ({int(dk_odds_am):+d}) [ {stat_label} ]"
                )
                if args.dry_run:
                    print(f"  [DRY-RUN T-30m PROMOTE] mid={mid}: {pick_text}")
                    promoted_count += 1
                else:
                    upsert_qualifying_prop_to_temp_picks(
                        cur,
                        sports_data_id=sd_id,
                        sport=sport,
                        away_team=away_team,
                        home_team=home_team,
                        player_name=entry["player_name"],
                        stat_canon=stat_canon,
                        direction=direction,
                        line_val=float(dk["line"]),
                        odds_am=int(dk_odds_am),
                        vsingameid=str(dk_id),
                        expert_name="DK Differential",
                        prop_source="dk_diff",
                        pk_prop_market_id=int(pm_match[0]) if pm_match else None,
                        pk_over_pct=pk_over_pct,
                        pk_total_picks=pk_slips,
                        dk_prop_line=float(dk["line"]),
                        dk_prop_odds=int(dk_odds_am),
                        dk_consensus_line=metrics.get("consensus_line"),
                        dk_line_diff=metrics.get("dk_line_diff"),
                        dk_edge_pct=metrics.get("dk_edge_pct"),
                    )
                    promoted_count += 1

    sync_stats = sync_pikkit_props_to_temp_picks(conn, days=14)
    print(
        f"[dk_props] Enriched {enriched_pm_count} Pikkit prop rows, promoted/updated "
        f"{promoted_count} DK Differential props, synced temp.picks: {sync_stats}"
    )

    if args.run_ai:
        scored_cnt = run_upcoming_curated_prop_ai(conn, ai_limit=args.ai_limit, dry_run=args.dry_run)
        print(f"[dk_props] Scored {scored_cnt} upcoming curated props via OpenAI + Claude.")

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
