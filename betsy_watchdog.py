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
POST_SLACK_PY = os.path.join(REPO_DIR, "post_slack.py")
SLACK_CHANNEL = "betsy-knn"

MONITOR_LOGS = [
    "pikkit_refresh_event.log",
    "update_game_start_times.log",
    "update_dk_circa_splits.log",
    "monitor_sbd_all.log",
    "update_sicscore_gametime.log",
    "update_live_scores.log",
    "betsy-autopull.log",
]


def cleanup_orphaned_chrome_sessions(max_age_seconds=3600, orphan_age_seconds=300, dry_run=False):
    """
    Occasionally identifies and cleanly terminates leftover or orphaned Google Chrome,
    Chromedriver, and Crashpad processes to reclaim RAM/swap and prevent host bloat.

    Criteria for termination:
    1. Process command or executable matches Chrome, Chromedriver, or Crashpad handler.
    2. Either:
       a) Orphaned: PPID == 1 (parent process exited/died and reparented to init)
          and elapsed time >= orphan_age_seconds (default 5 min).
       b) Leftover: Elapsed time >= max_age_seconds (default 1 hour), regardless of PPID.

    Gracefully sends SIGTERM, waits briefly, and escalates to SIGKILL if needed.
    Runs silently without posting alerts to Slack.
    """
    target_comms = {"chrome", "google-chrome", "chromedriver", "chrome_crashpad", "chrome_crashpad_handler"}
    target_exes = ("/chrome", "/google-chrome", "/chromedriver", "/chrome_crashpad_handler")

    try:
        cmd = ["ps", "-eo", "pid,ppid,etimes,comm,args"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if res.returncode != 0:
            return []
    except Exception as exc:
        print(f"[watchdog] Warning: failed to inspect processes for Chrome cleanup: {exc}", file=sys.stderr)
        return []

    my_pid = os.getpid()
    all_procs = {}
    chrome_procs = {}

    for line in res.stdout.strip().splitlines()[1:]:
        parts = line.strip().split(None, 4)
        if len(parts) < 5:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            etimes = int(parts[2])
            comm = parts[3]
            args = parts[4]
        except ValueError:
            continue

        if pid == my_pid:
            continue

        all_procs[pid] = {"ppid": ppid, "etimes": etimes, "comm": comm, "args": args}

        exe = args.split()[0] if args.split() else ""
        if comm in target_comms or any(exe.endswith(t) or exe == t.lstrip("/") for t in target_exes):
            # Exclude python, bash, or watchdog wrapper scripts
            if "betsy_watchdog" in args or comm.startswith("python") or comm in ("bash", "sh", "zsh"):
                continue
            # Specifically protect persistent remote debugging Chrome session and its profile
            if "--remote-debugging-port=" in args or "/tmp/chrome-profile" in args:
                continue
            chrome_procs[pid] = {
                "pid": pid,
                "ppid": ppid,
                "etimes": etimes,
                "comm": comm,
                "args": args,
            }

    if not chrome_procs:
        return []

    # Identify candidate root or orphaned PIDs
    candidates = set()
    for pid, info in chrome_procs.items():
        ppid = info["ppid"]
        etimes = info["etimes"]
        # Condition A: Reparented to init (PID 1) and lived >= orphan_age_seconds
        if ppid == 1 and etimes >= orphan_age_seconds:
            candidates.add(pid)
        # Condition B: Running longer than max_age_seconds (1 hour)
        elif etimes >= max_age_seconds:
            candidates.add(pid)

    if not candidates:
        return []

    # Expand candidates to include all child chrome processes belonging to them
    to_terminate = set(candidates)
    added = True
    while added:
        added = False
        for pid, info in chrome_procs.items():
            if pid not in to_terminate and info["ppid"] in to_terminate:
                to_terminate.add(pid)
                added = True

    # Safety assertion: Never terminate any process associated with debugging port or chrome-profile
    to_terminate = {
        pid for pid in to_terminate
        if "--remote-debugging-port=" not in chrome_procs[pid]["args"]
        and "/tmp/chrome-profile" not in chrome_procs[pid]["args"]
    }

    cleaned = [chrome_procs[pid] for pid in sorted(to_terminate)]

    if dry_run:
        print(f"[watchdog] [dry-run] Would terminate {len(cleaned)} orphaned/leftover Chrome process(es): {[p['pid'] for p in cleaned]}")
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

    print(
        f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [watchdog] Cleaned up {len(cleaned)} "
        f"orphaned/leftover Chrome process(es) (PIDs: {[p['pid'] for p in cleaned]}).",
        file=sys.stderr
    )
    return cleaned


def is_local_chrome_9222_responsive(port=9222, timeout=2.0):
    """Check if local Chrome remote debugging is responsive on port 9222."""
    url = f"http://127.0.0.1:{port}/json/version"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "betsy-watchdog"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                return True, data.get("Browser", "Google Chrome")
    except Exception:
        pass
    return False, None


def is_chrome_debugger_responsive(port=8932, timeout=2.0):
    """Check if Playwright MCP server (port 8932 or 8931) or Chrome 9222 is responsive."""
    if int(port or 8932) == 9222:
        return is_local_chrome_9222_responsive(port=9222, timeout=timeout)
    try:
        from playwright_mcp_driver import get_configured_playwright_port, is_playwright_mcp_available

        eff_port = get_configured_playwright_port(8932)
        if is_playwright_mcp_available(port=eff_port, timeout=timeout):
            return True, f"Playwright MCP (WallSt, port {eff_port})"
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


def ensure_local_chrome_9222(auto_restore=True, dry_run=False):
    """
    Ensures local Chrome remote debugging on port 9222 is running (used by sicscore_picks.py
    and test5.py fallback), restoring via `source open_chrome_linux.sh` when down.
    """
    responsive, browser = is_local_chrome_9222_responsive(port=9222)
    if responsive:
        return {
            "running": True,
            "port": 9222,
            "browser": browser,
            "restored": False,
            "error": None,
        }

    if not auto_restore:
        return {
            "running": False,
            "port": 9222,
            "browser": None,
            "restored": False,
            "error": "Chrome remote debugging port 9222 is not responding",
        }

    if dry_run:
        return {
            "running": False,
            "port": 9222,
            "browser": None,
            "restored": False,
            "error": "Chrome 9222 is down (dry-run)",
        }

    try:
        res = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True, timeout=5)
        for line in res.stdout.splitlines():
            if "--remote-debugging-port=9222" in line and "betsy_watchdog" not in line:
                parts = line.strip().split()
                if parts:
                    try:
                        os.kill(int(parts[0]), signal.SIGTERM)
                    except Exception:
                        pass
        time.sleep(0.5)
    except Exception:
        pass

    clear_stale_chrome_locks("/tmp/chrome-profile")

    script_name = "open_chrome.sh" if sys.platform == "darwin" else "open_chrome_linux.sh"
    script_path = os.path.join(REPO_DIR, script_name)
    if not os.path.exists(script_path):
        script_path = os.path.join(REPO_DIR, "open_chrome_linux.sh")

    if not os.path.exists(script_path):
        err = f"Restore script {script_path} does not exist"
        return {
            "running": False,
            "port": 9222,
            "browser": None,
            "restored": False,
            "error": err,
        }

    env = os.environ.copy()
    if not env.get("DISPLAY"):
        if os.path.exists("/tmp/.X11-unix/X1"):
            env["DISPLAY"] = ":1"
        elif os.path.exists("/tmp/.X11-unix/X0"):
            env["DISPLAY"] = ":0"
        else:
            env["DISPLAY"] = ":1"
    if not env.get("XAUTHORITY"):
        default_xauth = os.path.expanduser("~/.Xauthority")
        if os.path.exists(default_xauth):
            env["XAUTHORITY"] = default_xauth

    log_path = "/tmp/chrome_launch.log"
    try:
        with open(log_path, "a") as log_f:
            subprocess.Popen(
                ["bash", "-c", f"source '{script_path}'"],
                cwd=REPO_DIR,
                env=env,
                stdout=log_f,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except Exception as exc:
        return {
            "running": False,
            "port": 9222,
            "browser": None,
            "restored": False,
            "error": f"Failed to execute 'source {script_name}': {exc}",
        }

    for _ in range(20):
        time.sleep(0.5)
        responsive, browser = is_local_chrome_9222_responsive(port=9222)
        if responsive:
            print(
                f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] [watchdog] Restored Chrome remote debugging session on port 9222 ({browser}) via 'source {script_name}'.",
                file=sys.stderr,
            )
            return {
                "running": True,
                "port": 9222,
                "browser": browser,
                "restored": True,
                "error": None,
            }

    return {
        "running": False,
        "port": 9222,
        "browser": None,
        "restored": False,
        "error": f"Chrome launched via 'source {script_name}' but did not respond on port 9222 within 10s (check {log_path})",
    }


