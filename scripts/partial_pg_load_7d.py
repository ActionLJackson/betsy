#!/usr/bin/env python3
"""
scripts/partial_pg_load_7d.py
=============================
Fast, schema-drift-tolerant partial PostgreSQL loader that syncs Betsy tables in
7-day blocks (newest block first, including upcoming scheduled games) using
PostgreSQL COPY + temp-table upsert.

Supports three modes:
  - stream  (default): Copy each 7-day block directly from --source into --target.
  - dump             : Export each 7-day block to compressed .csv.gz files in --dump-dir.
  - restore          : Load previously dumped .csv.gz block files from --dump-dir into --target.

Examples:
  # Fast 28-day import in four 7-day blocks (newest first) from live cloud DB -> local Mac:
  python3 scripts/partial_pg_load_7d.py --source "$DATABASE_URL" --days 28

  # Just the most recent 7 days (plus +3 upcoming days) in seconds:
  python3 scripts/partial_pg_load_7d.py --source "$DATABASE_URL" --days 7

  # Preview windows and row counts without writing:
  python3 scripts/partial_pg_load_7d.py --source "$DATABASE_URL" --days 28 --dry-run

  # Two-step compressed chunk files:
  python3 scripts/partial_pg_load_7d.py --source "$DATABASE_URL" --mode dump --dump-dir ~/betsy_7d
  python3 scripts/partial_pg_load_7d.py --mode restore --dump-dir ~/betsy_7d
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Sequence

DEFAULT_TARGET_DSN = "dbname='sports' user='postgres' host='localhost' port='5432'"


@dataclass(frozen=True)
class TableSpec:
    name: str
    date_col: str | None
    conflict_cols: tuple[str, ...]
    serial_col: str | None = None


TABLE_SPECS: dict[str, TableSpec] = {
    "sports.data": TableSpec(
        name="sports.data",
        date_col="date",
        conflict_cols=("id",),
        serial_col="id",
    ),
    "sports.splits_features": TableSpec(
        name="sports.splits_features",
        date_col="game_date",
        conflict_cols=("game_id",),
    ),
    "sports.predictions": TableSpec(
        name="sports.predictions",
        date_col=None,  # scoped via join to sports.data(game_id)
        conflict_cols=("game_id", "model_id"),
        serial_col="id",
    ),
    "sports.health_grades_gametime": TableSpec(
        name="sports.health_grades_gametime",
        date_col="modified_at",
        conflict_cols=("sport", "season", "season_type", "week", "team"),
        serial_col="id",
    ),
    "temp.picks": TableSpec(
        name="temp.picks",
        date_col="created_at",
        conflict_cols=("mid",),
    ),
    "sports.team_translations": TableSpec(
        name="sports.team_translations",
        date_col=None,
        conflict_cols=("sport", "raw_name"),
        serial_col="id",
    ),
}

DEFAULT_TABLE_ORDER: tuple[str, ...] = (
    "sports.data",
    "sports.splits_features",
    "sports.predictions",
    "sports.health_grades_gametime",
    "temp.picks",
    "sports.team_translations",
)


def build_date_blocks(
    end_date: date,
    total_days: int = 28,
    chunk_days: int = 7,
    future_days: int = 3,
) -> list[tuple[date, date]]:
    """
    Partitions `[end_date - total_days, end_date + future_days)` into non-overlapping
    `[start_date, stop_date)` blocks ordered **newest first**.
    """
    if total_days <= 0:
        raise ValueError("total_days must be > 0")
    if chunk_days <= 0:
        raise ValueError("chunk_days must be > 0")
    if future_days < 0:
        raise ValueError("future_days must be >= 0")

    horizon_end = end_date + timedelta(days=future_days)
    floor_start = end_date - timedelta(days=total_days)

    blocks: list[tuple[date, date]] = []
    # Newest block covers [end_date - chunk_days, end_date + future_days)
    cursor_end = horizon_end
    first_start = max(floor_start, end_date - timedelta(days=chunk_days))
    blocks.append((first_start, cursor_end))
    cursor_end = first_start

    while cursor_end > floor_start:
        cursor_start = max(floor_start, cursor_end - timedelta(days=chunk_days))
        blocks.append((cursor_start, cursor_end))
        cursor_end = cursor_start

    return blocks


def _split_table_name(qualified: str) -> tuple[str, str]:
    if "." in qualified:
        schema, tbl = qualified.split(".", 1)
        return schema, tbl
    return "public", qualified


def _quote_ident(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _quote_table(qualified: str) -> str:
    schema, tbl = _split_table_name(qualified)
    return f"{_quote_ident(schema)}.{_quote_ident(tbl)}"


def _get_non_generated_columns(cur, qualified: str) -> list[str]:
    schema, tbl = _split_table_name(qualified)
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = %s
          AND table_name = %s
          AND COALESCE(is_generated, 'NEVER') = 'NEVER'
        ORDER BY ordinal_position
        """,
        (schema, tbl),
    )
    return [row[0] for row in cur.fetchall()]


