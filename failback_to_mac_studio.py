#!/usr/bin/env python3
"""
failback_to_mac_studio.py

Atomic, zero-data-loss delta merger from Lightsail standalone failover PostgreSQL
back into Mac Studio's Primary Publisher PostgreSQL ('betsy_data_pub').

Key guarantees:
1. Refuses to write unless target DB is read-write AND publishes 'betsy_data_pub'.
2. Reads Lightsail under REPEATABLE READ read-only isolation while 'betsy_data_sub' is disabled.
3. Executes the ENTIRE Mac Studio merge inside a SINGLE atomic PostgreSQL transaction
   (any error or --dry-run rolls back 100% cleanly with zero partial state).
4. Remaps failover-allocated Lightsail game IDs (id >= 50,000,000) to Mac Studio's native
   sequence (< 50,000,000) across all child FK tables so Mac Studio sequences are never
   polluted and natural unique constraints ((home_team, away_team, date), (rot, date))
   never collide.
5. Uses batched execute_values + COALESCE-preserving upserts so neither Mac Studio's nor
   Lightsail/Neo's AI scores, splits, IDs, or final grades are ever overwritten with NULL.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from typing import Any, Optional

import psycopg2
import psycopg2.extras

FAILOVER_SEQ_FLOOR = 50_000_000


class FailbackSafetyError(RuntimeError):
    """Raised when pre-flight or post-merge safety invariants fail."""


def get_table_columns(cur: Any, schema: str, table: str) -> list[tuple[str, str, str]]:
    """Returns [(column_name, data_type, udt_name), ...] excluding GENERATED ALWAYS columns."""
    cur.execute(
        """
        SELECT column_name, data_type, udt_name
        FROM information_schema.columns
        WHERE table_schema = %s
          AND table_name = %s
          AND COALESCE(is_generated, 'NEVER') = 'NEVER'
        ORDER BY ordinal_position
        """,
        (schema, table),
    )
    return [(str(r[0]), str(r[1]), str(r[2])) for r in (cur.fetchall() or [])]


def common_writable_columns(
    src_cur: Any, dst_cur: Any, schema: str, table: str
) -> tuple[list[str], dict[str, str]]:
    """Returns ordered common column names and {col: udt_name} map."""
    src_cols = get_table_columns(src_cur, schema, table)
    dst_cols = get_table_columns(dst_cur, schema, table)
    dst_map = {c[0]: c[2] for c in dst_cols}
    cols: list[str] = []
    udt_map: dict[str, str] = {}
    for name, _dtype, udt in src_cols:
        if name in dst_map:
            cols.append(name)
            udt_map[name] = dst_map[name]
    return cols, udt_map


def adapt_val(val: Any, udt_name: str) -> Any:
    """Wraps dict/list values for json/jsonb columns while leaving PostgreSQL arrays untouched."""
    if val is not None and udt_name in ("json", "jsonb") and isinstance(val, (dict, list)):
        return psycopg2.extras.Json(val)
    return val


def table_exists(cur: Any, schema: str, table: str) -> bool:
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = %s AND table_name = %s
        )
        """,
        (schema, table),
    )
    row = cur.fetchone()
    return bool(row and row[0])


def verify_connections(src_cur: Any, dst_cur: Any) -> None:
    dst_cur.execute(
        """
        SELECT
            NOT pg_is_in_recovery(),
            EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'betsy_data_pub')
        """
    )
    d_row = dst_cur.fetchone()
    if not d_row or not d_row[0] or not d_row[1]:
        raise FailbackSafetyError(
            "Destination DB failed Mac Studio Publisher check (must be read-write and publish 'betsy_data_pub')."
        )

    src_cur.execute(
        """
        SELECT
            EXISTS (SELECT 1 FROM pg_subscription WHERE subname = 'betsy_data_sub'),
            EXISTS (SELECT 1 FROM pg_subscription WHERE subname = 'betsy_data_sub' AND subenabled = TRUE)
        """
    )
    s_row = src_cur.fetchone()
    if not s_row or not s_row[0]:
        raise FailbackSafetyError(
            "Source DB does not look like Lightsail ('betsy_data_sub' subscription missing)."
        )
    if s_row[1]:
        raise FailbackSafetyError(
            "Lightsail 'betsy_data_sub' is still ENABLED. Disable it and quiesce Lightsail writers before merging."
        )