def check_and_restore_chrome(port=8932, auto_restore=False, dry_run=False):
    """
    Checks whether the Playwright MCP browser server is reachable on port 8932 (or 8931),
    and also ensures local Chrome on port 9222 is kept alive for test5.py / sicscore fallbacks.
    """
    local_9222 = ensure_local_chrome_9222(auto_restore=auto_restore, dry_run=dry_run)
    if int(port or 8932) == 9222:
        responsive_mcp, browser_mcp = is_chrome_debugger_responsive(port=8932)
        if responsive_mcp:
            return {
                "running": True,
                "port": 8932,
                "browser": browser_mcp,
                "local_9222_running": local_9222.get("running", False),
                "restored": local_9222.get("restored", False),
                "error": None,
            }
        if local_9222.get("running"):
            return {
                "running": True,
                "port": 9222,
                "browser": f"{local_9222.get('browser', 'Google Chrome')} (port 9222 fallback; Playwright MCP 8932 tunnel offline)",
                "local_9222_running": True,
                "restored": local_9222.get("restored", False),
                "error": None,
            }
        return local_9222

    responsive, browser = is_chrome_debugger_responsive(port=8932)
    if responsive:
        return {
            "running": True,
            "port": 8932,
            "browser": browser,
            "local_9222_running": local_9222.get("running", False),
            "restored": False,
            "error": None,
        }

    return {
        "running": False,
        "port": 8932,
        "browser": None,
        "local_9222_running": local_9222.get("running", False),
        "restored": False,
        "error": "Playwright MCP server on port 8932 is not responding",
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

        # 1. Connections
        cur.execute("SELECT state, count(*) FROM pg_stat_activity GROUP BY state;")
        for row in cur.fetchall():
            state = row["state"] or "idle"
            count = row["count"]
            data["total_connections"] += count
            if state == "active":
                data["active_connections"] += count
            else:
                data["idle_connections"] += count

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
    r"cannot\s+access\s+local\s+variable"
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
                    with open(path, "r", encoding="utf-8", errors="ignore") as f:
                        lines = f.readlines()[-60:]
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

    # 2. Check systemd services if systemctl is available
    if shutil.which("systemctl"):
        for svc in ["betsy-web", "betsy-autopull", "betsy-tunnel", "betsy-slack-listener"]:
            try:
                out = subprocess.check_output(
                    ["systemctl", "is-active", svc],
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=3
                ).strip()
                data["services"][svc] = out
            except subprocess.CalledProcessError as cpe:
                data["services"][svc] = cpe.output.strip() or "failed"
            except Exception:
                data["services"][svc] = "unknown"

    # 3. Check journalctl for betsy-web failures in last 16m (covers full 15m vsin-cron cycle)
    if shutil.which("journalctl"):
        try:
            out = subprocess.check_output(
                ["journalctl", "-u", "betsy-web", "--since", "16 minutes ago", "--no-pager"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5
            )
            for line in out.splitlines():
                clean_line = re.sub(r'^[A-Z][a-z]{2}\s+\d+\s+\d+:\d+:\d+\s+[\w-]+\s+[\w.-]+\[\d+\]:\s*', '', line).strip()
                if _is_log_bug_or_error_line(clean_line):
                    sig = _normalize_log_error_signature(clean_line)
                    if sig not in seen_web_sigs and len(data["web_errors"]) < 5:
                        seen_web_sigs.add(sig)
                        data["web_errors"].append(clean_line)
                        data["recent_errors"].append(f"[betsy-web] {clean_line}")
        except Exception:
            pass

    return data


def get_endpoint_metrics():
    """Pings local Django endpoints on port 8001 and records TTFB latency."""
    endpoints = [
        {"name": "admin_login", "url": "http://127.0.0.1:8001/admin/login/", "expected_status": 200},
        {"name": "root_redirect", "url": "http://127.0.0.1:8001/", "expected_status": 302},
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
                    "ok": status == ep["expected_status"],
                }
        except urllib.error.HTTPError as he:
            elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
            results[ep["name"]] = {
                "url": ep["url"],
                "status_code": he.code,
                "latency_ms": elapsed_ms,
                "ok": he.code == ep["expected_status"],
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


def evaluate_warnings(system, pg, cron_logs, endpoints, chrome_status=None):
    """Evaluates all metrics and identifies actionable warnings."""
    warnings = []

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

    # 3. Late alert warnings (Models finishing after game start)
    for la in pg.get("late_alerts_24h", []):
        warnings.append({
            "key": f"pipeline:late_alert:{la['game_id']}:{la['provider']}",
            "level": "warning",
            "category": "pipeline",
            "message": (
                f"🚨 LATE ALERT: {la['provider'].upper()} analysis for {la['sport']} "
                f"({la['home_team']} vs {la['away_team']}) completed {la['minutes_late']}m AFTER kickoff "
                f"(inference took {la['duration_sec']}s)."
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

    for err in cron_logs.get("web_errors", [])[:3]:
        norm_err = _normalize_log_error_signature(err)
        err_hash = hashlib.md5(norm_err.encode("utf-8")).hexdigest()[:10]
        warnings.append({
            "key": f"web:server_error:{err_hash}",
            "level": "warning",
            "category": "web",
            "message": f"WEB SERVER ERROR (betsy-web): {err}",
        })

    # 6. Web endpoint warnings
    for ep_name, res in endpoints.items():
        if not res["ok"]:
            warnings.append({
                "key": f"web:down:{ep_name}",
                "level": "critical",
                "category": "web",
                "message": f"CRITICAL: Web endpoint '{ep_name}' returned status {res['status_code']} ({res.get('error', 'unexpected')}).",
            })
        elif res["latency_ms"] > 2000.0:
            warnings.append({
                "key": f"web:slow:{ep_name}",
                "level": "warning",
                "category": "web",
                "message": f"⚠️ WEB LATENCY: Endpoint '{ep_name}' slow response time ({res['latency_ms']}ms).",
            })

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

    # 8. Unconfirmed 00:00:00 placeholder start times
    placeholder_games = pg.get("placeholder_start_times", [])
    if placeholder_games:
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
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
    except Exception as exc:
        print(f"[watchdog] Warning: Failed to trigger auto-heal for placeholder start times: {exc}", file=sys.stderr)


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

    Returns the number of tennis games archived.
    """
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


ALERT_COOLDOWN_SECONDS = 86400  # Each distinct issue posts to #betsy-knn at most once per 24h


def _short(text, limit=160):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _strip_leading_icon(text):
    """Avoid doubled icons like '⚠️ ⚠️' when the message already starts with one."""
    return re.sub(r"^(?:⚠️|🚨)\s*", "", text or "").strip()


def post_to_slack_if_new(warnings, dry_run=False):
    """
    Sends warnings to #betsy-knn with a 24h per-issue cooldown.

    - An issue (by stable key) is posted at most once every 24 hours.
    - Nothing is posted unless at least one issue is new (not alerted in the last 24h).
    - When a new alert does post, any other still-active issues that were already alerted
      are summarized in a compact "Still unresolved" section instead of being re-posted.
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

    # Format Slack message
    lines = ["*Betsy Health & Performance Alert* 🐕⚡"]
    for w in to_post:
        icon = "🚨" if w["level"] == "critical" else "⚠️"
        lines.append(f"{icon} {_strip_leading_icon(w['message'])}")

    if still_unresolved:
        lines.append("")
        lines.append(f"_Still unresolved ({len(still_unresolved)}, already alerted; muted up to 24h):_")
        for w, last_sent in still_unresolved[:10]:
            hrs = (now - last_sent) / 3600.0
            lines.append(f"• {_short(_strip_leading_icon(w['message']))} _(first alerted {hrs:.1f}h ago)_")
        if len(still_unresolved) > 10:
            lines.append(f"• …and {len(still_unresolved) - 10} more")

    msg = "\n".join(lines)

    if dry_run:
        print(f"[dry-run] Would post to #{SLACK_CHANNEL}:\n{msg}")
        return to_post

    # Dispatch via post_slack.py
    if os.path.isfile(POST_SLACK_PY):
        try:
            cmd = [sys.executable, POST_SLACK_PY, msg, SLACK_CHANNEL]
            res = subprocess.run(cmd, cwd=REPO_DIR, capture_output=True, text=True, timeout=15)
            if res.returncode == 0:
                print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Successfully posted alert to #{SLACK_CHANNEL}:\n{msg}")
            else:
                print(f"Failed to post to #{SLACK_CHANNEL}: {res.stderr or res.stdout}", file=sys.stderr)
        except Exception as exc:
            print(f"Exception posting to Slack: {exc}", file=sys.stderr)
    else:
        print(f"Warning: {POST_SLACK_PY} not found. Cannot send Slack alert.", file=sys.stderr)

    return to_post


def run_watchdog(cron_mode=True, dry_run=False):
    """Runs all health checks, persists summary, and dispatches alerts."""
    start_time = datetime.now(timezone.utc)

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

    # Tennis placeholders that no start-time source can resolve -> archive_unlinked_tennis.py
    tennis_archived = 0
    if cron_mode and pg.get("status") == "ok" and not upgrade_in_progress:
        tennis_archived = resolve_unfindable_tennis_placeholders(pg, dry_run=dry_run)

    warnings = (
        []
        if upgrade_in_progress
        else evaluate_warnings(system, pg, cron_logs, endpoints, chrome_status=chrome_status)
    )

    dispatched = []
    if cron_mode and not upgrade_in_progress:
        dispatched = post_to_slack_if_new(warnings, dry_run=dry_run)

    summary = {
        "timestamp": start_time.isoformat(),
        "status": "critical" if any(w["level"] == "critical" for w in warnings) else ("warning" if warnings else "healthy"),
        "system": system,
        "postgres": pg,
        "cron_and_logs": cron_logs,
        "endpoints": endpoints,
        "chrome_status": chrome_status,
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
    lines.append("#### 3. Cron Loops & Services")
    svcs = cron.get("services", {})
    if svcs:
        svc_parts = [f"`{k}`: {v}" for k, v in svcs.items()]
        lines.append(f"- **Services:** {', '.join(svc_parts)}")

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

    # 4. Web Endpoint Performance
    lines.append("#### 4. Web Endpoint Health")
    for name, ep in eps.items():
        status_sym = "✅" if ep.get("ok") else "❌"
        lines.append(f"- **{name}:** {status_sym} Status {ep.get('status_code', 'N/A')} ({ep.get('latency_ms', 0)}ms)")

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
    parser.add_argument("--json", action="store_true", default=False, help="Print raw telemetry JSON")
    parser.add_argument("--dry-run", action="store_true", default=False, help="Simulate without posting to Slack")
    parser.add_argument("--test-slack", action="store_true", default=False, help="Send a test alert to #betsy-knn")
    parser.add_argument("--clear-late-alerts", action="store_true", default=False, help="Clear recorded late alert warnings from state")
    parser.add_argument("--clean-chrome", action="store_true", default=False, help="Clean up leftover orphaned Chrome processes")
    parser.add_argument("--check-chrome", action="store_true", default=False, help="Check Chrome debugger on port 9222 and restore if down")

    args = parser.parse_args()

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

    summary = run_watchdog(cron_mode=cron_mode, dry_run=args.dry_run)

    if args.json:
        print(json.dumps(summary, indent=2))
    elif summary_mode:
        print(format_executive_summary(summary))


if __name__ == "__main__":
    main()
