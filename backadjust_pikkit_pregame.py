#!/usr/bin/env python3
"""
backadjust_pikkit_pregame.py

Back-adjusts historical `sports.data` rows whose Pikkit splits/volume/line-movement
were mutated by in-game live betting (`pikkit_refresh_event.py` polling up to T+100m).

Sources used (strictly pre-kickoff):
1. `public.sports_gameanalysissnapshot.raw_data['database']` with `created_at < kickoff`
   (captures exact T-5m..T-35m pre-game row right before kickoff).
2. Pre-game cached Pikkit JSONs (`info.status == 'not_started'`) across `pikkit_splits/`,
   `pikkit_db/clean/`, and `~/tmp/responses/*.tar.gz`.

Writes every modified row's before/after state to `temp.pikkit_pregame_backadjust_audit`.
"""

import argparse
import glob
import gzip
import json
import os
import sys
import tarfile
from typing import Any, Dict, Optional

import psycopg2
from psycopg2.extras import RealDictCursor, execute_values

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

from importers.import_pikkit_raw_json import parse_single_pikkit_dict

DB_DSN = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")

PIKKIT_COLS = [
    "tickets_pk",
    "cash_pk",
    "tickets_pk_ml",
    "cash_pk_ml",
    "tickets_pk_t",
    "cash_pk_t",
    "total_wagered_pk",
    "num_bets_pk",
    "lm_spread_change_pk",
    "lm_total_change_pk",
    "lm_ml_change_pk",
    "close_spread_pk",
    "close_total_pk",
    "close_ml_pk",
]

AUDIT_DDL = """
CREATE SCHEMA IF NOT EXISTS temp;
CREATE TABLE IF NOT EXISTS temp.pikkit_pregame_backadjust_audit (
    id SERIAL PRIMARY KEY,
    game_id INTEGER NOT NULL,
    pk_id TEXT,
    sport TEXT,
    game_date TIMESTAMP WITHOUT TIME ZONE,
    source TEXT NOT NULL,
    snapshot_created_at TIMESTAMPTZ,
    old_values JSONB NOT NULL,
    new_values JSONB NOT NULL,
    adjusted_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_pk_backadj_game_id ON temp.pikkit_pregame_backadjust_audit (game_id);
"""


def _num(val: Any, as_int: bool = False) -> Optional[Any]:
    if val in (None, "", "None", "null"):
        return None
    try:
        f = float(val)
        return int(round(f)) if as_int else round(f, 2)
    except (ValueError, TypeError):
        return None


def extract_snapshot_pregame_vals(db_json: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "tickets_pk": _num(db_json.get("tickets_pk"), as_int=True),
        "cash_pk": _num(db_json.get("cash_pk"), as_int=True),
        "tickets_pk_ml": _num(db_json.get("tickets_pk_ml"), as_int=True),
        "cash_pk_ml": _num(db_json.get("cash_pk_ml"), as_int=True),
        "tickets_pk_t": _num(db_json.get("tickets_pk_t"), as_int=True),
        "cash_pk_t": _num(db_json.get("cash_pk_t"), as_int=True),
        "total_wagered_pk": _num(db_json.get("total_wagered_pk"), as_int=False),
        "num_bets_pk": _num(db_json.get("num_bets_pk"), as_int=True),
        "lm_spread_change_pk": _num(db_json.get("lm_spread_change_pk"), as_int=False),
        "lm_total_change_pk": _num(db_json.get("lm_total_change_pk"), as_int=False),
        "lm_ml_change_pk": _num(db_json.get("lm_ml_change_pk"), as_int=False),
        "close_spread_pk": _num(db_json.get("close_spread_pk"), as_int=False),
        "close_total_pk": _num(db_json.get("close_total_pk"), as_int=False),
        "close_ml_pk": _num(db_json.get("close_ml_pk"), as_int=False),
    }


