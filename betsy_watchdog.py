#!/usr/bin/env python3
"""
betsy_watchdog.py

Remote Health & Performance Watchdog for Betsy (Lightsail instance & local).
Monitors:
1. System headroom (RAM, Swap, CPU load, Disk).
2. PostgreSQL health (active/idle connections, long-running queries >30s).
3. Pipeline bottlenecks & late alerts:
   - Detects AI model inferences taking excessively long (e.g. Claude, Gemini).
   - Detects picks/alerts that finished AFTER kickoff/first pitch.
   - Recent pick and game volume.
4. Cron & monitor script health:
   - Examines monitor log files and journalctl for non-zero exit codes & tracebacks.
   - Verifies freshness of cron loops (pikkit_refresh, dk_circa, live_scores).
5. Web application latency:
   - Pings local Django endpoints (e.g. /admin/login/) and records latency (TTFB).
6. Slack alerting:
   - Dispatches deduplicated alerts to #betsy-knn (with 30-60 min cooldown per issue).
7. Executive report generation:
   - Stores telemetry snapshot in health_summary.json for Antigravity ("How's betsy doing?").
"""

import os
import sys
import re
import fcntl
import json
import time
import shutil
import signal
import hashlib
import argparse
import subprocess
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
SUMMARY_FILE = os.path.join(REPO_DIR, "health_summary.json")
STATE_FILE = os.path.join(REPO_DIR, "watchdog_state.json")
CRON_LOCK_FILE = "/tmp/betsy_watchdog_cron.lock"
POST_SLACK_PY = os.path.join(REPO_DIR, "post_slack.py")


def _load_dotenv_defaults():
    for fname in (".env", ".env.local", "env.txt"):
        fpath = os.path.join(REPO_DIR, fname)
        if not os.path.isfile(fpath):
            continue
        try:
            with open(fpath, "r", encoding="utf-8", errors="ignore") as fh:
                for raw_ln in fh:
                    ln = raw_ln.strip()
                    if not ln or ln.startswith("#"):
                        continue
                    if ln.startswith("export "):
                        ln = ln[7:].strip()
                    if "=" not in ln:
                        continue
                    k, v = ln.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k:
                        os.environ.setdefault(k, v)
        except Exception:
            pass


_load_dotenv_defaults()
SLACK_CHANNEL = (
    os.environ.get("BETSY_WATCHDOG_CHANNEL")
    or os.environ.get("BETSY_WATCHFROG_CHANNEL_ID")
    or "betsy-watchfrog"
)

MONITOR_LOGS = [
    "pikkit_refresh_event.log",
    "update_game_start_times.log",
    "update_dk_circa_splits.log",
    "update_dk_circa_browser.log",
    "update_covers.log",
    "update_playerprops_splits.log",
    "monitor_sbd_all.log",
    "monitor_jd.log",
    "monitor_chao.log",
    "update_sicscore_gametime.log",
    "update_live_scores.log",
    "betsy-autopull.log",
]