def _block_where_sql(spec: TableSpec, start_d: date | None, end_d: date | None, alias: str = "") -> tuple[str, tuple]:
    prefix = f"{alias}." if alias else ""
    if start_d is None or end_d is None:
        return "TRUE", ()
    if spec.name == "sports.predictions":
        return (
            f"EXISTS (SELECT 1 FROM sports.data d WHERE d.id = {prefix}game_id AND d.date >= %s AND d.date < %s)",
            (start_d, end_d),
        )
    if spec.date_col:
        col = f"{prefix}{_quote_ident(spec.date_col)}"
        return f"{col} >= %s AND {col} < %s", (start_d, end_d)
    return "TRUE", ()


def _build_upsert_sql(spec: TableSpec, cols: Sequence[str]) -> str:
    col_list = ", ".join(_quote_ident(c) for c in cols)
    conflict_set = set(spec.conflict_cols)
    if not conflict_set.issubset(set(cols)):
        missing = sorted(conflict_set - set(cols))
        raise ValueError(f"Table {spec.name} missing conflict columns in intersection: {missing}")

    conflict_sql = ", ".join(_quote_ident(c) for c in spec.conflict_cols)
    update_cols = [c for c in cols if c not in conflict_set]
    target_tbl = _quote_table(spec.name)

    if update_cols:
        assignments = ", ".join(f"{_quote_ident(c)} = EXCLUDED.{_quote_ident(c)}" for c in update_cols)
        return (
            f"INSERT INTO {target_tbl} ({col_list}) "
            f"SELECT {col_list} FROM _stage "
            f"ON CONFLICT ({conflict_sql}) DO UPDATE SET {assignments}"
        )
    return (
        f"INSERT INTO {target_tbl} ({col_list}) "
        f"SELECT {col_list} FROM _stage "
        f"ON CONFLICT ({conflict_sql}) DO NOTHING"
    )


def _sync_serial_sequence(cur, spec: TableSpec) -> None:
    if not spec.serial_col:
        return
    tbl_quoted = _quote_table(spec.name)
    col_quoted = _quote_ident(spec.serial_col)
    cur.execute(
        f"""
        SELECT setval(
            pg_get_serial_sequence(%s, %s),
            COALESCE((SELECT MAX({col_quoted}) FROM {tbl_quoted}), 1),
            (SELECT COUNT(*) > 0 FROM {tbl_quoted})
        )
        """,
        (spec.name, spec.serial_col),
    )


def _chunk_filename(spec: TableSpec, start_d: date | None, end_d: date | None) -> str:
    slug = spec.name.replace(".", "__")
    if start_d is None or end_d is None:
        return f"{slug}__all.csv.gz"
    return f"{slug}__{start_d.isoformat()}__{end_d.isoformat()}.csv.gz"


def _copy_out_to_buffer(src_cur, spec: TableSpec, cols: Sequence[str], start_d: date | None, end_d: date | None) -> tuple[str, int]:
    where_sql, params = _block_where_sql(spec, start_d, end_d)
    select_cols = ", ".join(_quote_ident(c) for c in cols)
    tbl_quoted = _quote_table(spec.name)
    query = src_cur.mogrify(f"SELECT {select_cols} FROM {tbl_quoted} WHERE {where_sql}", params).decode("utf-8")
    buf = io.StringIO()
    src_cur.copy_expert(f"COPY ({query}) TO STDOUT WITH (FORMAT csv)", buf)
    csv_data = buf.getvalue()
    row_count = 0 if not csv_data else csv_data.count("\n")
    return csv_data, row_count


def _upsert_csv_into_target(dst_conn, spec: TableSpec, cols: Sequence[str], csv_data: str) -> int:
    if not csv_data:
        return 0
    tbl_quoted = _quote_table(spec.name)
    col_list = ", ".join(_quote_ident(c) for c in cols)
    upsert_sql = _build_upsert_sql(spec, cols)
    with dst_conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS _stage")
        cur.execute(f"CREATE TEMP TABLE _stage (LIKE {tbl_quoted} INCLUDING DEFAULTS) ON COMMIT DROP")
        cur.copy_expert(f"COPY _stage ({col_list}) FROM STDIN WITH (FORMAT csv)", io.StringIO(csv_data))
        cur.execute("SELECT COUNT(*) FROM _stage")
        staged = int((cur.fetchone() or [0])[0])
        if staged > 0:
            cur.execute(upsert_sql)
    dst_conn.commit()
    return staged