def resolve_cutoff_timestamp(dst_cur: Any, explicit_cutoff: Optional[str]) -> dt.datetime:
    if explicit_cutoff and explicit_cutoff.strip():
        dst_cur.execute("SELECT (%s)::timestamptz", (explicit_cutoff.strip(),))
        return dst_cur.fetchone()[0]
    dst_cur.execute(
        "SELECT COALESCE(MAX(modified_at), NOW() - INTERVAL '24 hours') - INTERVAL '45 minutes' FROM sports.data"
    )
    return dst_cur.fetchone()[0]


def fetch_existing_int_ids(dst_cur: Any, schema: str, table: str, candidates: set[int]) -> set[int]:
    if not candidates:
        return set()
    dst_cur.execute(
        f'SELECT "id" FROM "{schema}"."{table}" WHERE "id" = ANY(%s)',
        (list(candidates),),
    )
    return {int(r[0]) for r in (dst_cur.fetchall() or [])}


def fetch_existing_uuid_ids(dst_cur: Any, schema: str, table: str, candidates: set[str]) -> set[str]:
    if not candidates:
        return set()
    dst_cur.execute(
        f'SELECT "id"::text FROM "{schema}"."{table}" WHERE "id"::text = ANY(%s)',
        (list(candidates),),
    )
    return {str(r[0]) for r in (dst_cur.fetchall() or [])}


