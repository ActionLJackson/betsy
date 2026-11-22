    #!/usr/bin/env python3
    """
    kickoff_cutoff.py

    Shared PostgreSQL SQL helpers and Python utilities for Pikkit's tipoff + 15m
    post-kickoff cutoff (`T + 15 minutes`) on pre-game Pikkit betting splits,
    handle, line movement, and player prop markets.
    """

    from datetime import datetime, time as dtime, timedelta
    from zoneinfo import ZoneInfo

    EASTERN = ZoneInfo("America/New_York")
    PIKKIT_POST_KICKOFF_GRACE_MINUTES = 15

    FINAL_STATUSES = (
        "finished",
        "final",
        "closed",
        "complete",
        "completed",
        "ended",
    )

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
        grace_minutes: int = PIKKIT_POST_KICKOFF_GRACE_MINUTES,
    ) -> bool:
        """
        Return True once a match is past the post-kickoff grace window (default: 15m
        after scheduled kickoff in US/Eastern time) or already final.
        When `grace_minutes == 0`, returns True immediately at T-0 or when live.
        """
        if is_final:
            return True
        st = str(status or "").strip().lower()
        if st in FINAL_STATUSES:
            return True
        if grace_minutes <= 0 and st in LIVE_OR_FINAL_STATUSES:
            return True
        if game_dt is None:
            return st in LIVE_OR_FINAL_STATUSES
        if now_et is None:
            now_et = datetime.now(EASTERN).replace(tzinfo=None)
        elif now_et.tzinfo is not None:
            now_et = now_et.astimezone(EASTERN).replace(tzinfo=None)
        dt_naive = game_dt.astimezone(EASTERN).replace(tzinfo=None) if game_dt.tzinfo else game_dt
        if dt_naive.time() == dtime(0, 0):
            if st in LIVE_OR_FINAL_STATUSES:
                return True
            return dt_naive.date() < now_et.date()
        cutoff_dt = dt_naive + timedelta(minutes=int(grace_minutes))
        if grace_minutes <= 0:
            return cutoff_dt <= now_et
        return cutoff_dt < now_et


    def kicked_off_sql(
        alias: str = "target",
        new_date_expr: str | None = None,
        grace_minutes: int = PIKKIT_POST_KICKOFF_GRACE_MINUTES,
    ) -> str:
        """
        PostgreSQL boolean expression that evaluates to TRUE once a game is past
        `date + INTERVAL '{grace_minutes} minutes'` (default T+15m Eastern Time) or final.
        """
        prefix = f"{alias}." if alias else ""
        final_sql = ", ".join(f"'{s}'" for s in FINAL_STATUSES)
        live_or_final_sql = ", ".join(f"'{s}'" for s in LIVE_OR_FINAL_STATUSES)
        g_min = int(grace_minutes)
        grace_expr = f" + INTERVAL '{g_min} minutes'" if g_min != 0 else ""

        clauses = [
            f"{prefix}is_final IS TRUE",
            f"LOWER(BTRIM(COALESCE({prefix}status, ''))) IN ({final_sql})",
        ]
        if g_min <= 0:
            clauses.append(f"LOWER(BTRIM(COALESCE({prefix}status, ''))) IN ({live_or_final_sql})")
        else:
            clauses.append(
                f"({prefix}date::time = '00:00:00' AND LOWER(BTRIM(COALESCE({prefix}status, ''))) IN ({live_or_final_sql}))"
            )
        clauses.extend(
            [
                f"({prefix}date::time != '00:00:00' AND ({prefix}date{grace_expr}) < (NOW() AT TIME ZONE 'America/New_York'))",
                f"({prefix}date::time = '00:00:00' AND {prefix}date::date < (NOW() AT TIME ZONE 'America/New_York')::date)",
            ]
        )
        if new_date_expr:
            clauses.append(
                f"({new_date_expr} IS NOT NULL "
                f"AND (({new_date_expr}::timestamp::time != '00:00:00' "
                f"AND ({new_date_expr}::timestamp{grace_expr}) < (NOW() AT TIME ZONE 'America/New_York')) "
                f"OR ({new_date_expr}::timestamp::time = '00:00:00' "
                f"AND {new_date_expr}::timestamp::date < (NOW() AT TIME ZONE 'America/New_York')::date)))"
            )
        return "(" + " OR ".join(clauses) + ")"


    def freeze_split_col_sql(
        col_name: str,
        incoming_expr: str,
        alias: str = "target",
        new_date_expr: str | None = None,
        pregame_cond: str | None = None,
        archive_backfill_cond: str | None = None,
        grace_minutes: int = PIKKIT_POST_KICKOFF_GRACE_MINUTES,
    ) -> str:
        """
        Build a CASE expression for updating a Pikkit split/line column:
        - Up until `T + grace_minutes` (default 15m after kickoff) and when
            pregame_cond is true:
            COALESCE(incoming_expr, target.col)
        - After `T + grace_minutes`, if archive_backfill_cond is true:
            COALESCE(target.col, incoming_expr)
        - Otherwise (after T + 15m):
            target.col (frozen at tipoff number)
        """
        prefix = f"{alias}." if alias else ""
        col_ref = f"{prefix}{col_name}"
        ko_cond = kicked_off_sql(alias=alias, new_date_expr=new_date_expr, grace_minutes=grace_minutes)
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

