#!/usr/bin/env python3
"""
lightsail_delegated_worker.py

Executes delegated background duties on AWS Lightsail (`betsy`) while Mac Studio serves as
Primary PostgreSQL Publisher & Daytime Workhorse:

1. `--task live-scores` (every 3 min via cron):
   - Zero-browser, zero-VSiN helper that polls Covers / SofaScore / ESPN / MLB StatsAPI
     via `update_live_scores.py --only-started --no-agy`.
   - Writes directly to Mac Studio Primary PostgreSQL over the reverse SSH tunnel
     (`127.0.0.1:15432`) so changes replicate cleanly back to Lightsail without conflicts.
   - Records `lightsail_live_scores` heartbeat in `sports.source_feed_status`.

2. `--task overnight-backfill` (overnight via cron, e.g. 3:00 AM & 5:30 AM ET):
   - Runs missing Covers backfills, Action Network seeding, Pikkit search backfills,
     VSiN game-link backfills, tennis archival, stale splits archival, and yesterday's
     final score grading against Mac Studio Primary PostgreSQL (`127.0.0.1:15432`).
   - Records `lightsail_overnight_backfill` heartbeat in `sports.source_feed_status`.

3. `--task morning-bootstrap` (6:55 AM ET via cron):
   - Pinned strictly to `julian.kertsman@gmail.com` (`VSIN_ASSIGNED_ACCOUNT=julian`) so
     Mac Studio keeps exclusive ownership of `pickalerts@gmail.com`.
   - Temporarily starts Lightsail Playwright MCP (`playwright_linux.sh --daemon --force`,
     port 8933), runs Covers + Action Network + `bootstrap_dk_circa_tabs.py` +
     `pikkit_get_today.py` + `pikkit_backfill_search.py` + `archive_unlinked_tennis.py`
     targeting Mac Studio Primary PostgreSQL (`127.0.0.1:15432`).
   - Always shuts down the temporary browser (`playwright_linux.sh --stop`) in `finally`
     so Lightsail immediately reclaims RAM for web traffic during the day.
   - Records `morning_bootstrap_lightsail` heartbeat in `sports.source_feed_status` so
     Mac Studio skips duplicate morning bootstrapping and takes over as daytime workhorse.

Safety invariant (Zero Split-Brain):
- Never writes to Lightsail's local subscriber PostgreSQL (`localhost:5432`) unless
  intentional failover mode (`.failover_started_at`) is active.
"""

import argparse
import datetime as dt
import fcntl
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

EASTERN = ZoneInfo("America/New_York")
PRIMARY_TUNNEL_HOST = os.environ.get("MAC_PRIMARY_PG_HOST", "127.0.0.1")
PRIMARY_TUNNEL_PORT = int(os.environ.get("MAC_PRIMARY_PG_PORT", "15432"))
FAILOVER_MARKER = REPO_DIR / ".failover_started_at"


def resolve_primary_pg_target() -> tuple[str, int, str] | None:
    """
    Resolves the safe single-writer PostgreSQL target:
    1. Prefer Mac Studio Primary Publisher over reverse tunnel (127.0.0.1:15432),
       verified via `pg_publication` (`betsy_data_pub`).
    2. If tunnel is down AND `.failover_started_at` exists (intentional standalone failover),
       allow localhost:5432.
    3. Otherwise return None to strictly prevent subscriber split-brain writes.
    """
    import psycopg2

    tunnel_dsn = f"dbname='sports' user='postgres' host='{PRIMARY_TUNNEL_HOST}' port='{PRIMARY_TUNNEL_PORT}'"
    try:
        with psycopg2.connect(tunnel_dsn, connect_timeout=4) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT (NOT pg_is_in_recovery()) AND EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'betsy_data_pub');"
                )
                is_pub = bool((cur.fetchone() or [False])[0])
                if is_pub:
                    return PRIMARY_TUNNEL_HOST, PRIMARY_TUNNEL_PORT, tunnel_dsn
    except Exception as exc:
        print(f"[lightsail-worker] Primary PG tunnel {PRIMARY_TUNNEL_HOST}:{PRIMARY_TUNNEL_PORT} unreachable: {exc}")

    if FAILOVER_MARKER.is_file():
        local_dsn = "dbname='sports' user='postgres' host='127.0.0.1' port='5432'"
        try:
            with psycopg2.connect(local_dsn, connect_timeout=4) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT EXISTS (SELECT 1 FROM pg_subscription WHERE subname = 'betsy_data_sub' AND subenabled = TRUE);")
                    sub_active = bool((cur.fetchone() or [False])[0])
                    if not sub_active:
                        print("[lightsail-worker] Failover mode active (.failover_started_at); writing to local PG :5432.")
                        return "127.0.0.1", 5432, local_dsn
        except Exception as exc:
            print(f"[lightsail-worker] Local failover PG check failed: {exc}")

    print("[lightsail-worker] Skipping write task: Mac Studio primary tunnel :15432 is unavailable and failover is not active.")
    return None