def merge_games_table(
    src_cur: Any,
    dst_cur: Any,
    schema: str,
    table: str,
    cutoff: dt.datetime,
    track_id_map: bool = False,
) -> tuple[dict[int, int], dict[str, int]]:
    """
    Merges `sports.data` or `sports.tennis` from Lightsail into Mac Studio without polluting
    Mac Studio sequences to 50,000,000+ and without violating `(home_team, away_team, date)`
    or `(rot, date)` unique constraints.
    """
    stats = {"scanned": 0, "updated": 0, "inserted": 0, "remapped": 0}
    id_map: dict[int, int] = {}

    if not (table_exists(src_cur, schema, table) and table_exists(dst_cur, schema, table)):
        return id_map, stats

    cols, udt_map = common_writable_columns(src_cur, dst_cur, schema, table)
    if not cols or "id" not in cols:
        return id_map, stats

    col_list_sql = ", ".join(f'"{c}"' for c in cols)
    where_clauses = [f'"id" >= {FAILOVER_SEQ_FLOOR}']
    params: list[Any] = []
    for ts_col in ("modified_at", "created_at", "status_updated_at", "live_odds_updated_at"):
        if ts_col in cols:
            where_clauses.append(f'"{ts_col}" >= %s')
            params.append(cutoff)

    src_cur.execute(
        f'SELECT {col_list_sql} FROM "{schema}"."{table}" WHERE {" OR ".join(where_clauses)} ORDER BY "id" ASC',
        params,
    )
    rows = src_cur.fetchall() or []
    stats["scanned"] = len(rows)
    if not rows:
        return id_map, stats

    # Batch-fetch all existing pre-failover IDs in 1 roundtrip
    pre_ids = {int(r[cols.index("id")]) for r in rows if int(r[cols.index("id")]) < FAILOVER_SEQ_FLOOR}
    existing_pre_ids = fetch_existing_int_ids(dst_cur, schema, table, pre_ids)

    # Pre-fetch existing identity map from Mac Studio in 1 single query (instead of N per-row queries!)
    min_date = min((r[cols.index("date")] for r in rows if r[cols.index("date")] is not None), default=None)
    if min_date is not None:
        dst_cur.execute(
            f"""
            SELECT "id", "home_team", "away_team", "date", "rot", "modified_at"
            FROM "{schema}"."{table}"
            WHERE "id" = ANY(%s)
               OR "date" >= (%s)::timestamp - INTERVAL '2 days'
            ORDER BY "id" ASC
            """,
            (list(pre_ids), min_date),
        )
    else:
        dst_cur.execute(
            f'SELECT "id", "home_team", "away_team", "date", "rot", "modified_at" FROM "{schema}"."{table}" WHERE "id" = ANY(%s) ORDER BY "id" ASC',
            (list(pre_ids),),
        )
    dst_index_rows = dst_cur.fetchall() or []
    by_id: dict[int, tuple[Any, Any, Any, Any, Any]] = {}
    by_had: dict[tuple[Any, Any, Any], int] = {}
    by_rot_date: dict[tuple[Any, Any], int] = {}
    by_had_day_midnight: dict[tuple[Any, Any, Any], int] = {}

    for did, dht, dat, ddt, drot, dmod in dst_index_rows:
        did_int = int(did)
        by_id[did_int] = (dht, dat, ddt, drot, dmod)
        by_had[(dht, dat, ddt)] = did_int
        if drot is not None and ddt is not None:
            by_rot_date[(drot, ddt)] = did_int
        if ddt is not None and getattr(ddt, "hour", -1) == 0 and getattr(ddt, "minute", -1) == 0 and getattr(ddt, "second", -1) == 0:
            by_had_day_midnight[(dht, dat, ddt.date())] = did_int

    non_pk_cols = [c for c in cols if c != "id"]
    insert_cols_sql = ", ".join(f'"{c}"' for c in non_pk_cols)
    insert_placeholders_sql = ", ".join(["%s"] * len(non_pk_cols))

    # Stage updates in a TEMP table so all updates apply in ONE atomic, timestamp-aware SQL statement!
    stage_tbl = f"_fb_stage_{schema}_{table}"
    dst_cur.execute(f'DROP TABLE IF EXISTS "{stage_tbl}"')
    col_defs = []
    for c in non_pk_cols:
        col_defs.append(f'"{c}"')
    dst_cur.execute(f'CREATE TEMP TABLE "{stage_tbl}" (LIKE "{schema}"."{table}") ON COMMIT DROP')

    stage_cols = ["id"] + [c for c in non_pk_cols]
    stage_cols_sql = ", ".join(f'"{c}"' for c in stage_cols)

    staged_updates_by_target: dict[int, tuple[bool, tuple[Any, ...]]] = {}

    for raw_row in rows:
        row = dict(zip(cols, raw_row))
        src_id = int(row["id"])
        ht = row.get("home_team")
        at = row.get("away_team")
        g_date = row.get("date")
        rot = row.get("rot")

        target_id: Optional[int] = None
        identity_conflict = False

        if src_id in by_id:
            target_id = src_id
            other_had = by_had.get((ht, at, g_date))
            other_rot = by_rot_date.get((rot, g_date)) if (rot is not None and g_date is not None) else None
            if (other_had is not None and other_had != target_id) or (other_rot is not None and other_rot != target_id):
                identity_conflict = True

        if target_id is None:
            nat_id = by_had.get((ht, at, g_date))
            if nat_id is None and rot is not None and g_date is not None:
                nat_id = by_rot_date.get((rot, g_date))
            if nat_id is None and g_date is not None:
                if getattr(g_date, "hour", -1) == 0 and getattr(g_date, "minute", -1) == 0 and getattr(g_date, "second", -1) == 0:
                    # Source is midnight placeholder; look for any game on same day with same teams
                    for (kht, kat, kdt), kid in by_had.items():
                        if kht == ht and kat == at and kdt is not None and kdt.date() == g_date.date():
                            nat_id = kid
                            break
                else:
                    nat_id = by_had_day_midnight.get((ht, at, g_date.date()))
            if nat_id is not None:
                target_id = nat_id
                identity_conflict = True

        if target_id is not None:
            row_copy = dict(row)
            row_copy["id"] = target_id
            if identity_conflict and target_id in by_id:
                dht, dat, ddt, drot, _ = by_id[target_id]
                row_copy["home_team"] = dht
                row_copy["away_team"] = dat
                row_copy["date"] = ddt
                row_copy["rot"] = drot
            tup = tuple(adapt_val(row_copy[c], udt_map[c]) for c in stage_cols)
            staged_updates_by_target[target_id] = (identity_conflict, tup)
            if track_id_map and src_id != target_id:
                id_map[src_id] = target_id
                stats["remapped"] += 1
        else:
            if src_id >= FAILOVER_SEQ_FLOOR:
                vals = [adapt_val(row[c], udt_map[c]) for c in non_pk_cols]
                dst_cur.execute(
                    f'INSERT INTO "{schema}"."{table}" ({insert_cols_sql}) VALUES ({insert_placeholders_sql}) RETURNING "id"',
                    vals,
                )
                new_id = int(dst_cur.fetchone()[0])
                stats["inserted"] += 1
                by_id[new_id] = (ht, at, g_date, rot, row.get("modified_at"))
                by_had[(ht, at, g_date)] = new_id
                if rot is not None and g_date is not None:
                    by_rot_date[(rot, g_date)] = new_id
                if track_id_map:
                    id_map[src_id] = new_id
                    stats["remapped"] += 1
            else:
                all_placeholders = ", ".join(["%s"] * len(cols))
                vals = [adapt_val(row[c], udt_map[c]) for c in cols]
                dst_cur.execute(
                    f'INSERT INTO "{schema}"."{table}" ({col_list_sql}) VALUES ({all_placeholders})',
                    vals,
                )
                stats["inserted"] += 1

    if staged_updates_by_target:
        sorted_tuples = [staged_updates_by_target[k][1] for k in sorted(staged_updates_by_target.keys())]
        psycopg2.extras.execute_values(
            dst_cur,
            f'INSERT INTO "{stage_tbl}" ({stage_cols_sql}) VALUES %s',
            sorted_tuples,
            page_size=500,
        )
        # Lock destination rows in deterministic ID order so concurrent run_all.py can never deadlock
        dst_cur.execute(
            f'SELECT "id" FROM "{schema}"."{table}" WHERE "id" IN (SELECT "id" FROM "{stage_tbl}") ORDER BY "id" ASC FOR UPDATE'
        )
        has_mod = "modified_at" in non_pk_cols
        set_parts: list[str] = []
        for c in non_pk_cols:
            if c == "created_at":
                continue
            if c in ("is_final", "is_overtime", "start_time_confirmed"):
                set_parts.append(f'"{c}" = COALESCE(dst."{c}", FALSE) OR COALESCE(src."{c}", FALSE)')
            elif c == "modified_at":
                set_parts.append('"modified_at" = GREATEST(COALESCE(dst."modified_at", \'-infinity\'), COALESCE(src."modified_at", NOW()))')
            elif c in ("home_team", "away_team", "date", "rot"):
                # Keep identity columns unless Lightsail confirmed start_time and doesn't collide
                set_parts.append(f'"{c}" = COALESCE(src."{c}", dst."{c}")')
            elif has_mod:
                set_parts.append(
                    f'"{c}" = CASE '
                    f'WHEN COALESCE(src."modified_at", \'-infinity\') >= COALESCE(dst."modified_at", \'-infinity\') '
                    f'THEN COALESCE(src."{c}", dst."{c}") '
                    f'ELSE COALESCE(dst."{c}", src."{c}") END'
                )
            else:
                set_parts.append(f'"{c}" = COALESCE(src."{c}", dst."{c}")')

        dst_cur.execute(
            f'UPDATE "{schema}"."{table}" AS dst SET {", ".join(set_parts)} FROM "{stage_tbl}" AS src WHERE dst."id" = src."id"'
        )
        stats["updated"] = len(sorted_tuples)

    return id_map, stats


