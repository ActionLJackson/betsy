#!/usr/bin/env python3
"""
backfill_covers_consensus.py
============================
Historical Covers.com Consensus (`overall` public % + `top10pct` leaderboard % + raw pick counts)
backfill worker designed to run on the remote Lightsail server (`betsy`).

Rules enforced:
- STRICTLY UPDATE-ONLY (`UPDATE sports.data ... WHERE id = %s`). NEVER INSERTs new rows.
- Fetches each historical `(date, league)` from `contests.covers.com/consensus/...` ONCE,
  and applies matched updates to BOTH:
    1. Lightsail local PostgreSQL (`127.0.0.1:5432`)
    2. Mac Studio primary PostgreSQL (`127.0.0.1:15432` reverse SSH tunnel, when reachable)
  so both Historical Boards stay 100% synchronized.
- Walks newest -> oldest (`CURRENT_DATE` down to `--min-date`) and checkpoints completed
  `(date, league)` pairs in `data_lake/covers/backfill_consensus_checkpoint.json` for clean resume.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import psycopg2
import requests

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

import update_covers as uc  # noqa: E402

SPORT_TO_COVERS_LEAGUE: Dict[str, str] = {
    "NHL": "nhl",
    "NBA": "nba",
    "CBB": "ncaab",
    "NFL": "nfl",
    "CFB": "ncaaf",
    "MLB": "mlb",
    "WNBA": "wnba",
}

CHECKPOINT_PATH = REPO_DIR / "data_lake" / "covers" / "backfill_consensus_checkpoint.json"


def _connect_db(host: str, port: int, dbname: str = "sports", user: str = "postgres"):
    conn = psycopg2.connect(
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        connect_timeout=5,
    )
    conn.autocommit = False
    return conn


def _load_checkpoint() -> Set[str]:
    if not CHECKPOINT_PATH.is_file():
        return set()
    try:
        data = json.loads(CHECKPOINT_PATH.read_text())
        if isinstance(data, dict) and isinstance(data.get("done"), list):
            return set(str(x) for x in data["done"])
    except Exception:
        pass
    return set()


def _save_checkpoint(done: Set[str]) -> None:
    try:
        CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CHECKPOINT_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"updated_at": dt.datetime.now().isoformat(), "done": sorted(done)}))
        tmp.replace(CHECKPOINT_PATH)
    except Exception as exc:
        print(f"[backfill_covers] Warning saving checkpoint: {exc}", flush=True)


def _fetch_table_with_backoff(
    url: str,
    is_totals: bool,
    ref_year: int,
    ref_date: dt.date,
    sleep_sec: float,
) -> List[Dict[str, Any]]:
    for attempt in range(3):
        try:
            resp = requests.get(url, headers=uc.HEADERS, timeout=22)
            if resp.status_code == 429 or resp.status_code >= 500:
                wait = (attempt + 1) * 4.0
                print(f"[backfill_covers] HTTP {resp.status_code} on {url}, sleeping {wait:.1f}s...", flush=True)
                time.sleep(wait)
                continue
            if resp.status_code != 200:
                time.sleep(sleep_sec)
                return []
            # Reuse update_covers HTML parser logic via monkey-free soup parse
            rows = _parse_html_consensus_rows(resp.text, is_totals=is_totals, ref_year=ref_year, ref_date=ref_date)
            time.sleep(sleep_sec)
            return rows
        except Exception as exc:
            wait = (attempt + 1) * 2.5
            print(f"[backfill_covers] Fetch error ({attempt+1}/3) {url}: {exc}", flush=True)
            time.sleep(wait)
    return []


def _parse_consensus_date_cell_local(
    date_text: str,
    ref_year: int,
    ref_date: Optional[dt.date] = None,
) -> Optional[dt.datetime]:
    import re

    if not date_text:
        return None
    m_dt = re.search(
        r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})\b",
        date_text,
        re.IGNORECASE,
    )
    if not m_dt:
        return None
    mon_str = m_dt.group(1)[:3].title()
    day_int = int(m_dt.group(2))
    eff_year = ref_year
    if ref_date is not None:
        if ref_date.month == 1 and mon_str == "Dec":
            eff_year = ref_year - 1
        elif ref_date.month == 12 and mon_str == "Jan":
            eff_year = ref_year + 1
    try:
        d_val = dt.datetime.strptime(f"{eff_year} {mon_str} {day_int:02d}", "%Y %b %d").date()
    except ValueError:
        return None

    m_tm = re.search(r"(\d{1,2}):(\d{2})\s*(am|pm)", date_text, re.IGNORECASE)
    if m_tm:
        hr = int(m_tm.group(1))
        mn = int(m_tm.group(2))
        ampm = m_tm.group(3).upper()
        if ampm == "PM" and hr != 12:
            hr += 12
        elif ampm == "AM" and hr == 12:
            hr = 0
        return dt.datetime.combine(d_val, dt.time(hr, mn))
    return dt.datetime.combine(d_val, dt.time(0, 0))


def _parse_html_consensus_rows(
    html: str,
    is_totals: bool,
    ref_year: int,
    ref_date: dt.date,
) -> List[Dict[str, Any]]:
    from bs4 import BeautifulSoup
    import re

    rows_out: List[Dict[str, Any]] = []
    soup = BeautifulSoup(html, "html.parser")
    trs = soup.select(".covers-CoversConsensus-consensusTableContainer table tr")
    for tr in trs[1:]:
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue

        lg_el = tds[0].select_one(".covers-CoversConsensus-table--league")
        lg_txt = (lg_el.get_text(strip=True) if lg_el else "").lower()
        sport = uc.COVERS_LEAGUE_TO_SPORT.get(lg_txt)
        if not sport:
            continue

        tb1 = tds[0].select_one(".covers-CoversConsensus-table--teamBlock")
        tb2 = tds[0].select_one(".covers-CoversConsensus-table--teamBlock2")
        if not tb1 or not tb2:
            continue

        a1, a2 = tb1.find("a"), tb2.find("a")
        img1, img2 = tb1.find("img"), tb2.find("img")
        away_title = (a1.get("title") if a1 else "") or (a1.get_text(strip=True) if a1 else "")
        home_title = (a2.get("title") if a2 else "") or (a1 and "")
        home_title = (a2.get("title") if a2 else "") or (a2.get_text(strip=True) if a2 else "")
        away_short = a1.get_text(strip=True) if a1 else ""
        home_short = a2.get_text(strip=True) if a2 else ""
        away_alt = re.sub(r"\s+Picks$", "", (img1.get("alt") or "").strip(), flags=re.IGNORECASE) if img1 else ""
        home_alt = re.sub(r"\s+Picks$", "", (img2.get("alt") or "").strip(), flags=re.IGNORECASE) if img2 else ""

        dt_val = _parse_consensus_date_cell_local(
            tds[1].get_text(" ", strip=True),
            ref_year=ref_year,
            ref_date=ref_date,
        )
        if not dt_val:
            continue

        pct_lines = [s.strip() for s in tds[2].get_text("\n", strip=True).splitlines() if s.strip()]
        pick_lines = [s.strip() for s in tds[4].get_text("\n", strip=True).splitlines() if s.strip()]
        nums_pct = [int(m.group(1)) for line in pct_lines for m in [re.search(r"(\d+)\s*%", line)] if m]
        nums_picks = [int(m.group(1)) for line in pick_lines for m in [re.search(r"(\d+)", line)] if m]
        if len(nums_pct) < 2:
            continue

        total_picks = sum(nums_picks[:2]) if len(nums_picks) >= 2 else (nums_picks[0] if nums_picks else 0)
        if is_totals:
            first_line_lower = pct_lines[0].lower() if pct_lines else ""
            if "under" in first_line_lower and "over" not in first_line_lower:
                over_pct = nums_pct[1]
            else:
                over_pct = nums_pct[0]
            away_pct = None
        else:
            away_pct = nums_pct[0]
            over_pct = None

        contest_uuid = None
        if len(tds) >= 6:
            det_a = tds[5].find("a", href=True)
            if det_a:
                m_uuid = re.search(r"matchupconsensusdetails/([0-9a-fA-F\-]{20,})", det_a["href"])
                if m_uuid:
                    contest_uuid = m_uuid.group(1)

        rows_out.append({
            "sport": sport,
            "date": dt_val,
            "away_title": away_title,
            "home_title": home_title,
            "away_short": away_short,
            "home_short": home_short,
            "away_alt": away_alt,
            "home_alt": home_alt,
            "away_pct": away_pct,
            "over_pct": over_pct,
            "total_picks": total_picks,
            "contest_uuid": contest_uuid,
        })
    return rows_out


def _apply_fetched_consensus_to_db(
    conn,
    resolver: uc.CoversTeamResolver,
    sport: str,
    fetched_sets: List[Tuple[bool, bool, List[Dict[str, Any]]]],
) -> int:
    """
    Matches fetched consensus items against `conn` and runs STRICTLY UPDATE-ONLY statements
    on `sports.data` (`COALESCE(new_val, existing_col)`). Returns number of rows updated.
    """
    is_ml_sport = sport in ("NHL", "MLB")
    updates_by_gid: Dict[int, Dict[str, Any]] = {}

    with conn.cursor() as cur:
        for is_totals, is_top10, parsed_rows in fetched_sets:
            for item in parsed_rows:
                a_nick = item["away_alt"].split()[-1] if item["away_alt"] else ""
                h_nick = item["home_alt"].split()[-1] if item["home_alt"] else ""
                away_res = resolver.resolve(
                    sport,
                    item["away_title"],
                    nickname=a_nick,
                    shortname=item["away_short"],
                    slug=item["away_alt"].replace(" ", "-"),
                )
                home_res = resolver.resolve(
                    sport,
                    item["home_title"],
                    nickname=h_nick,
                    shortname=item["home_short"],
                    slug=item["home_alt"].replace(" ", "-"),
                )
                existing, is_inverted = uc.find_existing_game_in_db(
                    cur,
                    resolver,
                    sport=sport,
                    game_date=item["date"].date(),
                    away_team=away_res,
                    home_team=home_res,
                    raw_away=item["away_title"],
                    raw_home=item["home_title"],
                )
                if not existing:
                    continue

                gid = existing["id"]
                u = updates_by_gid.setdefault(
                    gid,
                    {
                        "contest_uuid": None,
                        "tickets_covers": None,
                        "tickets_covers_t": None,
                        "tickets_covers_ml": None,
                        "top10_covers": None,
                        "top10_covers_t": None,
                        "top10_covers_ml": None,
                        "picks_covers": None,
                        "picks_covers_t": None,
                        "picks_covers_ml": None,
                        "top10_picks_covers": None,
                        "top10_picks_covers_t": None,
                        "top10_picks_covers_ml": None,
                    },
                )
                if item.get("contest_uuid"):
                    u["contest_uuid"] = item["contest_uuid"]

                if is_totals:
                    ov_pct = item["over_pct"]
                    p_cnt = item["total_picks"]
                    if is_top10:
                        u["top10_covers_t"] = ov_pct
                        u["top10_picks_covers_t"] = p_cnt
                    else:
                        u["tickets_covers_t"] = ov_pct
                        u["picks_covers_t"] = p_cnt
                else:
                    aw_pct = item["away_pct"]
                    if aw_pct is not None and is_inverted:
                        aw_pct = 100 - int(aw_pct)
                    p_cnt = item["total_picks"]
                    if is_ml_sport:
                        if is_top10:
                            u["top10_covers_ml"] = aw_pct
                            u["top10_picks_covers_ml"] = p_cnt
                        else:
                            u["tickets_covers_ml"] = aw_pct
                            u["picks_covers_ml"] = p_cnt
                    else:
                        if is_top10:
                            u["top10_covers"] = aw_pct
                            u["top10_picks_covers"] = p_cnt
                        else:
                            u["tickets_covers"] = aw_pct
                            u["picks_covers"] = p_cnt

        updated = 0
        for gid, u in updates_by_gid.items():
            cur.execute(
                """
                UPDATE sports.data
                SET covers_contest_id = COALESCE(%s, covers_contest_id),
                    tickets_covers = COALESCE(%s, tickets_covers),
                    tickets_covers_t = COALESCE(%s, tickets_covers_t),
                    tickets_covers_ml = COALESCE(%s, tickets_covers_ml),
                    top10_covers = COALESCE(%s, top10_covers),
                    top10_covers_t = COALESCE(%s, top10_covers_t),
                    top10_covers_ml = COALESCE(%s, top10_covers_ml),
                    picks_covers = COALESCE(%s, picks_covers),
                    picks_covers_t = COALESCE(%s, picks_covers_t),
                    picks_covers_ml = COALESCE(%s, picks_covers_ml),
                    top10_picks_covers = COALESCE(%s, top10_picks_covers),
                    top10_picks_covers_t = COALESCE(%s, top10_picks_covers_t),
                    top10_picks_covers_ml = COALESCE(%s, top10_picks_covers_ml),
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (
                    u["contest_uuid"],
                    u["tickets_covers"],
                    u["tickets_covers_t"],
                    u["tickets_covers_ml"],
                    u["top10_covers"],
                    u["top10_covers_t"],
                    u["top10_covers_ml"],
                    u["picks_covers"],
                    u["picks_covers_t"],
                    u["picks_covers_ml"],
                    u["top10_picks_covers"],
                    u["top10_picks_covers_t"],
                    u["top10_picks_covers_ml"],
                    gid,
                ),
            )
            updated += cur.rowcount
    conn.commit()
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill historical Covers Normal & Top 10% consensus splits (UPDATE-only).")
    parser.add_argument("--min-date", default="2018-01-01", help="Earliest YYYY-MM-DD date to backfill (default: 2018-01-01)")
    parser.add_argument("--max-date", default=None, help="Latest YYYY-MM-DD date to backfill (default: today ET)")
    parser.add_argument("--max-tasks", type=int, default=0, help="Optional cap on (date, sport) pairs for testing (0 = unlimited)")
    parser.add_argument("--sleep", type=float, default=0.35, help="Polite sleep seconds between Covers HTTP requests")
    parser.add_argument("--ignore-checkpoint", action="store_true", help="Re-process even if in checkpoint")
    args = parser.parse_args()

    today_et = dt.datetime.now(uc.NY_TZ).date()
    max_dt = dt.date.fromisoformat(args.max_date) if args.max_date else today_et
    min_dt = dt.date.fromisoformat(args.min_date)

    local_conn = _connect_db("127.0.0.1", 5432)
    tunnel_conn = None
    try:
        tunnel_conn = _connect_db("127.0.0.1", 15432)
        print("[backfill_covers] Connected to BOTH local DB (5432) and primary tunnel DB (15432).", flush=True)
    except Exception as exc:
        print(f"[backfill_covers] Connected to local DB (5432) only (tunnel 15432 unavailable: {exc}).", flush=True)

    with local_conn.cursor() as cur:
        local_resolver = uc.CoversTeamResolver(cur)
    tunnel_resolver = None
    if tunnel_conn is not None:
        with tunnel_conn.cursor() as tcur:
            tunnel_resolver = uc.CoversTeamResolver(tcur)

    # Discover all historical (date, sport) pairs with missing Covers consensus splits
    source_conn = tunnel_conn if tunnel_conn is not None else local_conn
    with source_conn.cursor() as cur:
        cur.execute(
            """
            SELECT date::date AS gdate, UPPER(sport) AS sp, COUNT(*) AS n_missing
            FROM sports.data
            WHERE date::date BETWEEN %s AND %s
              AND UPPER(sport) IN ('NHL', 'NBA', 'CBB', 'NFL', 'CFB', 'MLB', 'WNBA')
              AND (
                  (UPPER(sport) IN ('NHL', 'MLB') AND (tickets_covers_ml IS NULL OR top10_covers_ml IS NULL))
                  OR (UPPER(sport) NOT IN ('NHL', 'MLB') AND (tickets_covers IS NULL OR top10_covers IS NULL))
                  OR tickets_covers_t IS NULL
                  OR top10_covers_t IS NULL
              )
            GROUP BY 1, 2
            ORDER BY 1 DESC, 2 ASC
            """,
            (min_dt, max_dt),
        )
        tasks = cur.fetchall()

    done_set = set() if args.ignore_checkpoint else _load_checkpoint()
    pending = [
        (gdate, sp, cnt)
        for (gdate, sp, cnt) in tasks
        if (f"{gdate.isoformat()}:{sp}" not in done_set) or (gdate >= today_et - dt.timedelta(days=1))
    ]
    print(
        f"[backfill_covers] Found {len(tasks)} (date, sport) pairs in [{min_dt} .. {max_dt}], "
        f"{len(pending)} pending after checkpoint.",
        flush=True,
    )

    processed = 0
    total_local_updated = 0
    total_tunnel_updated = 0

    for gdate, sp, missing_cnt in pending:
        if args.max_tasks and processed >= args.max_tasks:
            break

        lg = SPORT_TO_COVERS_LEAGUE.get(sp)
        if not lg:
            continue

        date_iso = gdate.isoformat()
        sfx = f"/{date_iso}"
        endpoints = [
            (f"https://contests.covers.com/consensus/topconsensus/{lg}/overall{sfx}", False, False),
            (f"https://contests.covers.com/consensus/topconsensus/{lg}/top10pct{sfx}", False, True),
            (f"https://contests.covers.com/consensus/topoverunderconsensus/{lg}/overall{sfx}", True, False),
            (f"https://contests.covers.com/consensus/topoverunderconsensus/{lg}/top10pct{sfx}", True, True),
        ]

        fetched_sets: List[Tuple[bool, bool, List[Dict[str, Any]]]] = []
        raw_row_total = 0
        for url, is_totals, is_top10 in endpoints:
            rows = _fetch_table_with_backoff(
                url,
                is_totals=is_totals,
                ref_year=gdate.year,
                ref_date=gdate,
                sleep_sec=args.sleep,
            )
            raw_row_total += len(rows)
            if rows:
                fetched_sets.append((is_totals, is_top10, rows))

        upd_local = 0
        upd_tunnel = 0
        if fetched_sets:
            try:
                upd_local = _apply_fetched_consensus_to_db(local_conn, local_resolver, sp, fetched_sets)
                total_local_updated += upd_local
            except Exception as exc:
                local_conn.rollback()
                print(f"[backfill_covers] Local DB error on {date_iso} {sp}: {exc}", flush=True)
                try:
                    local_conn = _connect_db("127.0.0.1", 5432)
                except Exception:
                    pass

            if tunnel_conn is not None and tunnel_resolver is not None:
                try:
                    upd_tunnel = _apply_fetched_consensus_to_db(tunnel_conn, tunnel_resolver, sp, fetched_sets)
                    total_tunnel_updated += upd_tunnel
                except Exception as exc:
                    try:
                        tunnel_conn.rollback()
                    except Exception:
                        pass
                    print(f"[backfill_covers] Tunnel DB (15432) error on {date_iso} {sp}: {exc} — reconnecting...", flush=True)
                    try:
                        tunnel_conn = _connect_db("127.0.0.1", 15432)
                        with tunnel_conn.cursor() as tcur:
                            tunnel_resolver = uc.CoversTeamResolver(tcur)
                        upd_tunnel = _apply_fetched_consensus_to_db(tunnel_conn, tunnel_resolver, sp, fetched_sets)
                        total_tunnel_updated += upd_tunnel
                    except Exception as exc2:
                        print(f"[backfill_covers] Tunnel DB reconnect failed: {exc2}", flush=True)

        processed += 1
        if gdate < today_et:
            done_set.add(f"{date_iso}:{sp}")
            if processed % 10 == 0:
                _save_checkpoint(done_set)

        print(
            f"[{processed}/{len(pending)}] {date_iso} {sp:4s} (missing={missing_cnt:3d}) -> "
            f"scraped_rows={raw_row_total:3d} | updated local={upd_local:3d}, primary={upd_tunnel:3d} "
            f"(totals: local={total_local_updated}, primary={total_tunnel_updated})",
            flush=True,
        )

    _save_checkpoint(done_set)
    print(
        f"[backfill_covers] DONE! Processed {processed} tasks | "
        f"total_local_updated={total_local_updated} | total_primary_updated={total_tunnel_updated}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