def record_heartbeat(dsn: str, source_key: str) -> None:
    try:
        import psycopg2
        with psycopg2.connect(dsn, connect_timeout=4) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sports.source_feed_status (
                        source_key TEXT PRIMARY KEY,
                        last_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    INSERT INTO sports.source_feed_status (source_key, last_updated_at)
                    VALUES (%s, NOW())
                    ON CONFLICT (source_key) DO UPDATE SET last_updated_at = NOW();
                    """,
                    (source_key,),
                )
    except Exception as exc:
        print(f"[lightsail-worker] Warning recording heartbeat '{source_key}': {exc}")


def build_child_env(pg_host: str, pg_port: int, dsn: str, vsin_account: str = "julian") -> dict:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["SPORTS_DB_DSN"] = dsn
    env["POSTGRES_HOST"] = pg_host
    env["POSTGRES_PORT"] = str(pg_port)
    env["PGHOST"] = pg_host
    env["PGPORT"] = str(pg_port)
    env["VSIN_CRON_ENABLED"] = "0"
    env["RUN_ALL_CRON"] = "0"
    env["VSIN_ASSIGNED_ACCOUNT"] = vsin_account
    env["PLAYWRIGHT_PORT"] = "8933"
    env["PLAYWRIGHT_MCP_PORT"] = "8933"
    return env


def run_step(label: str, cmd: list[str], env: dict, timeout: int = 300, log_name: str | None = None, dry_run: bool = False) -> int:
    print(f"▶️ [lightsail-worker] {label}: {' '.join(cmd)}", flush=True)
    if dry_run:
        return 0
    started = time.monotonic()
    try:
        if log_name:
            log_path = REPO_DIR / log_name
            with open(log_path, "a", encoding="utf-8") as lf:
                lf.write(f"\n--- [{dt.datetime.now(EASTERN).isoformat()}] {label} ---\n")
                lf.flush()
                res = subprocess.run(cmd, cwd=str(REPO_DIR), env=env, stdout=lf, stderr=subprocess.STDOUT, timeout=timeout, check=False)
        else:
            res = subprocess.run(cmd, cwd=str(REPO_DIR), env=env, timeout=timeout, check=False)
        elapsed = time.monotonic() - started
        print(f"   ↳ Finished {label} (rc={res.returncode}, {elapsed:.1f}s)", flush=True)
        return res.returncode
    except subprocess.TimeoutExpired:
        print(f"   ⚠️ Timed out {label} after {timeout}s", flush=True)
        return 124
    except Exception as exc:
        print(f"   ⚠️ Error running {label}: {exc}", flush=True)
        return 1


def pin_julian_cookies() -> None:
    """Copies julian_cookies.{json,pkl} into active vsin_cookies.{json,pkl} on Lightsail."""
    for ext in ("json", "pkl"):
        src = REPO_DIR / f"julian_cookies.{ext}"
        dst = REPO_DIR / f"vsin_cookies.{ext}"
        if src.is_file():
            try:
                shutil.copy2(src, dst)
            except Exception as exc:
                print(f"[lightsail-worker] Warning syncing {src.name} -> {dst.name}: {exc}")


def task_live_scores(pg_host: str, pg_port: int, dsn: str, dry_run: bool = False) -> int:
    env = build_child_env(pg_host, pg_port, dsn)
    # Check quickly if there are started unfinalized games in Mac Studio Primary PG
    import psycopg2
    has_active = False
    try:
        with psycopg2.connect(dsn, connect_timeout=4) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM sports.data
                        WHERE date >= (NOW() AT TIME ZONE 'America/New_York') - INTERVAL '18 hours'
                          AND date <= (NOW() AT TIME ZONE 'America/New_York') + INTERVAL '5 minutes'
                          AND COALESCE(is_final, FALSE) = FALSE
                          AND LOWER(COALESCE(status, '')) NOT IN ('finished', 'closed', 'final', 'complete', 'postponed', 'canceled', 'cancelled')
                    );
                    """
                )
                has_active = bool((cur.fetchone() or [False])[0])
    except Exception as exc:
        print(f"[lightsail-worker] Error checking active started games: {exc}")
        return 1

    if not has_active:
        if not dry_run:
            record_heartbeat(dsn, "lightsail_live_scores")
        print("[lightsail-worker:live-scores] No active started games; heartbeat refreshed.", flush=True)
        return 0

    uls_script = REPO_DIR / "update_live_scores.py"
    cmd = [sys.executable, "-u", str(uls_script), "--only-started", "--no-agy"]
    if dry_run:
        cmd.append("--dry-run")
    rc = run_step("Live Scores (Covers/SofaScore/ESPN)", cmd, env, timeout=165, log_name="lightsail_live_scores.log", dry_run=dry_run)
    if rc == 0 and not dry_run:
        record_heartbeat(dsn, "lightsail_live_scores")
    return rc