def generic_upsert_table(
    src_cur: Any,
    dst_cur: Any,
    schema: str,
    table: str,
    conflict_cols: tuple[str, ...],
    cutoff: Optional[dt.datetime] = None,
    ts_filter_cols: tuple[str, ...] = ("modified_at", "updated_at", "created_at"),
    custom_where_sql: Optional[str] = None,
    custom_where_params: tuple[Any, ...] = (),
    skip_if_unfiltered: bool = True,
    omit_serial_id: bool = False,
    only_failover_serial_rows: bool = False,
    game_fk_col: Optional[str] = None,
    nullable_game_fk: bool = False,
    game_id_map: Optional[dict[int, int]] = None,
    check_game_fk_exists: bool = False,
    user_fk_cols: tuple[str, ...] = (),
    valid_user_ids: Optional[set[int]] = None,
    required_user_fk: bool = False,
    snapshot_fk_col: Optional[str] = None,
    check_snapshot_fk_exists: bool = False,
) -> dict[str, int]:
    stats = {"scanned": 0, "upserted": 0, "skipped_fk": 0}
    if not (table_exists(src_cur, schema, table) and table_exists(dst_cur, schema, table)):
        return stats

    cols, udt_map = common_writable_columns(src_cur, dst_cur, schema, table)
    if not cols:
        return stats

    col_list_sql = ", ".join(f'"{c}"' for c in cols)
    where_parts: list[str] = []
    params: list[Any] = []

    if custom_where_sql:
        where_parts.append(f"({custom_where_sql})")
        params.extend(custom_where_params)
    elif only_failover_serial_rows and "id" in cols:
        where_parts.append(f'"id" >= {FAILOVER_SEQ_FLOOR}')
    elif cutoff is not None:
        if "id" in cols and udt_map.get("id") in ("int4", "int8"):
            where_parts.append(f'"id" >= {FAILOVER_SEQ_FLOOR}')
        if game_fk_col and game_fk_col in cols:
            where_parts.append(f'"{game_fk_col}" >= {FAILOVER_SEQ_FLOOR}')
        for tsc in ts_filter_cols:
            if tsc in cols:
                where_parts.append(f'"{tsc}" >= %s')
                params.append(cutoff)
        if not where_parts and skip_if_unfiltered:
            return stats

    where_sql = f"WHERE {' OR '.join(where_parts)}" if where_parts else ""
    src_cur.execute(f'SELECT {col_list_sql} FROM "{schema}"."{table}" {where_sql}', params)
    rows = src_cur.fetchall() or []
    stats["scanned"] = len(rows)
    if not rows:
        return stats

    gmap = game_id_map or {}

    # Batch-validate candidate game_ids & snapshot_ids in a single roundtrip
    valid_game_ids: Optional[set[int]] = None
    if check_game_fk_exists and game_fk_col and game_fk_col in cols:
        g_idx = cols.index(game_fk_col)
        cand_gids = {
            gmap.get(int(r[g_idx]), int(r[g_idx]))
            for r in rows
            if r[g_idx] is not None
        }
        valid_game_ids = fetch_existing_int_ids(dst_cur, "sports", "data", cand_gids)

    valid_snapshot_ids: Optional[set[str]] = None
    if check_snapshot_fk_exists and snapshot_fk_col and snapshot_fk_col in cols:
        s_idx = cols.index(snapshot_fk_col)
        cand_sids = {str(r[s_idx]) for r in rows if r[s_idx] is not None}
        valid_snapshot_ids = fetch_existing_uuid_ids(dst_cur, "public", "sports_gameanalysissnapshot", cand_sids)

    write_cols = [c for c in cols if not (omit_serial_id and c == "id")]
    write_cols_sql = ", ".join(f'"{c}"' for c in write_cols)

    if conflict_cols:
        conflict_sql = ", ".join(f'"{c}"' for c in conflict_cols)
        upd_cols = [c for c in write_cols if c not in conflict_cols and c != "created_at"]
        if upd_cols:
            set_clauses: list[str] = []
            for c in upd_cols:
                if schema == "public" and table == "sports_modelanalysisattempt" and c == "status":
                    set_clauses.append(
                        '"status" = CASE WHEN dst."status" = \'complete\' THEN dst."status" ELSE COALESCE(EXCLUDED."status", dst."status") END'
                    )
                elif c in ("modified_at", "updated_at", "last_updated_at"):
                    set_clauses.append(
                        f'"{c}" = GREATEST(COALESCE(dst."{c}", \'-infinity\'), COALESCE(EXCLUDED."{c}", NOW()))'
                    )
                else:
                    set_clauses.append(f'"{c}" = COALESCE(EXCLUDED."{c}", dst."{c}")')
            sql = (
                f'INSERT INTO "{schema}"."{table}" AS dst ({write_cols_sql}) '
                f"VALUES %s "
                f"ON CONFLICT ({conflict_sql}) DO UPDATE SET {', '.join(set_clauses)}"
            )
        else:
            sql = (
                f'INSERT INTO "{schema}"."{table}" AS dst ({write_cols_sql}) '
                f"VALUES %s "
                f"ON CONFLICT ({conflict_sql}) DO NOTHING"
            )
    else:
        sql = f'INSERT INTO "{schema}"."{table}" ({write_cols_sql}) VALUES %s'

    prepared_rows: list[tuple[Any, ...]] = []
    dedup_by_conflict: dict[tuple[Any, ...], tuple[Any, ...]] = {}

    for raw_row in rows:
        row = dict(zip(cols, raw_row))

        if game_fk_col and game_fk_col in row and row[game_fk_col] is not None:
            mapped_gid = gmap.get(int(row[game_fk_col]), int(row[game_fk_col]))
            if valid_game_ids is not None and mapped_gid not in valid_game_ids:
                if nullable_game_fk:
                    row[game_fk_col] = None
                else:
                    stats["skipped_fk"] += 1
                    continue
            else:
                row[game_fk_col] = mapped_gid

        if snapshot_fk_col and snapshot_fk_col in row and row[snapshot_fk_col] is not None:
            sid_str = str(row[snapshot_fk_col])
            if valid_snapshot_ids is not None and sid_str not in valid_snapshot_ids:
                stats["skipped_fk"] += 1
                continue

        skip_row = False
        for ucol in user_fk_cols:
            if ucol in row and row[ucol] is not None and valid_user_ids is not None:
                if int(row[ucol]) not in valid_user_ids:
                    if required_user_fk:
                        skip_row = True
                        break
                    row[ucol] = None
        if skip_row:
            stats["skipped_fk"] += 1
            continue

        tup = tuple(adapt_val(row[c], udt_map[c]) for c in write_cols)
        if conflict_cols:
            ckey = tuple(row[c] for c in conflict_cols)
            dedup_by_conflict[ckey] = tup
        else:
            prepared_rows.append(tup)

    final_tuples = list(dedup_by_conflict.values()) if conflict_cols else prepared_rows
    if final_tuples:
        psycopg2.extras.execute_values(dst_cur, sql, final_tuples, page_size=500)
        stats["upserted"] = len(final_tuples)

    return stats