def load_pregame_json_cache_index(needed_pk_ids: set) -> Dict[str, Dict[str, Any]]:
    """Scans local response_*.json.gz files and tar archives for pre-game snapshots of needed_pk_ids."""
    found: Dict[str, Dict[str, Any]] = {}
    if not needed_pk_ids:
        return found

    search_dirs = [
        os.path.join(REPO_DIR, "pikkit_splits"),
        os.path.join(REPO_DIR, "pikkit_db", "clean"),
    ]
    for sdir in search_dirs:
        if not os.path.isdir(sdir):
            continue
        for fp in glob.glob(os.path.join(sdir, "response_*.json*")):
            bname = os.path.basename(fp)
            pid = bname.replace("response_", "").replace(".json.gz", "").replace(".json", "")
            if pid not in needed_pk_ids or pid in found:
                continue
            try:
                if fp.endswith(".gz"):
                    with gzip.open(fp, "rt", encoding="utf-8") as f:
                        d = json.load(f)
                else:
                    with open(fp, "r", encoding="utf-8") as f:
                        d = json.load(f)
            except Exception:
                continue
            st = str(((d.get("info") or {}).get("status") or "")).strip().lower()
            if st in ("not_started", "notstarted", "open", "scheduled", "pre_match") or d.get("_pregame_snapshot"):
                parsed = parse_single_pikkit_dict(d)
                if parsed and parsed.get("is_pregame_splits") and (
                    parsed.get("total_wagered_pk") is not None or parsed.get("tickets_pk") is not None or parsed.get("tickets_pk_ml") is not None
                ):
                    found[pid] = parsed

    still_needed = needed_pk_ids - set(found.keys())
    if not still_needed:
        return found

    archive_paths = sorted(glob.glob(os.path.expanduser("~/tmp/responses/*.tar*")))
    for apath in archive_paths:
        if not os.path.isfile(apath):
            continue
        try:
            with tarfile.open(apath, "r:*") as tf:
                for member in tf:
                    if not member.isfile():
                        continue
                    bname = os.path.basename(member.name)
                    if not bname.startswith("response_"):
                        continue
                    pid = bname.replace("response_", "").replace(".json.gz", "").replace(".json", "")
                    if pid not in still_needed or pid in found:
                        continue
                    try:
                        fobj = tf.extractfile(member)
                        if not fobj:
                            continue
                        if bname.endswith(".gz"):
                            with gzip.GzipFile(fileobj=fobj) as gzf:
                                d = json.load(gzf)
                        else:
                            d = json.loads(fobj.read().decode("utf-8", errors="replace"))
                    except Exception:
                        continue
                    st = str(((d.get("info") or {}).get("status") or "")).strip().lower()
                    if st in ("not_started", "notstarted", "open", "scheduled", "pre_match") or d.get("_pregame_snapshot"):
                        parsed = parse_single_pikkit_dict(d)
                        if parsed and parsed.get("is_pregame_splits") and (
                            parsed.get("total_wagered_pk") is not None or parsed.get("tickets_pk") is not None or parsed.get("tickets_pk_ml") is not None
                        ):
                            found[pid] = parsed
        except Exception as exc:
            print(f"[backadjust] Warning scanning archive {apath}: {exc}", file=sys.stderr)

    return found