def task_overnight_backfill(pg_host: str, pg_port: int, dsn: str, dry_run: bool = False) -> int:
    env = build_child_env(pg_host, pg_port, dsn)
    py = sys.executable
    steps = [
        ("Yesterday Final Scores & Grading", [py, "-u", str(REPO_DIR / "update_live_scores.py"), "--yesterday", "--no-agy"], 300, "lightsail_overnight_backfill.log"),
        ("Backfill Missing Covers (14d)", [py, "-u", str(REPO_DIR / "backfill_missing_covers.py"), "--days", "14"], 480, "lightsail_overnight_backfill.log"),
        ("Covers Matchups & Consensus (6d)", [py, "-u", str(REPO_DIR / "update_covers.py"), "--days", "6"], 240, "lightsail_overnight_backfill.log"),
        ("Action Network Seeding (4d)", [py, "-u", str(REPO_DIR / "update_action_network.py"), "--days", "4"], 240, "lightsail_overnight_backfill.log"),
        ("Pikkit Search Backfill", [py, "-u", str(REPO_DIR / "pikkit_backfill_search.py"), "--force"], 420, "lightsail_overnight_backfill.log"),
        ("Backfill VSiN Game Links", [py, "-u", str(REPO_DIR / "backfill_vsin_game_links.py")], 240, "lightsail_overnight_backfill.log"),
        ("Archive Unlinked Tennis", [py, "-u", str(REPO_DIR / "archive_unlinked_tennis.py")], 120, "lightsail_overnight_backfill.log"),
        ("Archive Stale Splits & Pikkit JSON", [py, "-u", str(REPO_DIR / "archive_splits.py"), "--archive-pikkit", "--days", "3", "--pikkit-days", "3"], 180, "lightsail_overnight_backfill.log"),
    ]
    failures = 0
    for label, cmd, tmo, log_n in steps:
        if not Path(cmd[2]).is_file():
            continue
        if dry_run and cmd[2].endswith(("update_covers.py", "update_action_network.py", "pikkit_backfill_search.py")):
            cmd = cmd + ["--dry-run"]
        rc = run_step(label, cmd, env, timeout=tmo, log_name=log_n, dry_run=dry_run)
        if rc != 0:
            failures += 1

    if not dry_run and failures < len(steps):
        record_heartbeat(dsn, "lightsail_overnight_backfill")
    return 0 if failures == 0 else 1


