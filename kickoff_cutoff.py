#!/usr/bin/env python3
"""
kickoff_cutoff.py

Shared PostgreSQL SQL helpers and Python utilities for enforcing a strict
gametime (T-0) kickoff cutoff on pre-game betting splits, lines, handle, and
line movement across sports.data and sports.tennis.
"""

from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")

LIVE_OR_FINAL_STATUSES = (
    "inprogress",
    "in_progress",
    "live",
    "halftime",
    "half_time",
    "finished",
    "final",
    "closed",
    "complete",
    "completed",
    "ended",
)

PREGAME_STATUSES = (
    "",
    "open",
    "scheduled",
    "notstarted",
    "not_started",
    "pre_match",
    "upcoming",
    "created",
)


def is_kicked_off_py(
    game_dt: datetime | None,
    status: str | None = None,
    is_final: bool = False,
    now_et: datetime | None = None,
) -> bool:
    """Return True if a match has reached or passed kickoff in US/Eastern time."""
    if is_final:
        return True
    st = str(status or "").strip().lower()
    if st in LIVE_OR_FINAL_STATUSES:
        return True
    if game_dt is None:
        return False
    if now_et is None:
        now_et = datetime.now(EASTERN).replace(tzinfo=None)
    elif now_et.tzinfo is not None:
        now_et = now_et.astimezone(EASTERN).replace(tzinfo=None)
    dt_naive = game_dt.astimezone(EASTERN).replace(tzinfo=None) if game_dt.tzinfo else game_dt
    if dt_naive.time() == dtime(0, 0):
        return dt_naive.date() < now_et.date()
    return dt_naive <= now_et


def kicked_off_sql(alias: str = "target", new_date_expr: str | None = None) -> str:
    """
    PostgreSQL boolean expression that evaluates to TRUE once a game is at or
    past kickoff (T-0 Eastern Time), live in progress, or final.
    """
    prefix = f"{alias}." if alias else ""
    statuses_sql = ", ".join(f"'{s}'" for s in LIVE_OR_FINAL_STATUSES)
    clauses = [
        f"{prefix}is_final IS TRUE",
        f"LOWER(BTRIM(COALESCE({prefix}status, ''))) IN ({statuses_sql})",
        f"({prefix}date::time != '00:00:00' AND {prefix}date <= (NOW() AT TIME ZONE 'America/New_York'))",
        f"({prefix}date::date < (NOW() AT TIME ZONE 'America/New_York')::date)",
    ]
    if new_date_expr:
        clauses.append(
            f"({new_date_expr} IS NOT NULL "
            f"AND (({new_date_expr}::timestamp::time != '00:00:00' "
            f"AND {new_date_expr}::timestamp <= (NOW() AT TIME ZONE 'America/New_York')) "
            f"OR ({new_date_expr}::timestamp::date < (NOW() AT TIME ZONE 'America/New_York')::date)))"
        )
    return "(" + " OR ".join(clauses) + ")"


def freeze_split_col_sql(
    col_name: str,
    incoming_expr: str,
    alias: str = "target",
    new_date_expr: str | None = None,
    pregame_cond: str | None = None,
    archive_backfill_cond: str | None = None,
) -> str:
    """
    Build a CASE expression for updating a pre-game split/line column:
      - Before kickoff (and when pregame_cond is true, if given):
          COALESCE(incoming_expr, target.col)
      - At/after kickoff, if archive_backfill_cond is true (e.g. a verified
        pre-game snapshot file):
          COALESCE(target.col, incoming_expr)
      - Otherwise (live/post-kickoff):
          target.col (strictly frozen at T-0)
    """
    prefix = f"{alias}." if alias else ""
    col_ref = f"{prefix}{col_name}"
    ko_cond = kicked_off_sql(alias=alias, new_date_expr=new_date_expr)
    active_pregame = f"NOT {ko_cond}"
    if pregame_cond:
        active_pregame = f"({pregame_cond}) AND {active_pregame}"

    if archive_backfill_cond:
        return (
            f"CASE "
            f"WHEN {active_pregame} THEN COALESCE({incoming_expr}, {col_ref}) "
            f"WHEN {archive_backfill_cond} THEN COALESCE({col_ref}, {incoming_expr}) "
            f"ELSE {col_ref} END"
        )
    return (
        f"CASE "
        f"WHEN {active_pregame} THEN COALESCE({incoming_expr}, {col_ref}) "
        f"ELSE {col_ref} END"
    )