def values_differ(cur_row: Dict[str, Any], pre_vals: Dict[str, Any]) -> bool:
    check_cols = (
        "tickets_pk", "cash_pk", "tickets_pk_ml", "cash_pk_ml",
        "tickets_pk_t", "cash_pk_t", "total_wagered_pk", "num_bets_pk",
        "lm_spread_change_pk", "lm_total_change_pk", "lm_ml_change_pk",
    )
    for c in check_cols:
        nv = pre_vals.get(c)
        ov = cur_row.get(c)
        if nv is not None and ov is not None:
            if isinstance(nv, float) or isinstance(ov, float):
                if abs(float(nv) - float(ov)) >= 0.5:
                    return True
            elif int(nv) != int(ov):
                return True
    # Check corrupted 0.0 closing ML
    if cur_row.get("close_ml_pk") in (0, 0.0) and pre_vals.get("close_ml_pk") not in (None, 0, 0.0):
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description="Back-adjust historical Pikkit in-play contaminated rows in sports.data")
    parser.add_argument("--dry-run", action="store_true", help="Report counts and sample diffs without writing")
    args = parser.parse_args()

    conn = psycopg2.connect(DB_DSN)
    conn.autocommit = False
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if not args.dry_run:
                cur.execute(AUDIT_DDL)

            # 1. Fetch started/completed games in sports.data that have Pikkit data
            cur.execute(
                """
                SELECT id, pk_id, sport, date, away_team, home_team,
                       tickets_pk, cash_pk, tickets_pk_ml, cash_pk_ml,
                       tickets_pk_t, cash_pk_t, total_wagered_pk, num_bets_pk,
                       lm_spread_change_pk, lm_total_change_pk, lm_ml_change_pk,
                       close_spread_pk, close_total_pk, close_ml_pk
                FROM sports.data
                WHERE (is_final IS TRUE OR (date::time != '00:00:00' AND date < NOW()))
                  AND (pk_id IS NOT NULL OR total_wagered_pk IS NOT NULL OR tickets_pk IS NOT NULL OR tickets_pk_ml IS NOT NULL)
                ORDER BY date DESC, id DESC
                """
            )
            target_games = {r["id"]: dict(r) for r in cur.fetchall()}
            print(f"[backadjust] Loaded {len(target_games)} started/final Pikkit games from sports.data.")

            # 2. Load latest pre-kickoff GameAnalysisSnapshot per game
            cur.execute(
                """
                SELECT DISTINCT ON (s.sports_data_id)
                       s.sports_data_id AS game_id,
                       s.created_at AS snap_created_at,
                       s.raw_data->'database' AS db_row
                FROM public.sports_gameanalysissnapshot s
                JOIN sports.data d ON d.id = s.sports_data_id
                WHERE d.date::time != '00:00:00'
                  AND s.created_at < (d.date AT TIME ZONE 'America/New_York')
                  AND s.raw_data ? 'database'
                  AND (
                      (s.raw_data->'database'->>'total_wagered_pk') IS NOT NULL
                      OR (s.raw_data->'database'->>'tickets_pk') IS NOT NULL
                      OR (s.raw_data->'database'->>'tickets_pk_ml') IS NOT NULL
                  )
                ORDER BY s.sports_data_id, s.created_at DESC
                """
            )
            snap_by_gid = {}
            for r in cur.fetchall():
                if isinstance(r["db_row"], dict):
                    snap_by_gid[r["game_id"]] = (r["snap_created_at"], extract_snapshot_pregame_vals(r["db_row"]))
            print(f"[backadjust] Found {len(snap_by_gid)} pre-kickoff GameAnalysisSnapshot records.")

            # 3. For games without a pre-kickoff DB snapshot, check pre-game cached Pikkit JSONs
            missing_pk_ids = {
                r["pk_id"]
                for gid, r in target_games.items()
                if gid not in snap_by_gid and r.get("pk_id")
            }
            cache_by_pkid = load_pregame_json_cache_index(missing_pk_ids)
            print(f"[backadjust] Found {len(cache_by_pkid)} additional pre-game cached JSON files.")

            updates_to_apply = []
            audit_rows = []
            by_source = {"snapshot_pre_kickoff": 0, "cached_json_pregame": 0}
            by_sport = {}

            for gid, cur_row in target_games.items():
                source = None
                snap_ts = None
                pre_vals = None
                if gid in snap_by_gid:
                    snap_ts, pre_vals = snap_by_gid[gid]
                    source = "snapshot_pre_kickoff"
                elif cur_row.get("pk_id") and cur_row["pk_id"] in cache_by_pkid:
                    pre_vals = cache_by_pkid[cur_row["pk_id"]]
                    source = "cached_json_pregame"

                if not pre_vals or not values_differ(cur_row, pre_vals):
                    continue

                new_vals = {}
                old_vals = {}
                for col in PIKKIT_COLS:
                    old_vals[col] = cur_row.get(col)
                    pv = pre_vals.get(col)
                    if col == "close_ml_pk":
                        if cur_row.get(col) in (None, 0, 0.0) and pv not in (None, 0, 0.0):
                            new_vals[col] = pv
                        else:
                            new_vals[col] = cur_row.get(col)
                    elif col in ("close_spread_pk", "close_total_pk"):
                        new_vals[col] = cur_row.get(col) if cur_row.get(col) is not None else pv
                    else:
                        new_vals[col] = pv if pv is not None else cur_row.get(col)

                updates_to_apply.append((gid, new_vals))
                audit_rows.append((
                    gid,
                    cur_row.get("pk_id"),
                    cur_row.get("sport"),
                    cur_row.get("date"),
                    source,
                    snap_ts,
                    json.dumps(old_vals, default=str),
                    json.dumps(new_vals, default=str),
                ))
                by_source[source] = by_source.get(source, 0) + 1
                sp = cur_row.get("sport") or "UNK"
                by_sport[sp] = by_sport.get(sp, 0) + 1

            print(f"[backadjust] Total contaminated historical rows to restore to T-0 pre-game: {len(updates_to_apply)}")
            print(f"  By source: {by_source}")
            print(f"  By sport:  {dict(sorted(by_sport.items(), key=lambda x: -x[1]))}")

            for sample_gid, sample_new in updates_to_apply[:5]:
                orig = target_games[sample_gid]
                print(
                    f"  Sample id={sample_gid} [{orig['sport']}] {orig['away_team']}@{orig['home_team']}: "
                    f"vol ${orig.get('total_wagered_pk') or 0:,.0f} -> ${sample_new.get('total_wagered_pk') or 0:,.0f} | "
                    f"sp_cash {orig.get('cash_pk')} -> {sample_new.get('cash_pk')} | "
                    f"ml_cash {orig.get('cash_pk_ml')} -> {sample_new.get('cash_pk_ml')}"
                )

            if args.dry_run:
                print("[backadjust] Dry run complete; no DB rows modified.")
                conn.rollback()
                return

            if audit_rows:
                execute_values(
                    cur,
                    """
                    INSERT INTO temp.pikkit_pregame_backadjust_audit
                    (game_id, pk_id, sport, game_date, source, snapshot_created_at, old_values, new_values)
                    VALUES %s
                    """,
                    audit_rows,
                    page_size=500,
                )

                upd_tuples = [
                    (
                        gid,
                        nv["tickets_pk"], nv["cash_pk"],
                        nv["tickets_pk_ml"], nv["cash_pk_ml"],
                        nv["tickets_pk_t"], nv["cash_pk_t"],
                        nv["total_wagered_pk"], nv["num_bets_pk"],
                        nv["lm_spread_change_pk"], nv["lm_total_change_pk"], nv["lm_ml_change_pk"],
                        nv["close_spread_pk"], nv["close_total_pk"], nv["close_ml_pk"],
                    )
                    for gid, nv in updates_to_apply
                ]
                execute_values(
                    cur,
                    """
                    UPDATE sports.data AS d SET
                        tickets_pk = COALESCE(v.tickets_pk::int, d.tickets_pk),
                        cash_pk = COALESCE(v.cash_pk::int, d.cash_pk),
                        tickets_pk_ml = COALESCE(v.tickets_pk_ml::int, d.tickets_pk_ml),
                        cash_pk_ml = COALESCE(v.cash_pk_ml::int, d.cash_pk_ml),
                        tickets_pk_t = COALESCE(v.tickets_pk_t::int, d.tickets_pk_t),
                        cash_pk_t = COALESCE(v.cash_pk_t::int, d.cash_pk_t),
                        total_wagered_pk = COALESCE(v.total_wagered_pk::double precision, d.total_wagered_pk),
                        num_bets_pk = COALESCE(v.num_bets_pk::int, d.num_bets_pk),
                        lm_spread_change_pk = COALESCE(v.lm_spread_change_pk::double precision, d.lm_spread_change_pk),
                        lm_total_change_pk = COALESCE(v.lm_total_change_pk::double precision, d.lm_total_change_pk),
                        lm_ml_change_pk = COALESCE(v.lm_ml_change_pk::double precision, d.lm_ml_change_pk),
                        close_spread_pk = COALESCE(v.close_spread_pk::double precision, d.close_spread_pk),
                        close_total_pk = COALESCE(v.close_total_pk::double precision, d.close_total_pk),
                        close_ml_pk = COALESCE(v.close_ml_pk::double precision, d.close_ml_pk)
                    FROM (VALUES %s) AS v(
                        game_id, tickets_pk, cash_pk, tickets_pk_ml, cash_pk_ml,
                        tickets_pk_t, cash_pk_t, total_wagered_pk, num_bets_pk,
                        lm_spread_change_pk, lm_total_change_pk, lm_ml_change_pk,
                        close_spread_pk, close_total_pk, close_ml_pk
                    )
                    WHERE d.id = v.game_id::int
                    """,
                    upd_tuples,
                    page_size=500,
                )

            conn.commit()
            print(f"[backadjust] Committed {len(updates_to_apply)} historical T-0 pre-game restorations (audit saved to temp.pikkit_pregame_backadjust_audit).")
    except Exception as exc:
        conn.rollback()
        raise exc
    finally:
        conn.close()


if __name__ == "__main__":
    main()