def _parse_tables(raw: str) -> list[TableSpec]:
    if not raw or raw.strip().lower() == "all":
        return [TABLE_SPECS[name] for name in DEFAULT_TABLE_ORDER]
    out: list[TableSpec] = []
    for item in raw.split(","):
        key = item.strip()
        if not key:
            continue
        if key not in TABLE_SPECS:
            valid = ", ".join(DEFAULT_TABLE_ORDER)
            raise ValueError(f"Unsupported table '{key}'. Valid choices: {valid}")
        out.append(TABLE_SPECS[key])
    return out


def _resolve_source_dsn(cli_source: str | None) -> str:
    dsn = (
        cli_source
        or os.environ.get("SOURCE_DB_DSN")
        or os.environ.get("DATABASE_URL")
        or os.environ.get("SPORTS_DB_DSN")
        or ""
    ).strip()
    if not dsn:
        raise ValueError("Missing --source DSN (or set SOURCE_DB_DSN / DATABASE_URL / SPORTS_DB_DSN).")
    return dsn


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync Betsy PostgreSQL tables in fast 7-day blocks (newest block first)."
    )
    parser.add_argument("--source", default=None, help="Source Postgres DSN/URL (env: SOURCE_DB_DSN / DATABASE_URL).")
    parser.add_argument("--target", default=DEFAULT_TARGET_DSN, help=f"Target local Postgres DSN (default: {DEFAULT_TARGET_DSN}).")
    parser.add_argument("--days", type=int, default=28, help="Total lookback days to import (default: 28).")
    parser.add_argument("--future-days", type=int, default=3, help="Days ahead of today to include in newest block (default: 3).")
    parser.add_argument("--chunk-days", type=int, default=7, help="Block size in days (default: 7).")
    parser.add_argument("--tables", default="all", help=f"Comma-separated tables or 'all' (default: all).")
    parser.add_argument("--mode", choices=("stream", "dump", "restore"), default="stream", help="Transfer mode (default: stream).")
    parser.add_argument("--dump-dir", default=None, help="Directory for .csv.gz chunk files (required for dump/restore).")
    parser.add_argument("--dry-run", action="store_true", help="Print planned 7-day blocks and row counts without writing.")
    args = parser.parse_args(argv)

    specs = _parse_tables(args.tables)
    today = datetime.now().date()
    blocks = build_date_blocks(today, total_days=args.days, chunk_days=args.chunk_days, future_days=args.future_days)

    print(f"📅 Mode={args.mode} | Blocks ({len(blocks)} x ~{args.chunk_days}d, newest first):")
    for idx, (s, e) in enumerate(blocks, 1):
        print(f"   Block {idx}: [{s.isoformat()}, {e.isoformat()})")

    if args.mode in ("dump", "restore") and not args.dump_dir:
        parser.error("--dump-dir is required for --mode dump or --mode restore")

    dump_dir = Path(args.dump_dir).expanduser() if args.dump_dir else None

    import psycopg2

    if args.mode == "restore":
        assert dump_dir is not None
        manifest_path = dump_dir / "manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Manifest not found: {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        dst_conn = psycopg2.connect(args.target)
        dst_conn.autocommit = False
        try:
            for entry in manifest.get("chunks", []):
                tname = entry["table"]
                if tname not in {s.name for s in specs}:
                    continue
                spec = TABLE_SPECS[tname]
                file_path = dump_dir / entry["file"]
                if not file_path.is_file():
                    print(f"⚠️ Skipping missing chunk {file_path}")
                    continue
                file_cols = entry["columns"]
                with dst_conn.cursor() as cur:
                    dst_cols = set(_get_non_generated_columns(cur, spec.name))
                cols = [c for c in file_cols if c in dst_cols]
                if not cols:
                    print(f"⚠️ Skipping {spec.name}: no overlapping columns with target schema.")
                    continue
                if args.dry_run:
                    print(f"   [DRY-RUN] Would restore {file_path.name} ({len(cols)} cols)")
                    continue
                csv_data = gzip.open(file_path, "rt", encoding="utf-8").read()
                if cols != file_cols:
                    import csv as _csv

                    reader = _csv.DictReader(io.StringIO(csv_data), fieldnames=file_cols)
                    out_buf = io.StringIO()
                    writer = _csv.DictWriter(out_buf, fieldnames=cols, extrasaction="ignore")
                    for row in reader:
                        writer.writerow(row)
                    csv_data = out_buf.getvalue()
                count = _upsert_csv_into_target(dst_conn, spec, cols, csv_data)
                print(f"   ✅ Restored {file_path.name}: {count:,} rows")
            if not args.dry_run:
                with dst_conn.cursor() as cur:
                    for spec in specs:
                        if spec.serial_col:
                            _sync_serial_sequence(cur, spec)
                dst_conn.commit()
        finally:
            dst_conn.close()
        print("🎉 Restore complete.")
        return 0

    src_dsn = _resolve_source_dsn(args.source)
    src_conn = psycopg2.connect(src_dsn)
    src_conn.autocommit = True
    dst_conn = None
    if args.mode == "stream" and not args.dry_run:
        dst_conn = psycopg2.connect(args.target)
        dst_conn.autocommit = False

    manifest_chunks: list[dict] = []
    if args.mode == "dump" and dump_dir is not None and not args.dry_run:
        dump_dir.mkdir(parents=True, exist_ok=True)

    try:
        for spec in specs:
            with src_conn.cursor() as s_cur:
                src_cols = _get_non_generated_columns(s_cur, spec.name)
            if not src_cols:
                print(f"⚠️ Skipping {spec.name}: not found on source.")
                continue

            if dst_conn is not None:
                with dst_conn.cursor() as d_cur:
                    dst_cols = set(_get_non_generated_columns(d_cur, spec.name))
                if not dst_cols:
                    print(f"⚠️ Skipping {spec.name}: not found on target.")
                    continue
                cols = [c for c in src_cols if c in dst_cols]
            else:
                cols = src_cols

            if not cols:
                print(f"⚠️ Skipping {spec.name}: zero overlapping columns.")
                continue

            iter_blocks: list[tuple[date | None, date | None]] = (
                blocks if (spec.date_col or spec.name == "sports.predictions") else [(None, None)]
            )

            print(f"\n📦 Table {spec.name} ({len(cols)} cols, {len(iter_blocks)} block(s)):")
            total_rows = 0
            for start_d, end_d in iter_blocks:
                label = "ALL" if start_d is None else f"{start_d.isoformat()}..{end_d.isoformat()}"
                if args.dry_run:
                    where_sql, params = _block_where_sql(spec, start_d, end_d)
                    with src_conn.cursor() as s_cur:
                        s_cur.execute(f"SELECT COUNT(*) FROM {_quote_table(spec.name)} WHERE {where_sql}", params)
                        cnt = int((s_cur.fetchone() or [0])[0])
                    total_rows += cnt
                    print(f"   [DRY-RUN] {label}: {cnt:,} rows")
                    continue

                with src_conn.cursor() as s_cur:
                    csv_data, raw_cnt = _copy_out_to_buffer(s_cur, spec, cols, start_d, end_d)

                if args.mode == "dump":
                    assert dump_dir is not None
                    fname = _chunk_filename(spec, start_d, end_d)
                    out_path = dump_dir / fname
                    with gzip.open(out_path, "wt", encoding="utf-8") as gz:
                        gz.write(csv_data)
                    manifest_chunks.append({"table": spec.name, "file": fname, "columns": list(cols), "rows": raw_cnt})
                    total_rows += raw_cnt
                    print(f"   💾 Dumped {label}: {raw_cnt:,} rows -> {out_path.name}")
                else:
                    assert dst_conn is not None
                    upserted = _upsert_csv_into_target(dst_conn, spec, cols, csv_data)
                    total_rows += upserted
                    print(f"   ✅ Loaded {label}: {upserted:,} rows")

            if dst_conn is not None and spec.serial_col and not args.dry_run:
                with dst_conn.cursor() as d_cur:
                    _sync_serial_sequence(d_cur, spec)
                dst_conn.commit()
            print(f"   Total for {spec.name}: {total_rows:,} rows")

        if args.mode == "dump" and dump_dir is not None and not args.dry_run:
            manifest_path = dump_dir / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "created_at": datetime.utcnow().isoformat() + "Z",
                        "days": args.days,
                        "chunk_days": args.chunk_days,
                        "future_days": args.future_days,
                        "chunks": manifest_chunks,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            print(f"\n📝 Wrote manifest: {manifest_path}")
    finally:
        src_conn.close()
        if dst_conn is not None:
            dst_conn.close()

    print("\n🎉 Partial 7-day block sync complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
