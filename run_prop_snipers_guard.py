#!/usr/bin/env python3
"""
run_prop_snipers_guard.py
-------------------------
Lightweight 10-minute pre-tipoff guard ensuring ZERO qualifying #goldmine-props
or #propawinnabaego games are ever missed due to slow run_all.py cycles or stale
Pikkit prop snapshots:

1. Finds any NBA / NHL / MLB / NFL game starting in [5, 42] minutes that has not
   yet locked in BOTH `sports.goldmine_props_alerts` and `sports.propawinnabaego_alerts`.
2. Refreshes Pikkit prop markets synchronously for those exact games first.
3. Runs `check_goldmine_props.py --min-minutes 5 --within-minutes 35` and
   `check_propawinnabaego.py --min-minutes 5 --within-minutes 35` (preserving all
   existing selection criteria verbatim).
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import time
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

REPO_DIR = Path(__file__).resolve().parent
load_dotenv(REPO_DIR / ".env.local")
load_dotenv(REPO_DIR / ".env")
load_dotenv(REPO_DIR / "env.txt")

DSN = os.environ.get("SPORTS_DB_DSN", "dbname=sports user=postgres host=localhost port=5432")


def main() -> int:
    lock_fd = open("/tmp/betsy_prop_snipers_guard.lock", "w")
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("[prop-snipers-guard] Another instance is already running; skipping.")
        return 0

    conn = psycopg2.connect(DSN)
    conn.autocommit = True
    cur = conn.cursor()

    cur.execute(
        """
        SELECT d.id, UPPER(d.sport), d.away_team, d.home_team, d.date, d.pk_id
        FROM sports.data d
        WHERE UPPER(d.sport) IN ('NBA', 'NHL', 'MLB', 'NFL')
          AND (d.is_final IS NOT TRUE OR d.is_final IS NULL)
          AND d.start_time_confirmed IS TRUE
          AND d.date BETWEEN (NOW() AT TIME ZONE 'America/New_York') + INTERVAL '5 minutes'
                         AND (NOW() AT TIME ZONE 'America/New_York') + INTERVAL '42 minutes'
        ORDER BY d.date ASC
        """
    )
    upcoming = cur.fetchall()
    if not upcoming:
        conn.close()
        return 0

    cur.execute("SELECT sports_data_id FROM sports.goldmine_props_alerts WHERE alert_key LIKE 'GAME_%'")
    gm_done = {int(r[0]) for r in cur.fetchall() if r[0] is not None}
    cur.execute("SELECT sports_data_id FROM sports.propawinnabaego_alerts WHERE alert_key LIKE 'PW_GAME_%'")
    pw_done = {int(r[0]) for r in cur.fetchall() if r[0] is not None}

    need_refresh = [row for row in upcoming if not (row[0] in gm_done and row[0] in pw_done)]
    if not need_refresh:
        conn.close()
        return 0

    # Refresh Pikkit prop markets synchronously for upcoming un-alerted games
    session_id = os.environ.get("PIKKIT_SESSION_ID", "6a13c476e4196d0e9023b741")
    try:
        from pikkit_get_today import (
            enrich_db_with_event,
            fetch_event_foryou,
            load_team_translations_map,
            save_cached_response,
        )
        from pikkit_props_store import sync_pikkit_props_to_temp_picks

        translations = load_team_translations_map(cur)
        for gid, sp, aw, hm, gdt, pk_id in need_refresh:
            if not pk_id:
                continue
            print(f"[prop-snipers-guard] Pre-tipoff Pikkit prop refresh for {sp} {aw} @ {hm} (id={gid}, pk_id={pk_id})...")
            edata = fetch_event_foryou(pk_id, session_id, delay=0.5)
            if edata:
                save_cached_response(pk_id, edata, target_dir=str(REPO_DIR / "pikkit_splits"))
                enrich_db_with_event(cur, pk_id, edata, translations=translations, upsert=False)
            time.sleep(0.5)
        sync_pikkit_props_to_temp_picks(conn, days=3)
    except Exception as exc:
        print(f"[prop-snipers-guard] Pikkit pre-refresh warning: {exc}")
    finally:
        conn.close()

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    for script in ("check_goldmine_props.py", "check_propawinnabaego.py"):
        cmd = [sys.executable, "-u", str(REPO_DIR / script), "--min-minutes", "5", "--within-minutes", "35"]
        res = subprocess.run(cmd, cwd=str(REPO_DIR), env=env, check=False)
        print(f"[prop-snipers-guard] {script} exited with code {res.returncode}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