def cleanup_orphaned_chrome_sessions(max_age_seconds=3600, orphan_age_seconds=300, dry_run=False):
    """
    Identifies and cleanly terminates leftover or orphaned Google Chrome, Chromedriver,
    and Crashpad processes on Betsy (Linux) while protecting the active Playwright MCP
    (port 8933) browser session (--remote-debugging-pipe / /tmp/chrome-profile).

    Gracefully sends SIGTERM, waits briefly, and escalates to SIGKILL if needed.
    Runs silently without posting alerts to Slack.
    """
    if sys.platform == "darwin":
        return []

    target_comms = {
        "chrome",
        "google-chrome",
        "google-chrome-stable",
        "chromedriver",
        "chrome_crashpad",
        "chrome_crashpad_handler",
    }
    target_exes = (
        "/chrome",
        "/google-chrome",
        "/google-chrome-stable",
        "/chromedriver",
        "/chrome_crashpad_handler",
    )

    try:
        cmd = ["ps", "-eo", "pid,ppid,stat,etimes,comm,args"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if res.returncode != 0:
            return []
    except Exception as exc:
        print(f"[watchdog] Warning: failed to inspect processes for Chrome cleanup: {exc}", file=sys.stderr)
        return []

    my_pid = os.getpid()
    chrome_procs = {}

    for line in res.stdout.strip().splitlines()[1:]:
        parts = line.strip().split(None, 5)
        if len(parts) < 6:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            stat = parts[2]
            etimes = int(parts[3])
            comm = parts[4]
            args = parts[5]
        except ValueError:
            continue

        if pid == my_pid or stat.startswith("Z"):
            continue

        exe = args.split()[0] if args.split() else ""
        if comm in target_comms or any(exe.endswith(t) or exe == t.lstrip("/") for t in target_exes):
            # Exclude python, bash, or watchdog wrapper scripts
            if "betsy_watchdog" in args or comm.startswith("python") or comm in ("bash", "sh", "zsh", "grep"):
                continue
            # Protect active Playwright MCP (8933) browser session and its child workers
            if any(tok in args for tok in ("--remote-debugging-pipe", "betsy-chrome-profile", "/tmp/chrome-profile", "/tmp/chromium-profile", "/tmp/firefox-profile", "/tmp/webkit-profile", "ms-playwright")):
                continue
            if ppid == 1 and etimes >= orphan_age_seconds:
                chrome_procs[pid] = {
                    "pid": pid,
                    "ppid": ppid,
                    "etimes": etimes,
                    "comm": comm,
                    "args": args,
                }

    if not chrome_procs:
        return []

    to_terminate = set(chrome_procs.keys())
    cleaned = [chrome_procs[pid] for pid in sorted(to_terminate)]

    if dry_run:
        print(f"[watchdog] [dry-run] Would terminate {len(cleaned)} Chrome/Chromedriver process(es): {[p['pid'] for p in cleaned]}")
        return cleaned

    # 1. Send SIGTERM
    for pid in to_terminate:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except Exception as exc:
            print(f"[watchdog] Error sending SIGTERM to PID {pid}: {exc}", file=sys.stderr)

    time.sleep(1.0)

    # 2. Escalate to SIGKILL if still alive
    for pid in to_terminate:
        try:
            os.kill(pid, 0)
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        except Exception:
            pass

    clear_stale_chrome_locks("/tmp/chrome-profile")

    print(
        f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [watchdog] Cleaned up {len(cleaned)} "
        f"Chrome/Chromedriver process(es) (PIDs: {[p['pid'] for p in cleaned]}).",
        file=sys.stderr
    )
    return cleaned


def is_chrome_debugger_responsive(port=8932, timeout=5.0):
    """Check if Playwright MCP server (port 8932, 8931, or local 8933) is responsive."""
    try:
        from playwright_mcp_driver import get_configured_playwright_port, is_playwright_mcp_available

        eff_port = get_configured_playwright_port(8932)
        if is_playwright_mcp_available(port=eff_port, timeout=timeout):
            return True, f"Playwright MCP (PickAlerts, port {eff_port})"
        alt_port = 8931 if eff_port == 8932 else 8932
        if is_playwright_mcp_available(port=alt_port, timeout=timeout):
            return True, f"Playwright MCP (PickAlerts, port {alt_port})"
        if is_playwright_mcp_available(port=8933, mcp_url="http://127.0.0.1:8933/mcp", timeout=timeout):
            return True, "Playwright MCP (Betsy Local, port 8933)"
    except Exception:
        pass
    return False, None


def clear_stale_chrome_locks(profile_dir="/tmp/chrome-profile"):
    """Remove stale SingletonLock/SingletonSocket if target PID is dead."""
    lock_file = os.path.join(profile_dir, "SingletonLock")
    if os.path.islink(lock_file) or os.path.exists(lock_file):
        try:
            target = os.readlink(lock_file)
            parts = target.split("-")
            target_pid = int(parts[-1])
            os.kill(target_pid, 0)
        except (ValueError, IndexError, ProcessLookupError, PermissionError, OSError):
            for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
                p = os.path.join(profile_dir, name)
                try:
                    if os.path.islink(p) or os.path.exists(p):
                        os.unlink(p)
                except Exception:
                    pass


def _is_web_replica_browser_disabled() -> bool:
    """Returns True on web-only replica nodes (DISABLE_VSIN_BACKGROUND_CRON=1) where Mac Studio handles all Playwright scraping."""
    from venv_python import is_standalone_mode
    if is_standalone_mode():
        return False
    if str(os.environ.get("DISABLE_VSIN_BACKGROUND_CRON", "")).strip().lower() in ("1", "true", "yes"):
        return True
    for fname in (".env.local", ".env"):
        fpath = os.path.join(REPO_DIR, fname)
        if os.path.isfile(fpath):
            try:
                with open(fpath, "r", encoding="utf-8", errors="ignore") as fh:
                    for raw_ln in fh:
                        ln = raw_ln.strip()
                        if ln in ("DISABLE_VSIN_BACKGROUND_CRON=1", "DISABLE_VSIN_BACKGROUND_CRON=true"):
                            return True
            except Exception:
                pass
    return False


def _is_lightsail_morning_bootstrap_active() -> bool:
    """Returns True while Lightsail's delegated 6:55 AM morning bootstrap temporarily uses Playwright."""
    try:
        res = subprocess.run(
            ["pgrep", "-f", "lightsail_delegated_worker.py.*morning-bootstrap"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        return res.returncode == 0
    except Exception:
        return False


def check_and_restore_chrome(port=8932, auto_restore=False, dry_run=False):
    """
    Checks whether the Playwright MCP browser server is reachable on port 8932, 8931, or 8933.
    On web-only replica nodes (DISABLE_VSIN_BACKGROUND_CRON=1), skips local browser restoration
    and ensures no stray local Playwright/Firefox/Chrome processes consume RAM (unless Lightsail's
    delegated morning bootstrap with julian.kertsman@gmail.com is actively running).
    """
    if sys.platform != "darwin" and _is_web_replica_browser_disabled():
        if _is_lightsail_morning_bootstrap_active():
            return {
                "running": True,
                "intentionally_paused": True,
                "port": 8933,
                "browser": "Temporary Lightsail Morning Bootstrap Browser (julian, port 8933)",
                "local_8933_running": True,
                "restored": False,
                "error": None,
            }
        if not dry_run:
            for pat in ("playwright-mcp", "mcp-config-linux", "/ms-playwright/firefox", "/tmp/firefox-profile", "/tmp/chrome-profile"):
                subprocess.run(["pkill", "-f", pat], stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=False)
        return {
            "running": False,
            "intentionally_paused": True,
            "port": 8933,
            "browser": None,
            "local_8933_running": False,
            "restored": False,
            "error": "Disabled on web replica — Mac Studio runs daytime Playwright (Lightsail uses temporary 6:55 AM bootstrap browser)",
        }

    if sys.platform == "darwin":
        try:
            from playwright_mcp_driver import get_playwright_cluster_health
            health = get_playwright_cluster_health(timeout=2.5)
            up_ports = sorted(p for p, ok in health.items() if ok)
            down_ports = sorted(p for p, ok in health.items() if not ok)
            if up_ports:
                label = f"Metal-GPU Playwright Cluster ({len(up_ports)}/{len(health)} up: {up_ports}"
                if down_ports:
                    label += f", healing: {down_ports}"
                label += ")"
                return {
                    "running": True,
                    "port": up_ports[0],
                    "browser": label,
                    "local_8933_running": False,
                    "restored": False,
                    "error": None,
                }
        except Exception:
            pass

    responsive, browser = is_chrome_debugger_responsive(port=8932)
    if responsive:
        active_port = 8933 if "8933" in str(browser) else 8932
        return {
            "running": True,
            "port": active_port,
            "browser": browser,
            "local_8933_running": active_port == 8933,
            "restored": False,
            "error": None,
        }

    if auto_restore and not dry_run:
        try:
            from playwright_mcp_driver import ensure_local_playwright_8933, trigger_laptop_playwright_restart

            trigger_laptop_playwright_restart()
            if ensure_local_playwright_8933(restart=True):
                responsive, browser = is_chrome_debugger_responsive(port=8933)
                if responsive:
                    return {
                        "running": True,
                        "port": 8933,
                        "browser": browser or "Playwright MCP (Betsy Local, port 8933)",
                        "local_8933_running": True,
                        "restored": True,
                        "error": None,
                    }
        except Exception:
            pass

    return {
        "running": False,
        "port": 8932,
        "browser": None,
        "local_8933_running": False,
        "restored": False,
        "error": "Playwright MCP server on ports 8932/8931/8933 is not responding",
    }


def get_system_metrics():
    """Gathers CPU load averages, RAM, swap, and disk metrics."""
    metrics = {
        "load_avg": [0.0, 0.0, 0.0],
        "cpu_count": os.cpu_count() or 1,
        "ram_total_mb": 0,
        "ram_used_mb": 0,
        "ram_available_mb": 0,
        "ram_percent_used": 0.0,
        "swap_total_mb": 0,
        "swap_used_mb": 0,
        "swap_percent_used": 0.0,
        "disk_total_gb": 0.0,
        "disk_used_gb": 0.0,
        "disk_free_gb": 0.0,
        "disk_percent_used": 0.0,
    }

    # Load avg
    try:
        metrics["load_avg"] = [round(x, 2) for x in os.getloadavg()]
    except Exception:
        pass

    # Disk usage
    try:
        total, used, free = shutil.disk_usage("/")
        metrics["disk_total_gb"] = round(total / (1024 ** 3), 1)
        metrics["disk_used_gb"] = round(used / (1024 ** 3), 1)
        metrics["disk_free_gb"] = round(free / (1024 ** 3), 1)
        metrics["disk_percent_used"] = round((used / total) * 100, 1) if total else 0.0
    except Exception:
        pass

    # Memory via /proc/meminfo (Linux)
    if os.path.exists("/proc/meminfo"):
        meminfo = {}
        try:
            with open("/proc/meminfo", "r") as f:
                for line in f:
                    parts = line.split(":")
                    if len(parts) == 2:
                        key = parts[0].strip()
                        val = parts[1].strip().split()[0]
                        meminfo[key] = int(val)
            total_kb = meminfo.get("MemTotal", 0)
            avail_kb = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
            used_kb = total_kb - avail_kb
            metrics["ram_total_mb"] = round(total_kb / 1024)
            metrics["ram_used_mb"] = round(used_kb / 1024)
            metrics["ram_available_mb"] = round(avail_kb / 1024)
            metrics["ram_percent_used"] = round((used_kb / total_kb) * 100, 1) if total_kb else 0.0

            swap_total_kb = meminfo.get("SwapTotal", 0)
            swap_free_kb = meminfo.get("SwapFree", 0)
            swap_used_kb = swap_total_kb - swap_free_kb
            metrics["swap_total_mb"] = round(swap_total_kb / 1024)
            metrics["swap_used_mb"] = round(swap_used_kb / 1024)
            metrics["swap_percent_used"] = round((swap_used_kb / swap_total_kb) * 100, 1) if swap_total_kb else 0.0
        except Exception:
            pass

    return metrics


def get_postgres_metrics():
    """Queries PostgreSQL for connection activity, long queries, and model pipelines."""
    data = {
        "status": "unknown",
        "error": None,
        "total_connections": 0,
        "active_connections": 0,
        "idle_connections": 0,
        "long_running_queries": [],
        "model_stats_24h": {},
        "late_alerts_24h": [],
        "recent_picks": {"picks_2h": 0, "picks_6h": 0, "picks_24h": 0},
        "placeholder_start_times": [],
    }

    try:
        import psycopg2
        import psycopg2.extras
    except ImportError:
        data["status"] = "error"
        data["error"] = "psycopg2 not installed"
        return data

    conn = None
    try:
        conn = psycopg2.connect(
            dbname=os.getenv("POSTGRES_DB", "sports"),
            user=os.getenv("POSTGRES_USER", "postgres"),
            host=os.getenv("POSTGRES_HOST", "localhost"),
            port=int(os.getenv("POSTGRES_PORT", 5432)),
            connect_timeout=5,
        )
        cur = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        data["status"] = "ok"

        # 1. Connections & Logical Replication Subscription Health
        cur.execute("SELECT state, count(*) FROM pg_stat_activity GROUP BY state;")
        for row in cur.fetchall():
            state = row["state"] or "idle"
            count = row["count"]
            data["total_connections"] += count
            if state == "active":
                data["active_connections"] += count
            else:
                data["idle_connections"] += count

        try:
            try:
                cur.execute("""
                    SELECT s.subname, s.subenabled, st.pid,
                           st.received_lsn::text AS received_lsn,
                           st.latest_end_lsn::text AS latest_end_lsn,
                           COALESCE(ss.apply_error_count, 0) AS apply_error_count,
                           COALESCE(ss.confl_insert_exists, 0) AS confl_insert_exists
                    FROM pg_subscription s
                    LEFT JOIN pg_stat_subscription st ON st.subid = s.oid AND st.relid IS NULL
                    LEFT JOIN pg_stat_subscription_stats ss ON ss.subid = s.oid;
                """)
            except Exception:
                conn.rollback()
                cur.execute("""
                    SELECT s.subname, s.subenabled, st.pid,
                           st.received_lsn::text AS received_lsn,
                           st.latest_end_lsn::text AS latest_end_lsn,
                           COALESCE(ss.apply_error_count, 0) AS apply_error_count,
                           0 AS confl_insert_exists
                    FROM pg_subscription s
                    LEFT JOIN pg_stat_subscription st ON st.subid = s.oid AND st.relid IS NULL
                    LEFT JOIN pg_stat_subscription_stats ss ON ss.subid = s.oid;
                """)
            subs = cur.fetchall()
            data["logical_subscriptions"] = []
            for srow in subs:
                sub_pid = srow["pid"]
                sub_enabled = bool(srow["subenabled"])
                received_lsn = srow["received_lsn"]
                apply_errs = int(srow["apply_error_count"] or 0)
                healed = 0
                healed_tennis = 0
                if sub_enabled and (sub_pid is None or received_lsn is None):
                    for pub_tbl in (
                        "sports.team_translations",
                        "sports.pikkit_prop_markets",
                        "sports.pikkit_search_misses",
                        "sports.agy_start_time_attempts",
                        "sports.game_referees",
                        "sports.referee_stats",
                    ):
                        try:
                            cur.execute(f"DELETE FROM {pub_tbl} WHERE id >= 50000000;")
                            healed += cur.rowcount or 0
                        except Exception:
                            conn.rollback()
                    # 2. Auto-heal subscriber-local sports.tennis rows that collide with publisher sports.tennis
                    from venv_python import is_standalone_mode
                    if not is_standalone_mode():
                        try:
                            pub_conn = psycopg2.connect("dbname='sports' user='postgres' host='127.0.0.1' port='15432' connect_timeout=4")
                            with pub_conn.cursor() as pcur:
                                pcur.execute(
                                    "SELECT id, home_team, away_team, date FROM sports.tennis WHERE date >= CURRENT_DATE - INTERVAL '3 days' OR created_at >= NOW() - INTERVAL '3 days'"
                                )
                                for pid, ht, at, dt in pcur.fetchall():
                                    cur.execute(
                                        "DELETE FROM sports.tennis WHERE id = %s OR (home_team = %s AND away_team = %s AND date = %s)",
                                        (pid, ht, at, dt),
                                    )
                                    healed_tennis += cur.rowcount or 0
                            pub_conn.close()
                        except Exception:
                            conn.rollback()
                    if healed > 0 or healed_tennis > 0:
                        conn.commit()
                        print(
                            f"[watchdog] Auto-healed {healed} team_translations and {healed_tennis} sports.tennis subscriber conflict row(s) blocking {srow['subname']}"
                        )
                data["logical_subscriptions"].append({
                    "subname": srow["subname"],
                    "subenabled": sub_enabled,
                    "pid": sub_pid,
                    "received_lsn": received_lsn,
                    "latest_end_lsn": srow["latest_end_lsn"],
                    "apply_error_count": apply_errs,
                    "confl_insert_exists": int(srow["confl_insert_exists"] or 0),
                    "auto_healed_translations": healed,
                    "auto_healed_tennis": healed_tennis,
                })
        except Exception:
            conn.rollback()

        # 2. Long running queries (> 15s for active queries, > 60s for uncommitted idle transactions)
        cur.execute("""
            SELECT pid,
                   CASE 
                       WHEN state = 'active' THEN ROUND(EXTRACT(EPOCH FROM (now() - query_start))::numeric, 1)
                       ELSE ROUND(EXTRACT(EPOCH FROM (now() - xact_start))::numeric, 1)
                   END AS duration_sec,
                   state,
                   LEFT(REGEXP_REPLACE(query, '\\s+', ' ', 'g'), 140) AS query_snippet
            FROM pg_stat_activity
            WHERE (
                (state = 'active' AND now() - query_start > interval '15 seconds')
                OR (state = 'idle in transaction' AND now() - xact_start > interval '60 seconds')
            )
              AND query NOT ILIKE '%pg_stat_activity%'
              AND query NOT ILIKE 'START_REPLICATION%'
              AND COALESCE(backend_type, 'client backend') = 'client backend'
            ORDER BY query_start ASC
            LIMIT 5;
        """)
        for row in cur.fetchall():
            data["long_running_queries"].append({
                "pid": row["pid"],
                "duration_sec": float(row["duration_sec"] or 0),
                "state": row["state"],
                "query": row["query_snippet"],
            })

        # 3. Model Analysis Stats (past 24h, excluding disabled grok)
        cur.execute("""
            SELECT m.provider,
                   count(*) as total_attempts,
                   count(*) FILTER (WHERE m.status = 'complete') as completed_count,
                   count(*) FILTER (WHERE m.status IN ('failed', 'error')) as failed_count,
                   ROUND(AVG(EXTRACT(EPOCH FROM (m.completed_at - m.started_at)))::numeric, 1) as avg_duration_sec,
                   ROUND(MAX(EXTRACT(EPOCH FROM (m.completed_at - m.started_at)))::numeric, 1) as max_duration_sec
            FROM public.sports_modelanalysisattempt m
            WHERE m.created_at >= NOW() - INTERVAL '24 hours'
              AND m.provider != 'grok'
            GROUP BY m.provider;
        """)
        for row in cur.fetchall():
            provider = row["provider"]
            data["model_stats_24h"][provider] = {
                "total": row["total_attempts"],
                "completed": row["completed_count"],
                "failed": row["failed_count"],
                "avg_sec": float(row["avg_duration_sec"] or 0),
                "max_sec": float(row["max_duration_sec"] or 0),
            }

        # 4. Late Alerts (Completed after game kickoff in past 24h)
        cur.execute("""
            SELECT d.id as game_id,
                   d.sport,
                   d.home_team,
                   d.away_team,
                   d.date as kickoff,
                   m.provider,
                   m.status,
                   ROUND(EXTRACT(EPOCH FROM (m.completed_at - m.started_at))::numeric, 1) as duration_sec,
                   m.completed_at,
                   ROUND(EXTRACT(EPOCH FROM (m.completed_at - d.date))::numeric / 60.0, 1) as minutes_late
            FROM public.sports_modelanalysisattempt m
            JOIN public.sports_gameanalysissnapshot s ON m.snapshot_id = s.id
            JOIN sports.data d ON s.sports_data_id = d.id
            WHERE m.completed_at > d.date
              AND s.created_at < d.date
              AND m.completed_at >= NOW() - INTERVAL '24 hours'
              AND m.provider != 'grok'
            ORDER BY m.completed_at DESC
            LIMIT 10;
        """)
        for row in cur.fetchall():
            data["late_alerts_24h"].append({
                "game_id": row["game_id"],
                "sport": row["sport"],
                "home_team": row["home_team"],
                "away_team": row["away_team"],
                "kickoff": str(row["kickoff"]),
                "provider": row["provider"],
                "status": row["status"],
                "duration_sec": float(row["duration_sec"] or 0),
                "completed_at": str(row["completed_at"]),
                "minutes_late": float(row["minutes_late"] or 0),
            })

        # 5. Recent pick activity in temp.picks
        cur.execute("""
            SELECT
              count(*) FILTER (WHERE modified_at >= NOW() - INTERVAL '2 hours') as picks_2h,
              count(*) FILTER (WHERE modified_at >= NOW() - INTERVAL '6 hours') as picks_6h,
              count(*) FILTER (WHERE modified_at >= NOW() - INTERVAL '24 hours') as picks_24h
            FROM temp.picks;
        """)
        row = cur.fetchone()
        if row:
            data["recent_picks"] = {
                "picks_2h": row["picks_2h"],
                "picks_6h": row["picks_6h"],
                "picks_24h": row["picks_24h"],
            }

        # 6. Check for unconfirmed 00:00:00 placeholder start times today or tomorrow
        cur.execute("""
            SELECT id, sport, home_team, away_team, date, pk_id
            FROM sports.data
            WHERE date >= CURRENT_DATE
              AND date < CURRENT_DATE + INTERVAL '2 days'
              AND EXTRACT(HOUR FROM date) = 0 AND EXTRACT(MINUTE FROM date) = 0
              AND is_final = FALSE
              AND (start_time_confirmed = FALSE OR start_time_confirmed IS NULL)
            ORDER BY date ASC, id ASC
            LIMIT 500;
        """)
        for r in cur.fetchall():
            data["placeholder_start_times"].append({
                "id": r["id"],
                "sport": r["sport"],
                "home_team": r["home_team"],
                "away_team": r["away_team"],
                "date": str(r["date"]),
                "has_pk_id": bool((r["pk_id"] or "").strip()),
            })

    except Exception as exc:
        data["status"] = "error"
        data["error"] = str(exc)
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    return data


LOG_SQL_OR_RUNTIME_BUG_RE = re.compile(
    r"(?:"
    r'relation\s+"[^"]+"\s+does\s+not\s+exist|'
    r'column\s+"[^"]+"\s+(?:of\s+relation\s+"[^"]+"\s+)?does\s+not\s+exist|'
    r"syntax\s+error\s+at\s+or\s+near|"
    r"current\s+transaction\s+is\s+aborted|"
    r"deadlock\s+detected|"
    r"violates\s+(?:foreign\s+key|not-null)\s+constraint|"
    r"\b(?:UndefinedTable|UndefinedColumn|ProgrammingError|IntegrityError|OperationalError|DatabaseError|DataError)\b|"
    r"has\s+no\s+attribute\s+'|"
    r"cannot\s+import\s+name\s+'|"
    r"No\s+module\s+named\s+'|"
    r"got\s+an\s+unexpected\s+keyword\s+argument|"
    r"missing\s+\d+\s+required\s+positional\s+argument|"
    r"takes\s+\d+\s+positional\s+arguments?\s+but|"
    r"name\s+'[^']+'\s+is\s+not\s+defined|"
    r"referenced\s+before\s+assignment|"
    r"cannot\s+access\s+local\s+variable|"
    r"git\s+fetch\s+origin\s+\S+\s+failed|"
    r"Authentication\s+failed\s+for|terminal\s+prompts\s+disabled|could\s+not\s+read\s+Username|TF400813|"
    r"\b(?:401\s+Unauthorized|HTTP\s+Error\s+401|401\s+Client\s+Error)\b|"
    r"\b(?:invalid_auth|token_revoked|token_expired|not_authed|account_inactive|missing_scope)\b|"
    r"Invalid\s+API\s+key|Incorrect\s+API\s+key|API\s+key\s+not\s+valid|API_KEY_INVALID|"
    r"\b(?:AuthenticationError|PermissionDeniedError|DisallowedHost|ImproperlyConfigured)\b"
    r")",
    re.IGNORECASE,
)


def _normalize_log_error_signature(err_msg):
    """Normalizes per-game IDs and numbers so the same bug across multiple games deduplicates cleanly."""
    sig = re.sub(r"\b(for\s+game|game_id=|game\s+#?)\s*\d+\b", r"\1 <ID>", err_msg or "", flags=re.IGNORECASE)
    sig = re.sub(r"\[\d+/\d+\]\s*ID\s*\d+", "[N/M] ID <ID>", sig)
    return sig.strip()


TRANSIENT_NETWORK_EXC_NAMES = {
    "ConnectionRefusedError",
    "ConnectionResetError",
    "NewConnectionError",
    "MaxRetryError",
    "ProtocolError",
    "ReadTimeoutError",
    "ConnectTimeoutError",
    "SSLError",
    "ChunkedEncodingError",
}


def _is_log_bug_or_error_line(clean_line):
    """Returns True if a log/journal line represents an unhandled exception, SQL error, or code bug."""
    if not clean_line:
        return False
    lower = clean_line.lower()
    if clean_line.startswith("LINE ") or clean_line == "^":
        return False
    if "127.0.0.1" in clean_line and any(p in clean_line for p in ("8931", "8932", "9222")):
        return False
    m_exc = re.match(r"^(?:[A-Za-z0-9_.]+\.)?([A-Za-z0-9_]*(?:Error|Exception|DoesNotExist)):?\s*(.*)$", clean_line)
    if m_exc:
        if m_exc.group(1) in TRANSIENT_NETWORK_EXC_NAMES:
            return False
        return True
    if LOG_SQL_OR_RUNTIME_BUG_RE.search(clean_line):
        return True
    if ("exit code: 1" in lower or "exit code: 2" in lower) and "File " not in clean_line:
        return True
    return False


def get_cron_and_log_metrics():
    """Inspects background logs and systemd journal for exit codes and errors."""
    data = {
        "logs": {},
        "services": {},
        "cron_errors": [],
        "web_errors": [],
        "recent_errors": [],
    }

    now = time.time()
    seen_cron_sigs = set()
    seen_web_sigs = set()

    # 1. Check monitor log files
    for log_name in MONITOR_LOGS:
        path = os.path.join(REPO_DIR, log_name)
        if os.path.isfile(path):
            try:
                mtime = os.path.getmtime(path)
                size = os.path.getsize(path)
                age_min = round((now - mtime) / 60.0, 1)

                errors = []
                # Only alert on log file errors if the log was updated within the last 30 minutes
                if age_min <= 30.0:
                    with open(path, "rb") as fb:
                        fb.seek(max(0, size - 24576))
                        tail_text = fb.read().replace(b"\x00", b"").decode("utf-8", errors="ignore")
                        lines = tail_text.splitlines()[-60:]
                        for line in lines:
                            stripped = line.strip()
                            if _is_log_bug_or_error_line(stripped):
                                errors.append(stripped)

                data["logs"][log_name] = {
                    "exists": True,
                    "age_minutes": age_min,
                    "size_bytes": size,
                    "errors_found": len(errors),
                    "last_error": errors[-1] if errors else None,
                }
                if errors:
                    err_entry = f"[{log_name}] {errors[-1]}"
                    sig = _normalize_log_error_signature(err_entry)
                    if sig not in seen_cron_sigs:
                        seen_cron_sigs.add(sig)
                        data["cron_errors"].append(err_entry)
                        data["recent_errors"].append(err_entry)
            except Exception as e:
                data["logs"][log_name] = {"exists": True, "error": str(e)}
        else:
            data["logs"][log_name] = {"exists": False}

    # 2. Check systemd services (Linux) or LaunchAgents (Mac Studio Primary)
    if shutil.which("systemctl"):
        from venv_python import is_cloudflare_paused
        is_web_replica = _is_web_replica_browser_disabled()
        cf_paused = is_cloudflare_paused()
        svc_list = ["betsy-web"] if is_web_replica else ["betsy-web", "betsy-autopull", "betsy-slack-listener"]
        if not cf_paused:
            svc_list.append("betsy-tunnel")
        if not is_web_replica and os.path.isfile("/etc/systemd/system/betsy-playwright.service"):
            svc_list.insert(2, "betsy-playwright")
        if is_web_replica and os.path.isfile("/etc/systemd/system/betsy-autopull.service"):
            svc_list.insert(1, "betsy-autopull")
        for svc in svc_list:
            try:
                out = subprocess.check_output(
                    ["systemctl", "is-active", svc],
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=3
                ).strip()
                data["services"][svc] = out
            except subprocess.CalledProcessError as cpe:
                st_val = cpe.output.strip() or "failed"
                if svc == "betsy-tunnel" and st_val != "active":
                    # Check standard cloudflared systemd unit or running cloudflared process on Azure/Ubuntu VMs
                    for alt_unit in ("cloudflared", "cloudflared-tunnel"):
                        try:
                            alt_out = subprocess.check_output(
                                ["systemctl", "is-active", alt_unit],
                                stderr=subprocess.STDOUT,
                                text=True,
                                timeout=2,
                            ).strip()
                            if alt_out == "active":
                                st_val = "active"
                                break
                        except Exception:
                            pass
                    if st_val != "active":
                        try:
                            if subprocess.run(["pgrep", "-f", "cloudflared.*tunnel"], capture_output=True, timeout=2).returncode == 0:
                                st_val = "active"
                        except Exception:
                            pass
                data["services"][svc] = st_val
            except Exception:
                data["services"][svc] = "unknown"
    elif sys.platform == "darwin" and shutil.which("launchctl"):
        try:
            from venv_python import is_cloudflare_paused
            l_out = subprocess.check_output(["launchctl", "list"], text=True, timeout=3)
            la_dir = os.path.expanduser("~/Library/LaunchAgents")
            mac_labels = ["com.betsy.playwright", "com.betsy.web"]
            if not is_cloudflare_paused():
                mac_labels.append("com.betsy.db-tunnel")
            if os.path.isfile(os.path.join(la_dir, "com.betsy.slack-listener.plist")):
                mac_labels.append("com.betsy.slack-listener")
            for label in mac_labels:
                matched = [ln for ln in l_out.splitlines() if ln.endswith(f"\t{label}")]
                if matched:
                    pid_col = matched[0].split("\t")[0].strip()
                    data["services"][label] = "active" if pid_col != "-" else "loaded"
                else:
                    data["services"][label] = "inactive"
        except Exception:
            pass

    # 3. Check journalctl for betsy-web, betsy-autopull & betsy-playwright failures in last 16m
    if shutil.which("journalctl"):
        journal_targets = [
            ("betsy-web", data["web_errors"], seen_web_sigs),
            ("betsy-autopull", data["cron_errors"], seen_cron_sigs),
        ]
        if os.path.isfile("/etc/systemd/system/betsy-playwright.service"):
            journal_targets.append(("betsy-playwright", data["cron_errors"], seen_cron_sigs))
        for unit_name, target_list, seen_set in journal_targets:
            try:
                out = subprocess.check_output(
                    ["journalctl", "-u", unit_name, "--since", "16 minutes ago", "--no-pager"],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=5
                )
                for line in out.splitlines():
                    clean_line = re.sub(r'^[A-Z][a-z]{2}\s+\d+\s+\d+:\d+:\d+\s+[\w-]+\s+[\w.-]+\[\d+\]:\s*', '', line).strip()
                    if _is_log_bug_or_error_line(clean_line):
                        sig = _normalize_log_error_signature(clean_line)
                        if sig not in seen_set and len(target_list) < 5:
                            seen_set.add(sig)
                            entry = clean_line if unit_name == "betsy-web" else f"[{unit_name}] {clean_line}"
                            target_list.append(entry)
                            data["recent_errors"].append(f"[{unit_name}] {clean_line}")
            except Exception:
                pass

    return data


def get_credentials_and_env_health() -> dict:
    """
    Audits presence of required credential keys in .env / .env.local / os.environ and
    verifies .env file permissions (0600 on Linux) WITHOUT storing or logging any secret values.
    """
    present_keys: set[str] = {
        k for k, v in os.environ.items() if v and str(v).strip()
    }
    env_files_found = []
    insecure_perm_files = []

    for fname in (".env", ".env.local", "env.txt"):
        fpath = os.path.join(REPO_DIR, fname)
        if not os.path.isfile(fpath):
            continue
        env_files_found.append(fname)
        if sys.platform != "darwin":
            try:
                mode = os.stat(fpath).st_mode & 0o777
                if mode & 0o077:
                    try:
                        os.chmod(fpath, 0o600)
                        mode = os.stat(fpath).st_mode & 0o777
                    except Exception:
                        pass
                if mode & 0o077:
                    insecure_perm_files.append(f"{fname} ({oct(mode)})")
            except Exception:
                pass
        try:
            with open(fpath, "r", encoding="utf-8", errors="ignore") as fh:
                for raw_ln in fh:
                    ln = raw_ln.strip()
                    if not ln or ln.startswith("#"):
                        continue
                    if ln.startswith("export "):
                        ln = ln[7:].strip()
                    if "=" not in ln:
                        continue
                    k, raw_v = ln.split("=", 1)
                    k = k.strip()
                    v_clean = raw_v.strip().strip('"').strip("'").strip()
                    if k and len(v_clean) > 0:
                        present_keys.add(k)
        except Exception:
            pass

    if (
        shutil.which("agy")
        or os.path.isfile(os.path.expanduser("~/.local/bin/agy"))
        or os.path.isfile("/usr/local/bin/agy")
        or os.path.isfile("/home/ubuntu/.local/bin/agy")
    ):
        present_keys.add("AGY_CLI_INSTALLED")

    is_web_replica = _is_web_replica_browser_disabled()

    # Check if git origin points to Azure DevOps
    uses_azure_devops = False
    try:
        origin_url = subprocess.check_output(
            ["git", "-C", REPO_DIR, "remote", "get-url", "origin"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        ).strip().lower()
        uses_azure_devops = ("dev.azure.com" in origin_url) or ("visualstudio.com" in origin_url)
    except Exception:
        pass

    required_groups = [
        (
            "slack_token",
            ("PICKALERTS_SLACK_TOKEN", "PICKALERTS_BOT_TOKEN", "SLACK_BOT_TOKEN", "SLACK_API_TOKEN", "SLACK_API_KEY"),
            "critical",
            "Slack Bot Token (PICKALERTS_SLACK_TOKEN / SLACK_BOT_TOKEN)",
        ),
        (
            "django_secret_key",
            ("DJANGO_SECRET_KEY",),
            "warning",
            "DJANGO_SECRET_KEY (prevents fallback dev secret key)",
        ),
    ]
    if uses_azure_devops:
        required_groups.append(
            (
                "azure_devops_pat",
                ("AZURE_DEVOPS_PAT",),
                "critical",
                "AZURE_DEVOPS_PAT (required for Azure DevOps HTTPS git fetch/autopull)",
            )
        )
    if not is_web_replica:
        # OpenAI calls use Codex CLI exclusively; OPENAI_API_KEY is not required.
        required_groups.extend([
            (
                "pikkit_session_id",
                ("PIKKIT_SESSION_ID",),
                "warning",
                "PIKKIT_SESSION_ID (required for Pikkit splits ingestion)",
            ),
            (
                "gemini_api_key",
                ("GEMINI_API_KEY", "GEMINI_API_KEY2", "GOOGLE_API_KEY", "AGY_CLI_INSTALLED"),
                "warning",
                "GEMINI_API_KEY / GOOGLE_API_KEY (or Antigravity CLI `agy`)",
            ),
            (
                "sharpapi_key",
                ("SHARP_API_KEY", "SHARPAPI_API_KEY", "SHARPAPI_KEY"),
                "warning",
                "SHARP_API_KEY",
            ),
        ])

    missing = []
    satisfied = []
    for group_id, candidates, severity, label in required_groups:
        if any(c in present_keys for c in candidates):
            satisfied.append(group_id)
        else:
            missing.append({
                "id": group_id,
                "severity": severity,
                "label": label,
                "accepted_vars": list(candidates),
            })

    return {
        "env_files_found": env_files_found,
        "insecure_perm_files": insecure_perm_files,
        "uses_azure_devops_origin": uses_azure_devops,
        "is_web_replica": is_web_replica,
        "satisfied_groups": satisfied,
        "missing_credentials": missing,
        "ok": bool(env_files_found) and not missing and not insecure_perm_files,
    }


def get_endpoint_metrics():
    """Pings local Django endpoints on port 8001 and records TTFB latency."""
    endpoints = [
        {"name": "admin_login", "url": "http://127.0.0.1:8001/admin/login/", "expected_statuses": (200,)},
        {"name": "root_redirect", "url": "http://127.0.0.1:8001/", "expected_statuses": (200, 301, 302)},
    ]
    results = {}

    for ep in endpoints:
        start = time.perf_counter()
        try:
            req = urllib.request.Request(ep["url"], headers={"User-Agent": "betsy-watchdog/1.0"})
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, req, fp, code, msg, headers, newurl):
                    return None

            opener = urllib.request.build_opener(NoRedirect)
            with opener.open(req, timeout=4) as resp:
                elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
                status = resp.getcode()
                results[ep["name"]] = {
                    "url": ep["url"],
                    "status_code": status,
                    "latency_ms": elapsed_ms,
                    "ok": status in ep["expected_statuses"],
                }
        except urllib.error.HTTPError as he:
            elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
            results[ep["name"]] = {
                "url": ep["url"],
                "status_code": he.code,
                "latency_ms": elapsed_ms,
                "ok": he.code in ep["expected_statuses"],
            }
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
            results[ep["name"]] = {
                "url": ep["url"],
                "status_code": 0,
                "latency_ms": elapsed_ms,
                "ok": False,
                "error": str(exc),
            }

    return results


def get_process_and_cluster_health(pg):
    """
    Attentive cluster & process loop detector:
    1. Detects duplicate or orphaned (`PPID=1`) monitor processes (`monitor_jd.py`,
       `monitor_vsin_blogs.py`, `monitor_chao.py`, `run_all.py`).
    2. Detects sparse `\x00` corruption in `monitor_jd.log` (concurrent writer sign).
    3. On Lightsail: detects split-brain (`DISABLE_VSIN_BACKGROUND_CRON=1` set while
       `run_all.py` is running, or `.failover_started_at` present while `:15432` is up).
    4. Checks delegated Lightsail heartbeats (`lightsail_live_scores`, `morning_bootstrap_lightsail`,
       `lightsail_overnight_backfill`) in `sports.source_feed_status`.
    """
    from venv_python import is_standalone_mode
    standalone = is_standalone_mode()
    info = {
        "host_role": (
            "standalone_primary"
            if standalone
            else (
                "mac_studio_primary"
                if sys.platform == "darwin"
                else ("lightsail_web_replica" if _is_web_replica_browser_disabled() else "linux_standalone_primary")
            )
        ),
        "duplicate_processes": {},
        "orphaned_monitors": [],
        "split_brain_detected": False,
        "unfinished_failback": False,
        "tunnel_15432_reachable": None,
        "delegated_heartbeats": {},
        "anomalies": [],
    }

    watched_scripts = ("monitor_jd.py", "monitor_vsin_blogs.py", "monitor_chao.py", "run_all.py")
    try:
        ps_out = subprocess.check_output(["ps", "-eo", "pid,ppid,command"], text=True, timeout=5)
        counts = {s: [] for s in watched_scripts}
        for ln in ps_out.splitlines()[1:]:
            parts = ln.strip().split(None, 2)
            if len(parts) < 3:
                continue
            try:
                pid, ppid = int(parts[0]), int(parts[1])
            except ValueError:
                continue
            cmdline = parts[2]
            if pid == os.getpid() or "betsy_watchdog" in cmdline:
                continue
            argv_head = cmdline.split()[:5]
            exe0 = os.path.basename(argv_head[0]).lower() if argv_head else ""
            if not exe0.startswith("python"):
                continue
            head_joined = " ".join(argv_head)
            for s in watched_scripts:
                if s in head_joined:
                    counts[s].append({"pid": pid, "ppid": ppid})
        for s, plist in counts.items():
            if len(plist) > 1:
                info["duplicate_processes"][s] = plist
                info["anomalies"].append(f"duplicate:{s}:{len(plist)}")
            if s in ("monitor_jd.py", "monitor_vsin_blogs.py", "monitor_chao.py"):
                for p in plist:
                    if p["ppid"] == 1:
                        info["orphaned_monitors"].append({"script": s, "pid": p["pid"]})
        if len(info["orphaned_monitors"]) >= 1 and any(o["script"] == "monitor_jd.py" for o in info["orphaned_monitors"]):
            # Note: monitor_jd started directly with start_new_session has ppid=1 only when orphaned from monitor_vsin_blogs
            if len(counts.get("monitor_jd.py", [])) > 1:
                info["anomalies"].append("orphaned_monitor_jd_loop")

        # Lightsail split-brain check: DISABLE_VSIN_BACKGROUND_CRON=1 set while run_all.py is running
        if not standalone and sys.platform != "darwin" and _is_web_replica_browser_disabled():
            if counts.get("run_all.py"):
                info["split_brain_detected"] = True
                info["anomalies"].append("lightsail_split_brain_run_all_active")
    except Exception:
        pass

    # Check monitor_jd.log for sparse null-byte corruption (concurrent writers)
    jd_log_path = os.path.join(REPO_DIR, "monitor_jd.log")
    if os.path.isfile(jd_log_path):
        try:
            age_min = (time.time() - os.path.getmtime(jd_log_path)) / 60.0
            if age_min <= 45.0:
                with open(jd_log_path, "rb") as fb:
                    sample = fb.read(65536)
                if b"\x00\x00\x00\x00" in sample:
                    info["anomalies"].append("monitor_jd_log_sparse_corruption")
        except Exception:
            pass

    # On Lightsail replica only: check reverse tunnel :15432 and unfinished failback (.failover_started_at)
    if not standalone and sys.platform != "darwin":
        import socket
        tunnel_ok = False
        try:
            with socket.create_connection(("127.0.0.1", 15432), timeout=2.0):
                tunnel_ok = True
        except Exception:
            tunnel_ok = False
        info["tunnel_15432_reachable"] = tunnel_ok
        failover_file = os.path.join(REPO_DIR, ".failover_started_at")
        if os.path.isfile(failover_file) and tunnel_ok:
            info["unfinished_failback"] = True
            info["anomalies"].append("unfinished_failback_to_mac_studio")

    # Query delegated heartbeats from sports.source_feed_status (only relevant in Mac Studio + Lightsail cluster)
    if (not standalone) and pg.get("status") == "ok":
        try:
            import psycopg2
            conn = psycopg2.connect(
                dbname=os.getenv("POSTGRES_DB", "sports"),
                user=os.getenv("POSTGRES_USER", "postgres"),
                host=os.getenv("POSTGRES_HOST", "localhost"),
                port=int(os.getenv("POSTGRES_PORT", 5432)),
                connect_timeout=4,
            )
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT source_key, last_updated_at, ROUND(EXTRACT(EPOCH FROM (NOW() - last_updated_at))::numeric / 60.0, 1)
                    FROM sports.source_feed_status
                    WHERE source_key IN ('lightsail_live_scores', 'morning_bootstrap_lightsail', 'lightsail_overnight_backfill')
                    """
                )
                for sk, ts, age_m in cur.fetchall():
                    info["delegated_heartbeats"][sk] = {
                        "last_updated_at": ts.isoformat() if ts else None,
                        "age_minutes": float(age_m) if age_m is not None else None,
                    }
            conn.close()
        except Exception:
            pass

    return info


def evaluate_warnings(system, pg, cron_logs, endpoints, chrome_status=None, cluster_health=None, credentials_health=None):
    """Evaluates all metrics and identifies actionable warnings."""
    warnings = []

    # 0. Credentials & .env hygiene warnings
    if credentials_health:
        if not credentials_health.get("env_files_found"):
            warnings.append({
                "key": "cred:missing_dotenv",
                "level": "critical",
                "category": "credentials",
                "message": "CRITICAL: No .env or .env.local file found in repository root — required credentials are missing.",
            })
        for perm_f in credentials_health.get("insecure_perm_files") or []:
            warnings.append({
                "key": f"cred:insecure_perms:{perm_f.split()[0]}",
                "level": "warning",
                "category": "credentials",
                "message": f"⚠️ CREDENTIAL HYGIENE: {perm_f} is group/world-readable (run `chmod 600` on .env files).",
            })
        for miss in credentials_health.get("missing_credentials") or []:
            warnings.append({
                "key": f"cred:missing:{miss['id']}",
                "level": miss.get("severity", "warning"),
                "category": "credentials",
                "message": f"{'CRITICAL' if miss.get('severity') == 'critical' else 'WARNING'}: Missing credential `{miss['label']}` in .env / environment.",
            })

    # 1. System warnings
    if system["ram_percent_used"] >= 92.0:
        warnings.append({
            "key": "sys:ram_critical",
            "level": "critical",
            "category": "system",
            "message": f"CRITICAL: High RAM usage ({system['ram_percent_used']}% used, {system['ram_available_mb']} MB available).",
        })
    elif system["ram_percent_used"] >= 85.0:
        warnings.append({
            "key": "sys:ram_high",
            "level": "warning",
            "category": "system",
            "message": f"WARNING: Elevated RAM usage ({system['ram_percent_used']}% used, {system['ram_available_mb']} MB available).",
        })

    if system["disk_percent_used"] >= 88.0:
        warnings.append({
            "key": "sys:disk_high",
            "level": "warning",
            "category": "system",
            "message": f"WARNING: Low disk space on root volume ({system['disk_percent_used']}% used, {system['disk_free_gb']} GB free).",
        })

    # 2. Database warnings
    if pg["status"] != "ok":
        warnings.append({
            "key": "db:down",
            "level": "critical",
            "category": "database",
            "message": f"CRITICAL: PostgreSQL connection failed: {pg.get('error')}",
        })
    else:
        for lq in pg.get("long_running_queries", []):
            if lq.get("state") == "active":
                warnings.append({
                    "key": f"db:active_query:{lq['pid']}",
                    "level": "warning",
                    "category": "database",
                    "message": f"⚠️ ACTIVE SLOW QUERY ({lq['duration_sec']}s, PID {lq['pid']}): `{lq['query']}`",
                })
            else:
                warnings.append({
                    "key": f"db:idle_tx:{lq['pid']}",
                    "level": "warning",
                    "category": "database",
                    "message": f"⚠️ UNCOMMITTED TRANSACTION OPEN {lq['duration_sec']}s (PID {lq['pid']}). Last statement: `{lq['query']}`",
                })

    # 3. Late alert warnings (Grouped to prevent Slack spam: only alert when >=3 alerts >10m late in last 24h)
    severe_late = [la for la in pg.get("late_alerts_24h", []) if float(la.get("minutes_late") or 0) >= 10.0]
    if len(severe_late) >= 3:
        sample = severe_late[0]
        warnings.append({
            "key": f"pipeline:late_alerts_burst:{datetime.now(timezone.utc).strftime('%Y-%m-%d')}",
            "level": "warning",
            "category": "pipeline",
            "message": (
                f"🚨 LATE ALERTS BURST: {len(severe_late)} AI evaluations finished >=10m after kickoff in past 24h "
                f"(latest: {sample['provider'].upper()} {sample['sport']} {sample['away_team']} @ {sample['home_team']}, {sample['minutes_late']}m late)."
            ),
        })

    # 4. Slow model warning
    for provider, stats in pg.get("model_stats_24h", {}).items():
        if stats["avg_sec"] > 240.0:
            warnings.append({
                "key": f"pipeline:slow_model:{provider}",
                "level": "warning",
                "category": "pipeline",
                "message": f"⚠️ BOTTLENECK: Model '{provider}' averaging {stats['avg_sec']}s per inference over past 24h.",
            })

    # 5. Cron & service warnings
    for svc, status in cron_logs.get("services", {}).items():
        if status != "active":
            warnings.append({
                "key": f"svc:inactive:{svc}",
                "level": "critical",
                "category": "services",
                "message": f"CRITICAL: Service '{svc}' is not active (state: {status}).",
            })

    for err in cron_logs.get("cron_errors", [])[:3]:
        norm_err = _normalize_log_error_signature(err)
        err_hash = hashlib.md5(norm_err.encode("utf-8")).hexdigest()[:10]
        warnings.append({
            "key": f"cron:error:{err_hash}",
            "level": "warning",
            "category": "cron",
            "message": f"CRON ERROR: {err}",
        })

    # (Note: Web server errors, web endpoint latency, SQL latency, and morning Slack reports
    # are now monitored independently by betsy_web_watchdog.py.)

    # 7. Chrome remote debugger warnings
    if chrome_status:
        if chrome_status.get("intentionally_paused"):
            pass
        elif not chrome_status.get("running"):
            warnings.append({
                "key": "chrome:debugger_down",
                "level": "critical",
                "category": "chrome",
                "message": f"CRITICAL: Chrome remote debugging session on port {chrome_status.get('port', 9222)} is DOWN and failed to restore ({chrome_status.get('error')}).",
            })
        elif chrome_status.get("restored"):
            warnings.append({
                "key": "chrome:restored",
                "level": "warning",
                "category": "chrome",
                "message": f"⚠️ RECOVERED: Chrome remote debugging session on port {chrome_status.get('port', 9222)} crashed or shut down; automatically restored via 'source open_chrome_linux.sh'.",
            })

    # 8. Logical replication health + Cluster split-brain/duplicate checks + Unconfirmed 00:00:00 placeholder start times
    logical_subs = pg.get("logical_subscriptions") or []
    is_logical_subscriber = len(logical_subs) > 0
    for lsub in logical_subs:
        if not lsub.get("subenabled"):
            warnings.append({
                "key": f"pg:logical_sub_disabled:{lsub.get('subname')}",
                "level": "critical",
                "category": "database",
                "message": f"CRITICAL: PostgreSQL logical replication subscription '{lsub.get('subname')}' is DISABLED (possible unfinished failback or split-brain).",
            })
        elif lsub.get("pid") is None or lsub.get("received_lsn") is None:
            errs = lsub.get("apply_error_count") or 0
            warnings.append({
                "key": f"pg:logical_sub_down:{lsub.get('subname')}",
                "level": "critical",
                "category": "database",
                "message": f"CRITICAL: PostgreSQL logical replication subscription '{lsub.get('subname')}' apply worker is stalled/flapping (pid={lsub.get('pid')}, received_lsn={lsub.get('received_lsn')}, apply_errors={errs}).",
            })

    if cluster_health:
        for script_name, plist in (cluster_health.get("duplicate_processes") or {}).items():
            warnings.append({
                "key": f"proc:duplicate:{script_name}",
                "level": "critical" if script_name in ("monitor_jd.py", "run_all.py") else "warning",
                "category": "cron",
                "message": f"🚨 DUPLICATE PROCESS LOOP: {len(plist)} concurrent `{script_name}` instances running ({[p['pid'] for p in plist]}).",
            })
        if cluster_health.get("split_brain_detected"):
            warnings.append({
                "key": "cluster:lightsail_split_brain",
                "level": "critical",
                "category": "services",
                "message": "🚨 SPLIT-BRAIN: Lightsail has DISABLE_VSIN_BACKGROUND_CRON=1 set, yet `run_all.py` is still running (betsy-web needs restart).",
            })
        if cluster_health.get("unfinished_failback"):
            warnings.append({
                "key": "cluster:unfinished_failback",
                "level": "critical",
                "category": "database",
                "message": "🚨 UNFINISHED FAILBACK: `.failover_started_at` exists on Lightsail while Mac Studio Primary PG (:15432) is reachable. Run `failback_to_mac_studio.sh` on Mac Studio.",
            })

    placeholder_games = pg.get("placeholder_start_times", [])
    if placeholder_games and not is_logical_subscriber:
        sample_names = [f"{g['away_team']} @ {g['home_team']}" for g in placeholder_games[:3]]
        sample_str = ", ".join(sample_names)
        if len(placeholder_games) > 3:
            sample_str += f" (+{len(placeholder_games) - 3} more)"
        warnings.append({
            "key": "db:placeholder_start_times",
            "level": "warning",
            "category": "schedule",
            "message": f"⚠️ START TIME ERROR: Found {len(placeholder_games)} game(s) with unconfirmed 00:00:00 placeholder start times ({sample_str}). Auto-healing via update_game_start_times.py.",
        })
        auto_heal_placeholder_start_times()

    return warnings


def auto_heal_placeholder_start_times():
    """Launches update_game_start_times.py in background to auto-heal placeholder start times."""
    try:
        res = subprocess.run(["pgrep", "-f", "update_game_start_times.py"], capture_output=True, text=True)
        if res.returncode == 0:
            return  # Already running
        script_path = os.path.join(REPO_DIR, "update_game_start_times.py")
        if os.path.isfile(script_path):
            log_path = os.path.join(REPO_DIR, "update_game_start_times.log")
            with open(log_path, "a") as log_f:
                subprocess.Popen(
                    [sys.executable, script_path],
                    cwd=REPO_DIR,
                    stdin=subprocess.DEVNULL,
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
    except Exception as exc:
        print(f"[watchdog] Warning: Failed to trigger auto-heal for placeholder start times: {exc}", file=sys.stderr)


def check_and_heal_jd_picks(pg, dry_run=False):
    """
    Verifies on the Primary cron host that Jonathan Davis's (JD) NHL picks (`monitor_jd.py`)
    have not missed a new blog post or a mid-day / evening article revision when NHL games
    are on today's board (`11:20 AM – 11:30 PM ET`).
    If `todays_splits/jd_picks.md` is stale, contains an unfulfilled 'will be adding' stub,
    or lags behind the live VSiN NHL article hash, automatically spawns `monitor_jd.py --force`
    (unless the VSiN CAPTCHA tripwire is active, in which case it surfaces the block cleanly).
    """
    if pg.get("status") != "ok" or pg.get("logical_subscriptions") or _is_web_replica_browser_disabled():
        return None

    captcha_tripped = False
    captcha_state = None
    try:
        from vsin_captcha_guard import get_tripwire_state, is_vsin_captcha_tripped
        captcha_tripped = is_vsin_captcha_tripped(probe_chrome=False)
        captcha_state = get_tripwire_state() if captcha_tripped else None
    except Exception:
        pass

    try:
        from zoneinfo import ZoneInfo
        now_et = datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        return None

    if not (11 <= now_et.hour <= 23):
        return None
    if now_et.hour == 11 and now_et.minute < 20:
        return None

    # Check if there are NHL games scheduled today
    nhl_today_count = 0
    jd_today_picks = 0
    try:
        import psycopg2
        conn = psycopg2.connect(
            dbname=os.getenv("POSTGRES_DB", "sports"),
            user=os.getenv("POSTGRES_USER", "postgres"),
            host=os.getenv("POSTGRES_HOST", "localhost"),
            port=int(os.getenv("POSTGRES_PORT", 5432)),
            connect_timeout=4,
        )
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM sports.data WHERE UPPER(sport) = 'NHL' AND date::date = %s",
                (now_et.date(),),
            )
            nhl_today_count = int((cur.fetchone() or [0])[0])
            if nhl_today_count > 0:
                cur.execute(
                    """
                    SELECT COUNT(*)
                    FROM temp.picks p
                    LEFT JOIN sports.data d ON d.id = p.sports_data_id
                    WHERE (p.expert_name = 'Jonathan Davis' OR p.sport = 'JD')
                      AND (d.date::date = %s OR p.created_at::date = %s)
                    """,
                    (now_et.date(), now_et.date()),
                )
                jd_today_picks = int((cur.fetchone() or [0])[0])
        conn.close()
    except Exception:
        return None

    if nhl_today_count == 0:
        return None

    state = load_state()
    now_ts = time.time()
    last_heal_ts = float(state.get("last_jd_auto_heal_ts") or 0.0)
    last_probe_ts = float(state.get("last_jd_live_probe_ts") or 0.0)

    jd_md_path = os.path.join(REPO_DIR, "todays_splits", "jd_picks.md")
    jd_state_path = os.path.join(REPO_DIR, "sent_jd_pick_alerts.json")
    saved_hash = None
    saved_url = None
    if os.path.isfile(jd_state_path):
        try:
            jd_st = json.load(open(jd_state_path, "r", encoding="utf-8"))
            meta = jd_st.get("last_article_meta") or {}
            saved_hash = meta.get("content_hash")
            saved_url = meta.get("url")
        except Exception:
            pass

    stale_reason = None
    if not os.path.isfile(jd_md_path):
        if now_et.hour >= 13:
            stale_reason = f"todays_splits/jd_picks.md is missing ({nhl_today_count} NHL games today)"
    else:
        md_txt = ""
        try:
            md_txt = open(jd_md_path, "r", encoding="utf-8", errors="ignore").read()
        except Exception:
            pass
        md_age_hours = (now_ts - os.path.getmtime(jd_md_path)) / 3600.0
        has_stub_note = any(
            phrase in md_txt.lower()
            for phrase in ("will be adding", "adding the evening games", "check back later")
        )
        if now_et.hour >= 14 and jd_today_picks == 0:
            stale_reason = f"0 JD NHL picks in temp.picks by {now_et.strftime('%I:%M %p ET')} ({nhl_today_count} NHL games on slate)"
        elif now_et.hour >= 15 and has_stub_note and md_age_hours >= 2.0:
            stale_reason = "jd_picks.md still holds JD's early partial-slate stub ('will be adding evening games')"

    # Every 15 minutes during active NHL hours, verify live VSiN NHL article hash matches saved_hash
    if not stale_reason and not captcha_tripped and (now_ts - last_probe_ts) >= 900:
        state["last_jd_live_probe_ts"] = now_ts
        save_state(state)
        try:
            import monitor_jd
            live_art = monitor_jd.fetch_latest_jd_article_http(include_commentary=True)
            if live_art and live_art.get("content_hash"):
                if live_art.get("url") != saved_url or live_art.get("content_hash") != saved_hash:
                    first_unseen = state.setdefault("jd_unseen_hash_since", {})
                    h_key = f"{live_art.get('url')}|{live_art.get('content_hash')}"
                    seen_ts = float(first_unseen.get(h_key) or 0.0)
                    if seen_ts == 0.0:
                        state["jd_unseen_hash_since"] = {h_key: now_ts}
                        save_state(state)
                    elif (now_ts - seen_ts) >= 900:
                        stale_reason = (
                            f"live JD VSiN article was updated ({live_art.get('modified_time') or live_art.get('url')}) "
                            f"but not yet ingested after 15m"
                        )
                else:
                    if state.get("jd_unseen_hash_since"):
                        state["jd_unseen_hash_since"] = {}
                        save_state(state)
        except Exception:
            pass

    if captcha_tripped:
        cap_url = (captcha_state or {}).get("url") or "vsin.com"
        cap_caller = (captcha_state or {}).get("caller") or "VSiN scraper"
        jd_note = f" (JD slate also pending update: {stale_reason})" if stale_reason else ""
        return {
            "key": "vsin:captcha_tripped",
            "level": "critical",
            "category": "chrome",
            "message": f"🛑 VSIN CAPTCHA TRIPWIRE ACTIVE: Triggered by `{cap_caller}` on `{cap_url}`{jd_note}. Complete human check in headed Mac Studio browser so VSiN & JD monitors auto-resume.",
            "healed": False,
        }

    if not stale_reason:
        return None

    # Auto-heal via monitor_jd.py --force (cooldown 15 min & pgrep dedup)
    healed_spawned = False
    if not dry_run and (now_ts - last_heal_ts) >= 900:
        already_running = subprocess.run(
            ["pgrep", "-f", "monitor_jd.py"], capture_output=True, text=True
        ).returncode == 0
        if not already_running:
            jd_script = os.path.join(REPO_DIR, "monitor_jd.py")
            jd_log = os.path.join(REPO_DIR, "monitor_jd.log")
            if os.path.isfile(jd_script):
                with open(jd_log, "a", encoding="utf-8") as lf:
                    subprocess.Popen(
                        [sys.executable, "-u", jd_script, "--force"],
                        cwd=REPO_DIR,
                        stdin=subprocess.DEVNULL,
                        stdout=lf,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                state["last_jd_auto_heal_ts"] = now_ts
                save_state(state)
                healed_spawned = True

    action_sfx = "Auto-healing spawned (`monitor_jd.py --force`)." if healed_spawned else "Auto-heal active/queued."
    return {
        "key": f"cron:jd_stale:{now_et.strftime('%Y-%m-%d')}",
        "level": "warning",
        "category": "cron",
        "message": f"⚠️ JD NHL MONITOR DRIFT: {stale_reason}. {action_sfx}",
        "healed": healed_spawned,
    }


TENNIS_SPORTS = ("TEN", "TENNIS", "ATP", "WTA")
# How long a tennis game may sit on a 00:00:00 placeholder (while update_game_start_times.py
# keeps retrying every watchdog pass) before we conclude no known source has its start time.
TENNIS_PLACEHOLDER_GRACE_SECONDS = 1800


def resolve_unfindable_tennis_placeholders(pg, dry_run=False):
    """
    Tennis games stuck on unconfirmed 00:00:00 placeholders that update_game_start_times.py
    could not resolve (still placeholder after the grace period, with no heal run in progress)
    are archived by running archive_unlinked_tennis.py (moves unlinked tennis to sports.tennis).
    Archived games are removed from pg['placeholder_start_times'] so they do not alert.

    Never runs on a PostgreSQL logical replication subscriber (e.g. Lightsail replica),
    because mutating sports.data / sports.tennis on the subscriber causes replication conflicts
    when the publisher archives the same rows.
    """
    if pg.get("logical_subscriptions"):
        return 0
    placeholders = pg.get("placeholder_start_times") or []
    state = load_state()
    first_seen = state.setdefault("placeholder_first_seen", {})
    now = time.time()

    current_ids = {str(g["id"]) for g in placeholders}
    for gid in current_ids:
        first_seen.setdefault(gid, now)
    state["placeholder_first_seen"] = {k: v for k, v in first_seen.items() if k in current_ids}
    first_seen = state["placeholder_first_seen"]

    stale_unlinked = [
        g for g in placeholders
        if (g.get("sport") or "").upper() in TENNIS_SPORTS
        and not g.get("has_pk_id")
        and (now - first_seen.get(str(g["id"]), now)) >= TENNIS_PLACEHOLDER_GRACE_SECONDS
    ]

    archived = 0
    if stale_unlinked:
        heal_running = False
        try:
            heal_running = subprocess.run(
                ["pgrep", "-f", "update_game_start_times.py"], capture_output=True, text=True
            ).returncode == 0
        except Exception:
            pass

        if heal_running:
            print(f"[watchdog] {len(stale_unlinked)} tennis placeholder(s) unresolved; waiting for running update_game_start_times.py before archiving.")
        elif dry_run:
            print(f"[dry-run] Would run archive_unlinked_tennis.py for {len(stale_unlinked)} unresolvable tennis placeholder(s).")
        else:
            try:
                if REPO_DIR not in sys.path:
                    sys.path.insert(0, REPO_DIR)
                import archive_unlinked_tennis as aut
                archived = aut.archive_unlinked_tennis(verbose=False) or 0
                print(
                    f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [watchdog] Start time not found for "
                    f"{len(stale_unlinked)} unlinked tennis placeholder(s) after {TENNIS_PLACEHOLDER_GRACE_SECONDS // 60}m; "
                    f"ran archive_unlinked_tennis.py (archived {archived} unlinked tennis game(s) to sports.tennis)."
                )
                archived_ids = {g["id"] for g in stale_unlinked}
                pg["placeholder_start_times"] = [g for g in placeholders if g["id"] not in archived_ids]
                for gid in archived_ids:
                    first_seen.pop(str(gid), None)
            except Exception as exc:
                print(f"[watchdog] Warning: archive_unlinked_tennis failed: {exc}", file=sys.stderr)

    save_state(state)
    return archived


def load_state():
    if os.path.isfile(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"sent_warnings": {}}


def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception as e:
        print(f"Error saving state to {STATE_FILE}: {e}", file=sys.stderr)


ALERT_COOLDOWN_SECONDS = 86400  # Each distinct issue posts to #betsy-watchfrog at most once per 24h

VSIN_DOWN_LAYMAN_MSG = (
    "VSiN data feed is broken atm — we've been temporarily banned. "
    "We should be back up soon. For now, if you're making a big bet, check the numbers manually."
)


def _short(text, limit=160):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _strip_leading_icon(text):
    """Avoid doubled icons like '⚠️ ⚠️' when the message already starts with one."""
    return re.sub(r"^(?:⚠️|🚨|🛑)\s*", "", text or "").strip()


def format_layman_warning(w: dict) -> str:
    """
    Translates an internal technical watchdog warning into plain, friendly layman's terms
    suitable for non-technical members in #betsy-watchfrog (no PIDs, ports, SQL snippets,
    script filenames, or server commands).
    """
    key = str(w.get("key") or "")
    raw_msg = str(w.get("message") or "")
    low_msg = raw_msg.lower()

    if key == "test:watchdog_init":
        return "Betsy Watchdog test check — everything is running smoothly!"

    if (
        key in ("vsin:captcha_tripped", "chrome:debugger_down")
        or "vsin" in low_msg
        or "dk_circa" in low_msg
    ):
        return VSIN_DOWN_LAYMAN_MSG

    if key == "chrome:restored":
        return "VSiN data feed had a brief hiccup and has already reconnected automatically."

    if key.startswith("pipeline:late_alert:") or key.startswith("pipeline:late_alerts_burst:"):
        m_match = re.search(r"for\s+([A-Z]+)\s+\(([^)]+)\)\s+completed\s+([0-9.]+)m", raw_msg)
        if m_match:
            sport_lbl, matchup_lbl, mins_lbl = m_match.group(1), m_match.group(2), m_match.group(3)
            return (
                f"Heads up: One of our AI write-ups for *{matchup_lbl}* ({sport_lbl}) "
                f"finished ~{mins_lbl} min after game start due to heavy pre-game traffic."
            )
        return "Heads up: A few pre-game AI write-ups finished after game start due to heavy slate traffic — monitoring automatically."

    if key.startswith("proc:duplicate:"):
        return "One of Betsy's background pick monitors spawned a duplicate run — cleaning up automatically so updates post cleanly."

    if key in ("cluster:lightsail_split_brain", "cluster:unfinished_failback") or key.startswith("pg:logical_sub_disabled:"):
        return (
            "Betsy's backup server drifted out of sync with the primary server — reconciling automatically. "
            "If you're making a big bet right now, double-check the numbers manually."
        )

    if key.startswith("pipeline:slow_model:"):
        return (
            "AI pick grading is running a little slower than usual right now due to heavy game-time volume, "
            "so new write-ups may take an extra minute or two to post."
        )

    if key.startswith("cron:jd_stale:"):
        return "Jonathan Davis's (JD) NHL picks haven't updated yet for tonight's slate — refreshing the feed automatically now."

    if key.startswith("cron:error:"):
        if "pikkit" in low_msg:
            return (
                "Our Pikkit splits feed hit a brief hiccup and is retrying automatically. "
                "If you're making a big bet right now, check the Pikkit numbers manually."
            )
        if "covers" in low_msg:
            return "Our Covers consensus & live-clock feed hit a brief hiccup and is retrying automatically."
        if "sbd" in low_msg:
            return "Our SportsBettingDime splits feed hit a brief hiccup and is retrying automatically."
        if "playerprops" in low_msg:
            return "Our PlayerProps splits feed hit a brief hiccup and is retrying automatically."
        if "sicscore" in low_msg or "chao" in low_msg:
            return "Our injury grades / Dr. Chao feed hit a brief hiccup and is retrying automatically."
        if "live_scores" in low_msg:
            return "Our live scores feed hit a brief hiccup and is retrying automatically."
        return (
            "One of our background sports data feeds hit a temporary hiccup and is retrying automatically. "
            "If you're making a big bet right now, double-check the latest numbers manually."
        )

    if key == "db:placeholder_start_times":
        return "A few upcoming games don't have official kickoff times posted yet — checking schedules automatically."

    if key == "db:down" or key.startswith("pg:logical_sub_down:"):
        return (
            "Board updates are briefly delayed while our database reconnects — we should be back up soon. "
            "If you're making a big bet right now, check the numbers manually."
        )

    if key.startswith(("db:active_query:", "db:idle_tx:", "sys:")):
        return "Betsy is handling heavy background updates right now, so pages or AI grades may take an extra moment."

    if key.startswith("cred:"):
        return "One of Betsy's internal API credentials needs attention — alerting ops in #betsy-watchfrog."

    if key.startswith("svc:inactive:"):
        if "slack-listener" in key:
            return "Our Slack @Gemini / @OpenAI chat bot is inactive and needs to be started/restarted."
        if "web" in key or "tunnel" in key:
            return "The Betsy website is briefly restarting and should be back online shortly."
        return "One of Betsy's background services is restarting and should be back up shortly."

    return (
        "Betsy hit a temporary background hiccup and is recovering automatically. "
        "If you're making a big bet right now, double-check the numbers manually."
    )


def post_to_slack_if_new(warnings, dry_run=False):
    """
    Sends plain-English layman warnings to #betsy-watchfrog with a 24h per-issue cooldown.

    - An issue (by stable key) is posted at most once every 24 hours.
    - Nothing is posted unless at least one issue is new (not alerted in the last 24h).
    - Deduplicates identical layman messages within the same Slack post.
    """
    if not warnings:
        return []

    state = load_state()
    sent_map = state.setdefault("sent_warnings", {})
    now = time.time()

    to_post = []
    still_unresolved = []
    for w in warnings:
        key = w["key"]
        last_sent = sent_map.get(key, 0)
        if (now - last_sent) > ALERT_COOLDOWN_SECONDS:
            to_post.append(w)
            sent_map[key] = now
        else:
            still_unresolved.append((w, last_sent))

    if not to_post:
        return []

    # Clean out old state (> 48 hours). Dry runs must not mark issues as sent.
    if not dry_run:
        state["sent_warnings"] = {k: v for k, v in sent_map.items() if (now - v) < 172800}
        save_state(state)

    # Format plain-English Slack message for #betsy-watchfrog
    lines = ["🐸 *Betsy Status Update*"]
    seen_layman = set()
    for w in to_post:
        layman_txt = format_layman_warning(w)
        if layman_txt in seen_layman:
            continue
        seen_layman.add(layman_txt)
        icon = "🚨" if w["level"] == "critical" else "⚠️"
        lines.append(f"{icon} {_strip_leading_icon(layman_txt)}")

    unresolved_lines = []
    for w, last_sent in still_unresolved:
        layman_txt = format_layman_warning(w)
        if layman_txt in seen_layman:
            continue
        seen_layman.add(layman_txt)
        hrs = (now - last_sent) / 3600.0
        unresolved_lines.append(f"• {_short(_strip_leading_icon(layman_txt))} _(still working on it — started {hrs:.1f}h ago)_")

    if unresolved_lines:
        lines.append("")
        lines.append("_Still working on:_")
        lines.extend(unresolved_lines[:5])

    msg = "\n".join(lines)

    if dry_run:
        print(f"[dry-run] Would post to #{SLACK_CHANNEL}:\n{msg}")
        return to_post

    # Dispatch via post_slack.py
    if os.path.isfile(POST_SLACK_PY):
        try:
            from venv_python import ensure_venv_env, resolve_venv_python
            venv_py = resolve_venv_python(REPO_DIR)
            venv_env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
            cmd = [venv_py, POST_SLACK_PY, msg, SLACK_CHANNEL]
            res = subprocess.run(cmd, cwd=REPO_DIR, env=venv_env, capture_output=True, text=True, timeout=20)
            if res.returncode == 0:
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Successfully posted alert to #{SLACK_CHANNEL}:\n{msg}")
            else:
                print(f"Failed to post to #{SLACK_CHANNEL}: {res.stderr or res.stdout}", file=sys.stderr)
        except Exception as exc:
            print(f"Exception posting to Slack: {exc}", file=sys.stderr)
    else:
        print(f"Warning: {POST_SLACK_PY} not found. Cannot send Slack alert.", file=sys.stderr)

    return to_post


def _ai_triage_handled_slack(ai_triage) -> bool:
    """Returns True if AI triage posted to #betsy-watchfrog (or skipped solely because it already posted within cooldown)."""
    if not isinstance(ai_triage, dict):
        return False
    if ai_triage.get("asked_in_slack"):
        return True
    if ai_triage.get("skipped") and isinstance(ai_triage.get("last_triage"), dict):
        if ai_triage["last_triage"].get("asked_in_slack"):
            return True
    return False


def run_watchdog(cron_mode=True, dry_run=False, post_to_slack=None, force_triage=False):
    """Runs all health checks, persists summary, and dispatches alerts."""
    start_time = datetime.now(timezone.utc)
    should_post_slack = cron_mode if post_to_slack is None else bool(post_to_slack)

    lock_fd = None
    if cron_mode and not dry_run:
        try:
            lock_fd = open(CRON_LOCK_FILE, "w", encoding="utf-8")
            os.set_inheritable(lock_fd.fileno(), False)
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_fd.write(f"{os.getpid()}:{time.time()}\n")
            lock_fd.flush()
        except BlockingIOError:
            print("[watchdog] Another cron watchdog run is already in progress; skipping overlapping tick.", file=sys.stderr)
            if os.path.isfile(SUMMARY_FILE):
                try:
                    with open(SUMMARY_FILE, "r", encoding="utf-8") as f:
                        return json.load(f)
                except Exception:
                    pass
            return {"timestamp": start_time.isoformat(), "status": "skipped", "active_warnings": []}
        except Exception:
            pass

    try:
        # Daily 6:00 AM EST system upgrade & service restart check
        upgrade_in_progress = False
        try:
            import nightly_system_upgrade

            if cron_mode and not nightly_system_upgrade.is_upgrade_in_progress():
                nightly_system_upgrade.run_nightly_upgrade(check_window=True, dry_run=dry_run)
            upgrade_in_progress = nightly_system_upgrade.is_upgrade_in_progress()
        except Exception as exc:
            print(f"Warning checking nightly_system_upgrade: {exc}", file=sys.stderr)

        # Clean up any leftover orphaned Chrome sessions (silent, no Slack alert)
        cleaned_chrome = cleanup_orphaned_chrome_sessions(dry_run=dry_run)

        # Check Chrome remote debugging session and auto-restore if down (skip auto-restore if 6am upgrade is running)
        chrome_status = check_and_restore_chrome(
            port=9222, auto_restore=not upgrade_in_progress, dry_run=dry_run
        )

        system = get_system_metrics()
        pg = get_postgres_metrics()
        cron_logs = get_cron_and_log_metrics()
        endpoints = get_endpoint_metrics()
        cluster_health = get_process_and_cluster_health(pg)
        credentials_health = get_credentials_and_env_health()

        # Tennis placeholders that no start-time source can resolve -> archive_unlinked_tennis.py
        tennis_archived = 0
        if cron_mode and pg.get("status") == "ok" and not upgrade_in_progress:
            tennis_archived = resolve_unfindable_tennis_placeholders(pg, dry_run=dry_run)

        warnings = (
            []
            if upgrade_in_progress
            else evaluate_warnings(
                system,
                pg,
                cron_logs,
                endpoints,
                chrome_status=chrome_status,
                cluster_health=cluster_health,
                credentials_health=credentials_health,
            )
        )

        if not upgrade_in_progress:
            jd_heal_warn = check_and_heal_jd_picks(pg, dry_run=dry_run)
            if jd_heal_warn:
                warnings.append(jd_heal_warn)

        # Invoke Playbook-Driven AI Watchdog Subagent (gemini-4-hydrogen-high) when warnings/anomalies exist.
        # When posting to Slack, asks Joe how to resolve in #betsy-watchfrog (only accepts answers from Joe).
        ai_triage = None
        if not upgrade_in_progress and (warnings or cluster_health.get("anomalies")):
            try:
                import watchdog_ai_agent
                ai_triage = watchdog_ai_agent.run_ai_watchdog_triage(
                    warnings=warnings,
                    system=system,
                    pg=pg,
                    cron_logs=cron_logs,
                    cluster_health=cluster_health,
                    dry_run=dry_run,
                    force=force_triage,
                    ask_joe_in_slack=should_post_slack,
                )
                if ai_triage and ai_triage.get("ok"):
                    print(
                        f"[watchdog-ai] ({ai_triage.get('model')}) Rule={ai_triage.get('playbook_rule')} | "
                        f"{ai_triage.get('summary')} | AskedJoe={ai_triage.get('asked_in_slack')} (ts={ai_triage.get('thread_ts')})",
                        file=sys.stderr,
                    )
            except Exception as ai_exc:
                print(f"[watchdog] Warning invoking watchdog_ai_agent: {ai_exc}", file=sys.stderr)

        dispatched = []
        if should_post_slack and not upgrade_in_progress and not _ai_triage_handled_slack(ai_triage):
            dispatched = post_to_slack_if_new(warnings, dry_run=dry_run)

        summary = {
            "timestamp": start_time.isoformat(),
            "status": "critical" if any(w["level"] == "critical" for w in warnings) else ("warning" if warnings else "healthy"),
            "system": system,
            "postgres": pg,
            "cron_and_logs": cron_logs,
            "endpoints": endpoints,
            "chrome_status": chrome_status,
            "cluster_health": cluster_health,
            "credentials_health": credentials_health,
            "ai_triage": ai_triage,
            "active_warnings": warnings,
            "dispatched_alerts": [w["key"] for w in dispatched],
            "tennis_placeholders_archived": tennis_archived,
            "chrome_cleanup": [
                {"pid": p["pid"], "comm": p["comm"], "etimes": p["etimes"], "ppid": p["ppid"]}
                for p in cleaned_chrome
            ],
        }

        try:
            with open(SUMMARY_FILE, "w", encoding="utf-8") as f:
                json.dump(summary, f, indent=2)
        except Exception as e:
            print(f"Warning: Could not save summary to {SUMMARY_FILE}: {e}", file=sys.stderr)

        return summary
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                lock_fd.close()
            except Exception:
                pass


def format_executive_summary(summary):
    """Formats the telemetry into a concise executive briefing."""
    status_icon = {
        "healthy": "🟢 Healthy",
        "warning": "🟡 Warning",
        "critical": "🔴 Critical Attention Required"
    }.get(summary.get("status", "healthy"), "⚪ Unknown")

    sys_m = summary.get("system", {})
    pg = summary.get("postgres", {})
    cron = summary.get("cron_and_logs", {})
    eps = summary.get("endpoints", {})
    warnings = summary.get("active_warnings", [])

    lines = []
    lines.append(f"### {status_icon} — Betsy Operations Dashboard")
    lines.append(f"**Checked at:** {summary.get('timestamp', 'N/A')}")
    lines.append("")

    # 1. System & Capacity
    load_str = ", ".join(map(str, sys_m.get("load_avg", [])))
    lines.append("#### 1. System Load & Capacity")
    lines.append(
        f"- **RAM:** {sys_m.get('ram_used_mb', 0):,} MB / {sys_m.get('ram_total_mb', 0):,} MB "
        f"({sys_m.get('ram_percent_used', 0)}% used) | Available: {sys_m.get('ram_available_mb', 0):,} MB"
    )
    lines.append(f"- **CPU Load Avg (1m, 5m, 15m):** {load_str} (CPUs: {sys_m.get('cpu_count', 1)})")
    lines.append(
        f"- **Disk Root:** {sys_m.get('disk_used_gb', 0)} GB / {sys_m.get('disk_total_gb', 0)} GB "
        f"({sys_m.get('disk_percent_used', 0)}% used)"
    )
    lines.append(
        f"- **Postgres Connections:** {pg.get('total_connections', 0)} total "
        f"({pg.get('active_connections', 0)} active, {pg.get('idle_connections', 0)} idle)"
    )
    if summary.get("chrome_cleanup"):
        lines.append(f"- **Chrome Cleanup:** Terminated {len(summary['chrome_cleanup'])} orphaned Chrome process(es).")
    lines.append("")

    # 2. Pipeline Bottlenecks & Late Alerts
    lines.append("#### 2. Model Pipeline & Late Alerts (Past 24h)")
    rp = pg.get("recent_picks", {})
    lines.append(f"- **Picks Activity:** {rp.get('picks_2h', 0)} in last 2h | {rp.get('picks_6h', 0)} in last 6h | {rp.get('picks_24h', 0)} in last 24h")

    # Model duration table
    models = pg.get("model_stats_24h", {})
    if models:
        lines.append("- **AI Model Inferences:**")
        for prov, s in sorted(models.items()):
            dur_alert = " ⚠️ Slow" if s['avg_sec'] > 120 else ""
            lines.append(f"  • **{prov.upper()}:** {s['completed']} ok, {s['failed']} failed | Avg: {s['avg_sec']}s, Max: {s['max_sec']}s{dur_alert}")
    else:
        lines.append("- **AI Model Inferences:** No model attempts recorded in past 24h.")

    late = pg.get("late_alerts_24h", [])
    if late:
        lines.append(f"- 🚨 **Late Alerts Detected ({len(late)}):**")
        for item in late[:5]:
            lines.append(
                f"  • **{item['provider'].upper()}** finished **{item['minutes_late']}m AFTER kickoff** for "
                f"*{item['sport']}* ({item['home_team']} vs {item['away_team']}) | Took: {item['duration_sec']}s"
            )
    else:
        lines.append("- **Late Alerts:** ✅ 0 alerts completed after kickoff in past 24h.")

    pts = pg.get("placeholder_start_times", [])
    if pts:
        sample_str = ", ".join([f"{g['away_team']} @ {g['home_team']}" for g in pts[:3]])
        if len(pts) > 3:
            sample_str += f" (+{len(pts) - 3} more)"
        lines.append(f"- ⚠️ **Placeholder 00:00:00 Start Times:** 🔴 {len(pts)} game(s) pending auto-heal ({sample_str})")
    else:
        lines.append("- **Placeholder 00:00:00 Start Times:** ✅ None (all upcoming start times confirmed)")
    lines.append("")

    # 3. Cron & Services
    lines.append("#### 3. Cron Loops, Services & Credentials")
    svcs = cron.get("services", {})
    if svcs:
        svc_parts = [f"`{k}`: {v}" for k, v in svcs.items()]
        lines.append(f"- **Services:** {', '.join(svc_parts)}")

    creds = summary.get("credentials_health") or {}
    if creds:
        if creds.get("ok"):
            lines.append(f"- **Credentials & `.env` Hygiene:** ✅ All required keys present ({', '.join(creds.get('env_files_found') or ['env'])})")
        else:
            miss_lbls = [m["label"] for m in (creds.get("missing_credentials") or [])]
            perm_lbls = creds.get("insecure_perm_files") or []
            issues_parts = []
            if not creds.get("env_files_found"):
                issues_parts.append("missing `.env`")
            if miss_lbls:
                issues_parts.append(f"missing: {', '.join(miss_lbls)}")
            if perm_lbls:
                issues_parts.append(f"open perms: {', '.join(perm_lbls)}")
            lines.append(f"- **Credentials & `.env` Hygiene:** 🔴 {'; '.join(issues_parts)}")

    chrome_s = summary.get("chrome_status", {})
    if chrome_s:
        if chrome_s.get("running"):
            restored_tag = " *(🔄 auto-restored this cycle)*" if chrome_s.get("restored") else ""
            lines.append(f"- **Chrome Debugger (Port {chrome_s.get('port', 9222)}):** 🟢 Active ({chrome_s.get('browser', 'Google Chrome')}){restored_tag}")
        elif chrome_s.get("intentionally_paused"):
            lines.append(f"- **Chrome Debugger (Port {chrome_s.get('port', 9222)}):** ⏸️ Intentionally Shut Down ({chrome_s.get('error')})")
        else:
            lines.append(f"- **Chrome Debugger (Port {chrome_s.get('port', 9222)}):** 🔴 DOWN ({chrome_s.get('error', 'Unresponsive')})")

    cron_errors = cron.get("cron_errors", [])
    web_errors = cron.get("web_errors", [])
    if cron_errors:
        lines.append(f"- ⚠️ **Cron Script Errors ({len(cron_errors)}):**")
        for err in cron_errors[:3]:
            lines.append(f"  • {err}")
    else:
        lines.append("- **Cron Logs:** ✅ All monitored scraper loops running cleanly.")

    if web_errors:
        lines.append(f"- ⚠️ **Recent Web Server Exceptions ({len(web_errors)}):**")
        for err in web_errors[:3]:
            lines.append(f"  • {err}")
    lines.append("")

    # 4. Web Endpoint Performance & Cluster Delegation
    lines.append("#### 4. Web Endpoint Health & Cluster Delegation")
    for name, ep in eps.items():
        status_sym = "✅" if ep.get("ok") else "❌"
        lines.append(f"- **{name}:** {status_sym} Status {ep.get('status_code', 'N/A')} ({ep.get('latency_ms', 0)}ms)")

    ch = summary.get("cluster_health") or {}
    if ch:
        lines.append(f"- **Host Role:** `{ch.get('host_role', 'unknown')}`")
        hb = ch.get("delegated_heartbeats") or {}
        if hb:
            hb_parts = [f"`{k}` ({v.get('age_minutes')}m ago)" for k, v in sorted(hb.items())]
            lines.append(f"- **Lightsail Delegated Heartbeats:** {', '.join(hb_parts)}")
        if ch.get("duplicate_processes"):
            lines.append(f"- 🚨 **Duplicate Processes:** {ch['duplicate_processes']}")
        if ch.get("split_brain_detected"):
            lines.append("- 🚨 **Split-Brain:** Lightsail `run_all.py` active while `DISABLE_VSIN_BACKGROUND_CRON=1`")
        if ch.get("unfinished_failback"):
            lines.append("- 🚨 **Unfinished Failback:** `.failover_started_at` present while `:15432` reachable")

    ai_t = summary.get("ai_triage") or {}
    if ai_t and ai_t.get("ok"):
        lines.append("")
        lines.append(f"#### 🧠 AI Watchdog Triage (`{ai_t.get('model')}` | Rule `{ai_t.get('playbook_rule')}`)")
        lines.append(f"- **Diagnosis:** {ai_t.get('summary')}")
        if ai_t.get("question_for_joe"):
            lines.append(f"- **Question for Joe (`#betsy-watchfrog`):** {ai_t.get('question_for_joe')}")
        if ai_t.get("proposed_actions"):
            opts = "; ".join(f"{i}. `{a.get('action')}`" for i, a in enumerate(ai_t["proposed_actions"][:4], 1))
            lines.append(f"- **Proposed Options:** {opts}")
        if ai_t.get("memory_lesson"):
            lines.append(f"- **Lesson Saved:** {ai_t.get('memory_lesson')}")

    # 5. Active Action Items / Warnings
    if warnings:
        lines.append("")
        lines.append("#### ⚠️ Active Issues & Recommendations")
        for w in warnings:
            lines.append(f"- {w['message']}")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Betsy Health & Performance Watchdog")
    parser.add_argument("--cron", action="store_true", default=False, help="Run in scheduled cron mode with Slack alerting")
    parser.add_argument("--summary", action="store_true", default=False, help="Print human-readable executive briefing")
    parser.add_argument("--watchfrog", "--post-slack", dest="post_slack", action="store_true", default=False, help="Post detected issues / AI triage to #betsy-watchfrog even in --summary mode")
    parser.add_argument("--json", action="store_true", default=False, help="Print raw telemetry JSON")
    parser.add_argument("--dry-run", action="store_true", default=False, help="Simulate without posting to Slack")
    parser.add_argument("--test-slack", action="store_true", default=False, help="Send a test alert to #betsy-watchfrog")
    parser.add_argument("--clear-late-alerts", action="store_true", default=False, help="Clear recorded late alert warnings from state")
    parser.add_argument("--clean-chrome", action="store_true", default=False, help="Clean up leftover orphaned Chrome processes")
    parser.add_argument("--check-chrome", action="store_true", default=False, help="Check Chrome debugger on port 9222 and restore if down")
    parser.add_argument("--ai-triage", action="store_true", default=False, help="Force run gemini-4-hydrogen-high AI triage subagent now and post to #betsy-watchfrog")

    args = parser.parse_args()

    if args.ai_triage:
        summary = run_watchdog(cron_mode=False, dry_run=args.dry_run, post_to_slack=True, force_triage=True)
        print(json.dumps(summary.get("ai_triage") or {}, indent=2))
        return

    if args.check_chrome:
        status = check_and_restore_chrome(port=9222, auto_restore=True, dry_run=args.dry_run)
        print(json.dumps(status, indent=2))
        return

    if args.clean_chrome:
        cleaned = cleanup_orphaned_chrome_sessions(dry_run=args.dry_run)
        print(f"Cleaned up {len(cleaned)} leftover Chrome process(es).")
        return

    if args.clear_late_alerts:
        state = load_state()
        sent_map = state.setdefault("sent_warnings", {})
        keys_to_clear = [k for k in list(sent_map.keys()) if k.startswith("pipeline:late_alert:")]
        for k in keys_to_clear:
            del sent_map[k]
        save_state(state)
        print(f"Cleared {len(keys_to_clear)} late alert tracking entries from state.")
        return

    if args.test_slack:
        print(f"Sending test alert to #{SLACK_CHANNEL} via {POST_SLACK_PY}...")
        test_warning = [{
            "key": "test:watchdog_init",
            "level": "warning",
            "category": "test",
            "message": f"🐕 Betsy Watchdog test ping at {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')} - All systems nominal.",
        }]
        post_to_slack_if_new(test_warning, dry_run=args.dry_run)
        return

    summary_mode = args.summary or (not args.cron and not args.json)
    cron_mode = args.cron or not summary_mode
    post_to_slack = True if args.post_slack else cron_mode

    summary = run_watchdog(cron_mode=cron_mode, dry_run=args.dry_run, post_to_slack=post_to_slack)

    if args.json:
        print(json.dumps(summary, indent=2))
    elif summary_mode:
        print(format_executive_summary(summary))


if __name__ == "__main__":
    main()