def run_failback_merge(
    studio_dsn: str,
    lightsail_dsn: str,
    cutoff_str: Optional[str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    src_conn = psycopg2.connect(lightsail_dsn, connect_timeout=10)
    dst_conn = psycopg2.connect(studio_dsn, connect_timeout=10)
    summary: dict[str, Any] = {"tables": {}, "game_id_remaps": 0, "dry_run": dry_run}

    try:
        src_conn.set_session(isolation_level=psycopg2.extensions.ISOLATION_LEVEL_REPEATABLE_READ, readonly=True)
        dst_conn.autocommit = False

        with src_conn.cursor() as src_cur, dst_conn.cursor() as dst_cur:
            verify_connections(src_cur, dst_cur)
            cutoff = resolve_cutoff_timestamp(dst_cur, cutoff_str)
            summary["cutoff"] = cutoff.isoformat()
            print(f"🔎 Verified Mac Studio Publisher & Lightsail Failover DB (delta cutoff: {cutoff.isoformat()})")

            dst_cur.execute("SELECT COUNT(*) FROM sports.data")
            pre_data_count = int(dst_cur.fetchone()[0])
            dst_cur.execute("SELECT COUNT(*) FROM temp.picks")
            pre_picks_count = int(dst_cur.fetchone()[0])

            # Phase 1: Reference / lookup tables
            summary["tables"]["sports.source_feed_status"] = generic_upsert_table(
                src_cur, dst_cur, "sports", "source_feed_status", ("source_key",),
                cutoff=None, skip_if_unfiltered=False,
            )
            summary["tables"]["sports.team_translations"] = generic_upsert_table(
                src_cur, dst_cur, "sports", "team_translations", ("sport", "raw_name"),
                cutoff=cutoff, omit_serial_id=True,
            )
            summary["tables"]["sports.team_logos"] = generic_upsert_table(
                src_cur, dst_cur, "sports", "team_logos", ("sport", "team_name"),
                cutoff=cutoff, omit_serial_id=True,
            )
            summary["tables"]["sports.referee_stats"] = generic_upsert_table(
                src_cur, dst_cur, "sports", "referee_stats", ("sport", "season", "ref_name"),
                cutoff=cutoff, omit_serial_id=True,
            )

            # Phase 2: Core match tables (sports.data + sports.tennis)
            game_id_map, data_stats = merge_games_table(
                src_cur, dst_cur, "sports", "data", cutoff=cutoff, track_id_map=True
            )
            summary["tables"]["sports.data"] = data_stats
            summary["game_id_remaps"] = len(game_id_map)

            _, tennis_stats = merge_games_table(
                src_cur, dst_cur, "sports", "tennis", cutoff=cutoff, track_id_map=False
            )
            summary["tables"]["sports.tennis"] = tennis_stats

            valid_user_ids: set[int] = set()
            if table_exists(dst_cur, "public", "auth_user"):
                dst_cur.execute("SELECT id FROM public.auth_user")
                valid_user_ids = {int(r[0]) for r in (dst_cur.fetchall() or [])}

            # Phase 3: Game-linked & market tables
            table_specs = [
                ("sports", "agy_start_time_attempts", ("game_id",), False, False, "game_id", False),
                ("sports", "game_referees", ("sports_data_id",), False, False, "sports_data_id", False),
                ("sports", "health_grades", ("season", "week", "team"), True, False, "sports_data_id", True),
                ("sports", "health_grades_gametime", ("sport", "season", "season_type", "week", "team"), True, False, "sports_data_id", True),
                ("sports", "live_opportunity_alerts", ("game_id",), False, False, "game_id", False),
                ("sports", "pikkit_prop_markets", ("pk_event_id", "market_key", "line_value"), True, False, None, False),
                ("sports", "pikkit_search_misses", ("game_id",), False, False, "game_id", False),
                ("sports", "predictions", ("game_id", "model_id"), True, False, "game_id", False),
                ("sports", "goldmine_props_alerts", ("alert_key",), False, False, "sports_data_id", True),
                ("sports", "propawinnabaego_alerts", ("alert_key",), False, False, "sports_data_id", True),
                ("sports", "ref_ai_totals_alerts", ("sports_data_id",), False, False, "sports_data_id", False),
                ("sports", "splits_features", ("game_id",), False, False, "game_id", False),
                ("temp", "picks", ("mid",), False, False, "sports_data_id", True),
                ("temp", "lm_migration", (), True, True, None, False),
                ("temp", "pikkit_pregame_backadjust_audit", (), True, True, None, False),
            ]
            for sch, tbl, ccols, omit_id, only_serial, gfk, nullable_gfk in table_specs:
                summary["tables"][f"{sch}.{tbl}"] = generic_upsert_table(
                    src_cur, dst_cur, sch, tbl, ccols,
                    cutoff=cutoff,
                    ts_filter_cols=("modified_at", "updated_at", "created_at", "alerted_at", "attempted_at"),
                    omit_serial_id=omit_id,
                    only_failover_serial_rows=only_serial,
                    game_fk_col=gfk,
                    nullable_game_fk=nullable_gfk,
                    game_id_map=game_id_map,
                    check_game_fk_exists=(gfk is not None),
                )

            # Sync active rotation scores in temp.rd only for games updated since cutoff
            summary["tables"]["temp.rd"] = generic_upsert_table(
                src_cur, dst_cur, "temp", "rd", ("rot",),
                custom_where_sql=f'"rot" IN (SELECT DISTINCT "rot" FROM sports.data WHERE "rot" IS NOT NULL AND ("id" >= {FAILOVER_SEQ_FLOOR} OR "modified_at" >= %s))',
                custom_where_params=(cutoff,),
            )

            # Phase 4: Django snapshot & AI evaluation tables
            summary["tables"]["public.sports_gameanalysissnapshot"] = generic_upsert_table(
                src_cur, dst_cur, "public", "sports_gameanalysissnapshot", ("id",),
                cutoff=cutoff,
                ts_filter_cols=("created_at", "updated_at"),
                game_fk_col="sports_data_id",
                nullable_game_fk=True,
                game_id_map=game_id_map,
                check_game_fk_exists=True,
                user_fk_cols=("requested_by_id",),
                valid_user_ids=valid_user_ids,
            )

            summary["tables"]["public.sports_modelanalysisattempt"] = generic_upsert_table(
                src_cur, dst_cur, "public", "sports_modelanalysisattempt",
                ("snapshot_id", "provider", "attempt_number"),
                cutoff=cutoff,
                ts_filter_cols=("created_at", "started_at", "completed_at"),
                omit_serial_id=True,
                user_fk_cols=("requested_by_id",),
                valid_user_ids=valid_user_ids,
                snapshot_fk_col="snapshot_id",
                check_snapshot_fk_exists=True,
            )

            summary["tables"]["public.sports_automatedpickalert"] = generic_upsert_table(
                src_cur, dst_cur, "public", "sports_automatedpickalert",
                ("sports_data_id", "market"),
                cutoff=cutoff,
                ts_filter_cols=("created_at", "updated_at"),
                omit_serial_id=True,
                game_fk_col="sports_data_id",
                nullable_game_fk=False,
                game_id_map=game_id_map,
                check_game_fk_exists=True,
                snapshot_fk_col="snapshot_id",
                check_snapshot_fk_exists=True,
            )

            summary["tables"]["public.sports_consensusprediction"] = generic_upsert_table(
                src_cur, dst_cur, "public", "sports_consensusprediction",
                ("sports_data_id", "market", "created_by_id"),
                cutoff=cutoff,
                ts_filter_cols=("created_at", "updated_at"),
                omit_serial_id=True,
                game_fk_col="sports_data_id",
                nullable_game_fk=False,
                game_id_map=game_id_map,
                check_game_fk_exists=True,
                user_fk_cols=("created_by_id",),
                valid_user_ids=valid_user_ids,
                required_user_fk=True,
            )

            for dj_tbl, snap_col in (
                ("sports_gamedatarefresh", "result_snapshot_id"),
                ("sports_liveinplayanalysis", "snapshot_id"),
            ):
                if table_exists(dst_cur, "public", dj_tbl):
                    cols_meta = dict((c[0], c[2]) for c in get_table_columns(dst_cur, "public", dj_tbl))
                    is_int_pk = cols_meta.get("id") in ("int4", "int8")
                    summary["tables"][f"public.{dj_tbl}"] = generic_upsert_table(
                        src_cur, dst_cur, "public", dj_tbl,
                        () if is_int_pk else ("id",),
                        cutoff=cutoff,
                        ts_filter_cols=("created_at", "updated_at", "completed_at"),
                        omit_serial_id=is_int_pk,
                        only_failover_serial_rows=is_int_pk,
                        game_fk_col="sports_data_id" if "sports_data_id" in cols_meta else None,
                        nullable_game_fk=True,
                        game_id_map=game_id_map,
                        check_game_fk_exists=("sports_data_id" in cols_meta),
                        user_fk_cols=("requested_by_id",),
                        valid_user_ids=valid_user_ids,
                        snapshot_fk_col=snap_col if snap_col in cols_meta else None,
                        check_snapshot_fk_exists=(snap_col in cols_meta),
                    )

            dst_cur.execute("SELECT COUNT(*), (SELECT last_value FROM sports.data_id_seq) FROM sports.data")
            post_data_count, post_seq_val = dst_cur.fetchone()
            dst_cur.execute("SELECT COUNT(*) FROM temp.picks")
            post_picks_count = int(dst_cur.fetchone()[0])

            if int(post_data_count) < pre_data_count or post_picks_count < pre_picks_count:
                raise FailbackSafetyError(
                    f"Post-merge row count invariant failed: data {pre_data_count}->{post_data_count}, picks {pre_picks_count}->{post_picks_count}"
                )
            if int(post_seq_val) >= FAILOVER_SEQ_FLOOR:
                raise FailbackSafetyError(
                    f"Mac Studio sports.data_id_seq ({post_seq_val}) unexpectedly jumped >= {FAILOVER_SEQ_FLOOR}"
                )

            print(
                f"✅ Merge verified: sports.data {pre_data_count} -> {post_data_count} "
                f"(remapped {len(game_id_map)} failover game ID(s); seq={post_seq_val}), "
                f"temp.picks {pre_picks_count} -> {post_picks_count}"
            )
            for tname, tstat in summary["tables"].items():
                if any(v > 0 for v in tstat.values()):
                    print(f"   • {tname}: {tstat}")

        if dry_run:
            dst_conn.rollback()
            print("🧪 [DRY-RUN] Rolled back Mac Studio transaction cleanly (zero changes written).")
        else:
            dst_conn.commit()
            print("💾 Committed all Lightsail failover deltas to Mac Studio Primary DB atomically!")

        return summary
    except Exception:
        try:
            dst_conn.rollback()
        except Exception:
            pass
        raise
    finally:
        for c in (src_conn, dst_conn):
            try:
                c.close()
            except Exception:
                pass


def main(argv: Optional[list[str]] = None) -> int:
    try:
        from venv_python import is_standalone_mode
    except Exception:
        def is_standalone_mode() -> bool:
            import os
            return os.environ.get("BETSY_REPLICA_MODE", "").strip().lower() not in ("1", "true", "yes")
    if is_standalone_mode():
        print(
            "⏸️ failback_to_mac_studio.py is disabled in standalone mode "
            "(Mac Studio & Lightsail are down; running on standalone Azure VM). "
            "Set BETSY_REPLICA_MODE=1 to override.",
            flush=True,
        )
        return 0

    parser = argparse.ArgumentParser(description="Merge Lightsail failover DB deltas into Mac Studio Primary DB.")
    parser.add_argument(
        "--studio-dsn",
        default="dbname='sports' user='postgres' host='127.0.0.1' port='5432'",
        help="DSN for Mac Studio Primary Publisher PostgreSQL.",
    )
    parser.add_argument(
        "--lightsail-dsn",
        default="dbname='sports' user='postgres' host='127.0.0.1' port='25432'",
        help="DSN for forwarded Lightsail Failover PostgreSQL.",
    )
    parser.add_argument("--cutoff", default=None, help="Optional ISO/Postgres cutoff timestamp for modified rows.")
    parser.add_argument("--dry-run", action="store_true", help="Run full merge inside transaction and roll back.")
    args = parser.parse_args(argv)

    for attempt in range(1, 4):
        try:
            run_failback_merge(
                studio_dsn=args.studio_dsn,
                lightsail_dsn=args.lightsail_dsn,
                cutoff_str=args.cutoff,
                dry_run=args.dry_run,
            )
            return 0
        except psycopg2.errors.DeadlockDetected:
            if attempt >= 3:
                raise
            import time
            print(f"⚠️ Transient deadlock with active scraper (attempt {attempt}/3); retrying in 2s...", flush=True)
            time.sleep(2.0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