def task_morning_bootstrap(pg_host: str, pg_port: int, dsn: str, dry_run: bool = False) -> int:
    env = build_child_env(pg_host, pg_port, dsn, vsin_account="julian")
    py = sys.executable
    pw_script = REPO_DIR / "playwright_linux.sh"

    print("🌅 [lightsail-worker:morning-bootstrap] Starting morning bootstrap using julian.kertsman@gmail.com (writing to Mac Studio Primary PG)...", flush=True)
    if not dry_run:
        pin_julian_cookies()

    # 1. Seed Covers & Action Network first (no browser required)
    run_step("Morning Covers Seeding (6d)", [py, "-u", str(REPO_DIR / "update_covers.py"), "--days", "6"], env, timeout=240, log_name="lightsail_morning_bootstrap.log", dry_run=dry_run)
    run_step("Morning Action Network Seeding (4d)", [py, "-u", str(REPO_DIR / "update_action_network.py"), "--days", "4"], env, timeout=240, log_name="lightsail_morning_bootstrap.log", dry_run=dry_run)

    # 2. Launch temporary Lightsail Playwright MCP (port 8933, julian cookies), run bootstrap_dk_circa_tabs, and always stop browser afterward
    bootstrap_ok = False
    try:
        pw_rc = run_step(
            "Start Temporary Lightsail Playwright MCP (port 8933, julian)",
            ["bash", str(pw_script), "--daemon", "--force", "--browser", "chrome"],
            env,
            timeout=45,
            log_name="lightsail_morning_bootstrap.log",
            dry_run=dry_run,
        )
        if pw_rc == 0:
            bt_cmd = [py, "-u", str(REPO_DIR / "bootstrap_dk_circa_tabs.py"), "--port", "8933", "--force"]
            if dry_run:
                bt_cmd.append("--dry-run")
            bt_rc = run_step(
                "Morning DK & Circa Tab Bootstrap (julian)",
                bt_cmd,
                env,
                timeout=1500,
                log_name="lightsail_morning_bootstrap.log",
                dry_run=dry_run,
            )
            bootstrap_ok = (bt_rc == 0)
    finally:
        run_step(
            "Stop Temporary Lightsail Playwright MCP (reclaim RAM)",
            ["bash", str(pw_script), "--stop"],
            env,
            timeout=20,
            log_name="lightsail_morning_bootstrap.log",
            dry_run=dry_run,
        )

    # 3. Pikkit today + search backfill + tennis archive
    run_step("Morning Pikkit Today Import", [py, "-u", str(REPO_DIR / "pikkit_get_today.py")], env, timeout=900, log_name="lightsail_morning_bootstrap.log", dry_run=dry_run)
    run_step("Morning Pikkit Backfill Search", [py, "-u", str(REPO_DIR / "pikkit_backfill_search.py"), "--force"], env, timeout=360, log_name="lightsail_morning_bootstrap.log", dry_run=dry_run)
    run_step("Morning Archive Unlinked Tennis", [py, "-u", str(REPO_DIR / "archive_unlinked_tennis.py")], env, timeout=120, log_name="lightsail_morning_bootstrap.log", dry_run=dry_run)

    if bootstrap_ok and not dry_run:
        record_heartbeat(dsn, "morning_bootstrap_lightsail")
        print("✅ [lightsail-worker:morning-bootstrap] Completed and recorded morning_bootstrap_lightsail heartbeat.", flush=True)
        return 0
    print("⚠️ [lightsail-worker:morning-bootstrap] Finished with warnings (Mac Studio will fallback if needed).", flush=True)
    return 1


def main() -> int:
    from venv_python import is_standalone_mode
    if is_standalone_mode():
        print(
            "[lightsail-worker] Disabled in standalone mode (Azure VM runs run_all.py & live scores directly on localhost:5432). "
            "Set BETSY_REPLICA_MODE=1 to enable delegated Lightsail worker.",
            flush=True,
        )
        return 0

    parser = argparse.ArgumentParser(description="Lightsail delegated worker writing safely to Mac Studio Primary PG.")
    parser.add_argument("--task", required=True, choices=("live-scores", "overnight-backfill", "morning-bootstrap"))
    parser.add_argument("--require-et-hours", type=str, default=None, help="Optional comma-separated ET hours (0-23) for DST-proof cron gating, e.g. '3,5' or '6'.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.require_et_hours:
        allowed_hours = {int(h.strip()) for h in args.require_et_hours.split(",") if h.strip().isdigit()}
        now_et = dt.datetime.now(EASTERN)
        if allowed_hours and now_et.hour not in allowed_hours:
            return 0

    lock_path = f"/tmp/betsy_ls_{args.task.replace('-', '_')}.lock"
    lock_fd = None
    if not args.dry_run:
        try:
            lock_fd = open(lock_path, "w", encoding="utf-8")
            os.set_inheritable(lock_fd.fileno(), False)
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_fd.write(f"{os.getpid()}:{dt.datetime.now(EASTERN).isoformat()}\n")
            lock_fd.flush()
        except BlockingIOError:
            print(f"[lightsail-worker] Task '{args.task}' already running ({lock_path} held); exiting cleanly.")
            return 0

    target = resolve_primary_pg_target()
    if not target:
        return 0

    pg_host, pg_port, dsn = target
    if args.task == "live-scores":
        return task_live_scores(pg_host, pg_port, dsn, dry_run=args.dry_run)
    if args.task == "overnight-backfill":
        return task_overnight_backfill(pg_host, pg_port, dsn, dry_run=args.dry_run)
    if args.task == "morning-bootstrap":
        return task_morning_bootstrap(pg_host, pg_port, dsn, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
