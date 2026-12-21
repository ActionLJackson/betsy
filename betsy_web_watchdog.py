#!/usr/bin/env python3
"""
betsy_web_watchdog.py

Dedicated Website, SQL Latency & Morning Slack Reports Watchdog for Betsy.
Separated from the scraper/pipeline watchdog (betsy_watchdog.py) so website health,
database query latency, and daily morning Slack reports run independently of scraper crons.

Responsibilities:
1. Website Health & Endpoint Latency:
   - Pings local Django / Gunicorn endpoints on port 8001 (/, /admin/login/, /api/ops/status/)
     and records TTFB latency in ms.
   - Scans Gunicorn error logs (/tmp/betsy_web_error.log) and systemd betsy-web journal
     for unhandled exceptions, 500s, and SQL/runtime bugs.
   - Checks Cloudflare tunnel (cloudflared) process health.
2. PostgreSQL Latency & Lock Monitoring:
   - Measures TCP + auth connection latency (connect_latency_ms).
   - Measures round-trip SQL ping latency (SELECT 1 -> ping_latency_ms).
   - Measures board index query latency on sports.data (board_query_latency_ms).
   - Monitors active/idle connections, slow active queries (>15s), and stuck
     'idle in transaction' locks (>60s).
3. Morning Slack Reports & Yesterday Score Finalization:
   - Automatically triggers daily morning Slack reports (morning_alert_summary.py,
     plus yesterday score grading via update_live_scores.py --yesterday --no-agy)
     once each morning (7:00 AM - 7:45 AM EST, or on-demand via --force-morning-reports),
     guarded by a daily completion marker (/tmp/betsy_morning_slack_report_last_date.txt).
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
EASTERN_TZ = ZoneInfo("America/New_York")
WEB_SUMMARY_FILE = os.path.join(REPO_DIR, "web_health_summary.json")
MAIN_SUMMARY_FILE = os.path.join(REPO_DIR, "health_summary.json")
WEB_STATE_FILE = os.path.join(REPO_DIR, "web_watchdog_state.json")
MORNING_REPORT_MARKER_FILE = "/tmp/betsy_morning_slack_report_last_date.txt"
MORNING_REPORT_LOCK_FILE = "/tmp/betsy_morning_slack_report.lock"
GUNICORN_ERROR_LOG = "/tmp/betsy_web_error.log"
POST_SLACK_PY = os.path.join(REPO_DIR, "post_slack.py")
SLACK_CHANNEL = os.environ.get("BETSY_WATCHDOG_CHANNEL", "betsy-watchfrog")
ALERT_COOLDOWN_SECONDS = 86400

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


def _normalize_log_error_signature(err_msg: str) -> str:
    sig = re.sub(r"\b(for\s+game|game_id=|game\s+#?)\s*\d+\b", r"\1 <ID>", err_msg or "", flags=re.IGNORECASE)
    sig = re.sub(r"\[\d+/\d+\]\s*ID\s*\d+", "[N/M] ID <ID>", sig)
    return sig.strip()


def _is_log_bug_or_error_line(clean_line: str) -> bool:
    if not clean_line:
        return False
    lower = clean_line.lower()
    if clean_line.startswith("LINE ") or clean_line == "^":
        return False
    if "127.0.0.1" in clean_line and any(p in clean_line for p in ("8931", "8932", "8933", "9222")):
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


def get_sql_latency_and_db_metrics() -> dict:
    """
    Measures PostgreSQL connection latency, ping query latency, board query latency,
    connection counts, and active slow queries / idle-in-transaction locks.
    """
    data = {
        "status": "unknown",
        "error": None,
        "connect_latency_ms": None,
        "ping_latency_ms": None,
        "board_query_latency_ms": None,
        "total_connections": 0,
        "active_connections": 0,
        "idle_connections": 0,
        "long_running_queries": [],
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
        t0 = time.perf_counter()
        raw_dsn = (os.getenv("SPORTS_DB_DSN") or os.getenv("DATABASE_URL") or "").strip()
        if raw_dsn:
            conn = psycopg2.connect(raw_dsn, connect_timeout=5)
        else:
            conn = psycopg2.connect(
                dbname=os.getenv("POSTGRES_DB", "sports"),
                user=os.getenv("POSTGRES_USER", "postgres"),
                host=os.getenv("POSTGRES_HOST", "localhost"),
                port=int(os.getenv("POSTGRES_PORT", 5432)),
                connect_timeout=5,
            )
        data["connect_latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        cur = conn.cursor(cursor_factory=psycopg2.extras.DictCursor)
        data["status"] = "ok"

        # 1. Ping query latency (SELECT 1) & check if read-only standby replica
        t_ping = time.perf_counter()
        cur.execute("SELECT 1, pg_is_in_recovery();")
        ping_row = cur.fetchone()
        data["ping_latency_ms"] = round((time.perf_counter() - t_ping) * 1000.0, 2)
        data["is_read_only_replica"] = bool(ping_row[1]) if ping_row and len(ping_row) > 1 else False

        # 2. Board query latency (representative sports.data query for today's slate)
        t_board = time.perf_counter()
        cur.execute(
            """
            SELECT count(*), max(modified_at)
            FROM sports.data
            WHERE date >= CURRENT_DATE
              AND date < CURRENT_DATE + INTERVAL '2 days';
            """
        )
        cur.fetchone()
        data["board_query_latency_ms"] = round((time.perf_counter() - t_board) * 1000.0, 2)

        # 3. Connection states
        cur.execute("SELECT state, count(*) FROM pg_stat_activity GROUP BY state;")
        for row in cur.fetchall():
            state = row["state"] or "idle"
            count = row["count"]
            data["total_connections"] += count
            if state == "active":
                data["active_connections"] += count
            else:
                data["idle_connections"] += count

        # 4. Long-running queries (>15s active, >60s idle in transaction)
        cur.execute(
            """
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
            """
        )
        for row in cur.fetchall():
            data["long_running_queries"].append({
                "pid": row["pid"],
                "duration_sec": float(row["duration_sec"] or 0),
                "state": row["state"],
                "query": row["query_snippet"],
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


def get_website_endpoints_and_log_metrics() -> dict:
    """
    Checks local Django/Gunicorn HTTP endpoints on port 8001, checks Gunicorn & cloudflared
    processes, and scans web error logs for exceptions.
    """
    endpoints = [
        {"name": "admin_login", "url": "http://127.0.0.1:8001/admin/login/", "expected_status": 200},
        {"name": "root_redirect", "url": "http://127.0.0.1:8001/", "expected_status": 302},
        {"name": "ops_status", "url": "http://127.0.0.1:8001/api/ops/status/", "expected_status": 200},
    ]
    ep_results = {}

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect)

    for ep in endpoints:
        start = time.perf_counter()
        try:
            req = urllib.request.Request(ep["url"], headers={"User-Agent": "betsy-web-watchdog/1.0"})
            with opener.open(req, timeout=4) as resp:
                elapsed_ms = round((time.perf_counter() - start) * 1000.0, 1)
                status = resp.getcode()
                ep_results[ep["name"]] = {
                    "url": ep["url"],
                    "status_code": status,
                    "latency_ms": elapsed_ms,
                    "ok": status == ep["expected_status"],
                }
        except urllib.error.HTTPError as he:
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 1)
            ep_results[ep["name"]] = {
                "url": ep["url"],
                "status_code": he.code,
                "latency_ms": elapsed_ms,
                "ok": he.code == ep["expected_status"],
            }
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 1)
            ep_results[ep["name"]] = {
                "url": ep["url"],
                "status_code": 0,
                "latency_ms": elapsed_ms,
                "ok": False,
                "error": str(exc),
            }

    # Process checks (gunicorn & cloudflared)
    from venv_python import is_cloudflare_paused
    cf_paused = is_cloudflare_paused()
    processes = {"gunicorn": False, "cloudflared": False, "cloudflared_paused": cf_paused}
    try:
        ps_out = subprocess.check_output(["ps", "aux"], text=True, timeout=5)
        processes["gunicorn"] = "gunicorn" in ps_out and "8001" in ps_out
        processes["cloudflared"] = (not cf_paused) and ("cloudflared" in ps_out and "tunnel" in ps_out)
    except Exception:
        pass

    # Web error log checks (/tmp/betsy_web_error.log and journalctl -u betsy-web)
    web_errors = []
    seen_web_sigs = set()
    now = time.time()

    if os.path.isfile(GUNICORN_ERROR_LOG):
        try:
            age_min = (now - os.path.getmtime(GUNICORN_ERROR_LOG)) / 60.0
            if age_min <= 20.0:
                with open(GUNICORN_ERROR_LOG, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f.readlines()[-80:]:
                        clean_line = line.strip()
                        if _is_log_bug_or_error_line(clean_line):
                            sig = _normalize_log_error_signature(clean_line)
                            if sig not in seen_web_sigs and len(web_errors) < 5:
                                seen_web_sigs.add(sig)
                                web_errors.append(clean_line)
        except Exception:
            pass

    if shutil.which("journalctl"):
        try:
            out = subprocess.check_output(
                ["journalctl", "-u", "betsy-web", "--since", "16 minutes ago", "--no-pager"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
            )
            for line in out.splitlines():
                clean_line = re.sub(
                    r"^[A-Z][a-z]{2}\s+\d+\s+\d+:\d+:\d+\s+[\w-]+\s+[\w.-]+\[\d+\]:\s*", "", line
                ).strip()
                if _is_log_bug_or_error_line(clean_line):
                    sig = _normalize_log_error_signature(clean_line)
                    if sig not in seen_web_sigs and len(web_errors) < 5:
                        seen_web_sigs.add(sig)
                        web_errors.append(clean_line)
        except Exception:
            pass

    return {
        "endpoints": ep_results,
        "processes": processes,
        "web_errors": web_errors,
    }


def is_morning_report_window(now_est: datetime | None = None) -> bool:
    """
    Returns True between 7:10 AM and 7:50 AM Eastern Time (giving the Primary DB on Mac Studio
    time at 7:00 AM to finalize & replicate yesterday's scores and grades to any read-only standby).
    """
    now_est = now_est or datetime.now(EASTERN_TZ)
    return now_est.hour == 7 and 10 <= now_est.minute <= 50


def has_morning_report_run_today(now_est: datetime | None = None, marker_file: str = MORNING_REPORT_MARKER_FILE) -> bool:
    now_est = now_est or datetime.now(EASTERN_TZ)
    today_str = now_est.strftime("%Y-%m-%d")
    if not os.path.isfile(marker_file):
        return False
    try:
        return Path(marker_file).read_text(encoding="utf-8").strip() == today_str
    except Exception:
        return False


def run_morning_slack_reports(force: bool = False, dry_run: bool = False) -> dict:
    """
    Executes the read-only daily morning Slack reports (`morning_alert_summary.py`).
    Note: Score finalization & DB grading writes (`update_live_scores.py --yesterday`)
    run at 7:00 AM on the Primary read-write PostgreSQL node (Mac Studio via `run_all.py`)
    and stream-replicate to the read-only replica before `morning_alert_summary.py` runs.
    """
    now_est = datetime.now(EASTERN_TZ)
    today_str = now_est.strftime("%Y-%m-%d")
    result = {
        "date": today_str,
        "triggered": False,
        "already_ran_today": False,
        "morning_summary_ran": False,
        "error": None,
    }

    if not force:
        if has_morning_report_run_today(now_est):
            result["already_ran_today"] = True
            return result
        if not is_morning_report_window(now_est):
            return result

    import fcntl
    lock_fd = None
    try:
        lock_fd = open(MORNING_REPORT_LOCK_FILE, "w", encoding="utf-8")
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        result["error"] = "Morning Slack report is already running in another process"
        return result
    except Exception:
        pass

    try:
        result["triggered"] = True
        env = os.environ.copy()

        # 1. Run fast, deterministic #goldmine-props daily record update FIRST (never blocked by LLM timeouts)
        morning_summary_script = os.path.join(REPO_DIR, "morning_alert_summary.py")
        if os.path.isfile(morning_summary_script):
            summary_log = os.path.join(REPO_DIR, "morning_alert_summary.log")
            gm_cmd = [sys.executable, "-u", morning_summary_script, "--goldmine-only"]
            if dry_run:
                gm_cmd.append("--dry-run")
            try:
                with open(summary_log, "a", encoding="utf-8") as f:
                    subprocess.run(
                        gm_cmd,
                        stdout=f,
                        stderr=subprocess.STDOUT,
                        cwd=REPO_DIR,
                        env=env,
                        timeout=120,
                        check=False,
                    )
            except Exception as gm_exc:
                print(f"[web-watchdog] #goldmine-props daily recap warning: {gm_exc}", flush=True)

            # 2. Run full morning_alert_summary.py (remaining sports, Chao, live recaps)
            print("📊 [web-watchdog] Running morning Slack alert recap & post-mortem summary (read-only safe)...", flush=True)
            summary_cmd = [sys.executable, "-u", morning_summary_script]
            if dry_run:
                summary_cmd.append("--dry-run")
            with open(summary_log, "a", encoding="utf-8") as f:
                res = subprocess.run(
                    summary_cmd,
                    stdout=f,
                    stderr=subprocess.STDOUT,
                    cwd=REPO_DIR,
                    env=env,
                    timeout=600,
                    check=False,
                )
            result["morning_summary_ran"] = (res.returncode == 0)

        if not dry_run and result["morning_summary_ran"]:
            Path(MORNING_REPORT_MARKER_FILE).write_text(today_str, encoding="utf-8")
    except Exception as exc:
        result["error"] = str(exc)
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                lock_fd.close()
            except Exception:
                pass

    return result


def evaluate_web_and_sql_warnings(sql_metrics: dict, web_metrics: dict) -> list[dict]:
    warnings = []

    # 1. SQL connection & latency warnings
    if sql_metrics.get("status") != "ok":
        warnings.append({
            "key": "db:down",
            "level": "critical",
            "category": "database",
            "message": f"CRITICAL: PostgreSQL connection failed: {sql_metrics.get('error')}",
        })
    else:
        conn_ms = sql_metrics.get("connect_latency_ms") or 0.0
        board_ms = sql_metrics.get("board_query_latency_ms") or 0.0
        if conn_ms > 500.0:
            warnings.append({
                "key": "db:high_connect_latency",
                "level": "warning",
                "category": "database",
                "message": f"⚠️ SQL CONNECT LATENCY: PostgreSQL connection took {conn_ms}ms (>500ms threshold).",
            })
        if board_ms > 1000.0:
            warnings.append({
                "key": "db:high_query_latency",
                "level": "warning",
                "category": "database",
                "message": f"⚠️ SQL QUERY LATENCY: Board query on sports.data took {board_ms}ms (>1000ms threshold).",
            })

        for lq in sql_metrics.get("long_running_queries", []):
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

    # 2. Web endpoint & server error warnings
    for ep_name, res in (web_metrics.get("endpoints") or {}).items():
        if not res.get("ok"):
            warnings.append({
                "key": f"web:down:{ep_name}",
                "level": "critical",
                "category": "web",
                "message": f"CRITICAL: Web endpoint '{ep_name}' returned status {res.get('status_code')} ({res.get('error', 'unexpected')}).",
            })
        elif (res.get("latency_ms") or 0.0) > 2000.0:
            warnings.append({
                "key": f"web:slow:{ep_name}",
                "level": "warning",
                "category": "web",
                "message": f"⚠️ WEB LATENCY: Endpoint '{ep_name}' slow response time ({res.get('latency_ms')}ms).",
            })

    for err in (web_metrics.get("web_errors") or [])[:3]:
        norm_err = _normalize_log_error_signature(err)
        err_hash = hashlib.md5(norm_err.encode("utf-8")).hexdigest()[:10]
        warnings.append({
            "key": f"web:server_error:{err_hash}",
            "level": "warning",
            "category": "web",
            "message": f"WEB SERVER ERROR (betsy-web): {err}",
        })

    return warnings


def load_state() -> dict:
    if os.path.isfile(WEB_STATE_FILE):
        try:
            with open(WEB_STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"sent_warnings": {}}


def save_state(state: dict) -> None:
    try:
        with open(WEB_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception as exc:
        print(f"[web-watchdog] Error saving state: {exc}", file=sys.stderr)


def format_layman_web_warning(w: dict) -> str:
    """Translates technical web/SQL watchdog warnings into plain English for #betsy-watchfrog."""
    key = str(w.get("key") or "")
    if key == "db:down":
        return (
            "Betsy's database is briefly reconnecting — the board should be back up shortly. "
            "If you're making a big bet right now, check the numbers manually."
        )
    if key.startswith("web:down:"):
        return "The Betsy website is briefly unreachable right now — we should have it back online shortly."
    if key.startswith(("web:slow:", "db:high_", "db:active_query:", "db:idle_tx:")):
        return "The Betsy website is loading a little slower than usual right now due to heavy background updates — it should speed back up shortly."
    if key.startswith("web:server_error:"):
        return "A page on the Betsy website hit a temporary glitch — we've logged it and are looking into it."
    return "Betsy hit a brief website hiccup and should be back to normal shortly."


def post_to_slack_if_new(warnings: list[dict], dry_run: bool = False) -> list[dict]:
    if not warnings:
        return []

    state = load_state()
    sent_map = state.setdefault("sent_warnings", {})
    now = time.time()

    to_post = []
    for w in warnings:
        key = w["key"]
        last_sent = sent_map.get(key, 0)
        if (now - last_sent) > ALERT_COOLDOWN_SECONDS:
            to_post.append(w)
            sent_map[key] = now

    if not to_post:
        return []

    if not dry_run:
        state["sent_warnings"] = {k: v for k, v in sent_map.items() if (now - v) < 172800}
        save_state(state)

    lines = ["🐸 *Betsy Status Update*"]
    seen_layman = set()
    for w in to_post:
        layman_txt = format_layman_web_warning(w)
        if layman_txt in seen_layman:
            continue
        seen_layman.add(layman_txt)
        icon = "🚨" if w["level"] == "critical" else "⚠️"
        lines.append(f"{icon} {layman_txt}")

    msg = "\n".join(lines)
    if dry_run:
        print(f"[dry-run] Would post to #{SLACK_CHANNEL}:\n{msg}")
        return to_post

    if os.path.isfile(POST_SLACK_PY):
        try:
            from venv_python import resolve_venv_python
            subprocess.run(
                [resolve_venv_python(REPO_DIR), POST_SLACK_PY, msg, SLACK_CHANNEL],
                cwd=REPO_DIR,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except Exception as exc:
            print(f"[web-watchdog] Exception posting to Slack: {exc}", file=sys.stderr)

    return to_post


def run_web_watchdog(
    cron_mode: bool = True,
    dry_run: bool = False,
    run_morning: bool = True,
    force_morning_reports: bool = False,
) -> dict:
    start_time = datetime.now(timezone.utc)
    sql_metrics = get_sql_latency_and_db_metrics()
    web_metrics = get_website_endpoints_and_log_metrics()

    morning_report_status = {"triggered": False, "already_ran_today": has_morning_report_run_today()}
    if run_morning or force_morning_reports:
        morning_report_status = run_morning_slack_reports(force=force_morning_reports, dry_run=dry_run)

    warnings = evaluate_web_and_sql_warnings(sql_metrics, web_metrics)
    dispatched = []
    if cron_mode:
        dispatched = post_to_slack_if_new(warnings, dry_run=dry_run)

    summary = {
        "timestamp": start_time.isoformat(),
        "status": "critical" if any(w["level"] == "critical" for w in warnings) else ("warning" if warnings else "healthy"),
        "sql_latency": sql_metrics,
        "web": web_metrics,
        "morning_reports": morning_report_status,
        "active_warnings": warnings,
        "dispatched_alerts": [w["key"] for w in dispatched],
    }

    try:
        with open(WEB_SUMMARY_FILE, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
    except Exception:
        pass

    # Merge web & SQL latency snapshot into health_summary.json if present
    if os.path.isfile(MAIN_SUMMARY_FILE):
        try:
            with open(MAIN_SUMMARY_FILE, "r", encoding="utf-8") as f:
                main_data = json.load(f)
            if isinstance(main_data, dict):
                main_data["endpoints"] = web_metrics.get("endpoints", {})
                main_data["sql_latency"] = {
                    "connect_latency_ms": sql_metrics.get("connect_latency_ms"),
                    "ping_latency_ms": sql_metrics.get("ping_latency_ms"),
                    "board_query_latency_ms": sql_metrics.get("board_query_latency_ms"),
                }
                main_data["morning_reports"] = morning_report_status
                with open(MAIN_SUMMARY_FILE, "w", encoding="utf-8") as f:
                    json.dump(main_data, f, indent=2)
        except Exception:
            pass

    return summary


def format_web_summary(summary: dict) -> str:
    status_icon = {
        "healthy": "🟢 Healthy",
        "warning": "🟡 Warning",
        "critical": "🔴 Critical Attention Required",
    }.get(summary.get("status", "healthy"), "⚪ Unknown")

    sql_m = summary.get("sql_latency", {})
    web_m = summary.get("web", {})
    eps = web_m.get("endpoints", {})
    procs = web_m.get("processes", {})
    mr = summary.get("morning_reports", {})
    warnings = summary.get("active_warnings", [])

    cf_status_str = (
        "⏸️ Paused (security hold)"
        if procs.get("cloudflared_paused")
        else ("🟢 Running" if procs.get("cloudflared") else "🔴 Stopped")
    )
    lines = [
        f"### {status_icon} — Betsy Website, SQL Latency & Morning Reports Watchdog",
        f"**Checked at:** {summary.get('timestamp', 'N/A')}",
        "",
        "#### 1. Website & Tunnel Health",
        f"- **Gunicorn (127.0.0.1:8001):** {'🟢 Running' if procs.get('gunicorn') else '🔴 Stopped'}",
        f"- **Cloudflared Tunnel (betsy-app):** {cf_status_str}",
    ]
    for name, ep in eps.items():
        sym = "✅" if ep.get("ok") else "❌"
        lines.append(f"- **Endpoint `{name}`:** {sym} Status {ep.get('status_code', 'N/A')} ({ep.get('latency_ms', 0)}ms)")

    web_errors = web_m.get("web_errors", [])
    if web_errors:
        lines.append(f"- ⚠️ **Recent Web Server Exceptions ({len(web_errors)}):**")
        for err in web_errors[:3]:
            lines.append(f"  • {err}")
    else:
        lines.append("- **Web Error Logs:** ✅ Clean (0 unhandled web exceptions)")

    lines.extend([
        "",
        "#### 2. PostgreSQL Latency & Connections",
        f"- **DB Status:** {sql_m.get('status', 'unknown')} | **Connect Latency:** {sql_m.get('connect_latency_ms', 'N/A')}ms | **Ping (`SELECT 1`):** {sql_m.get('ping_latency_ms', 'N/A')}ms | **Board Query:** {sql_m.get('board_query_latency_ms', 'N/A')}ms",
        f"- **Connections:** {sql_m.get('total_connections', 0)} total ({sql_m.get('active_connections', 0)} active, {sql_m.get('idle_connections', 0)} idle)",
        f"- **Slow Queries / Idle Locks:** {len(sql_m.get('long_running_queries', []))} active",
        "",
        "#### 3. Morning Slack Reports",
        f"- **Today ({mr.get('date', 'N/A')}):** {'✅ Completed' if (mr.get('already_ran_today') or mr.get('morning_summary_ran')) else '⏳ Pending morning window'}",
    ])

    if warnings:
        lines.extend(["", "#### ⚠️ Active Warnings"])
        for w in warnings:
            lines.append(f"- {w['message']}")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Betsy Website, SQL Latency & Morning Slack Reports Watchdog")
    parser.add_argument("--cron", action="store_true", help="Run in scheduled cron mode with Slack alerting and morning report check")
    parser.add_argument("--summary", action="store_true", help="Print human-readable summary")
    parser.add_argument("--json", action="store_true", help="Print raw JSON output")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without posting to Slack")
    parser.add_argument("--no-morning-reports", action="store_true", help="Skip checking/running morning Slack reports")
    parser.add_argument("--force-morning-reports", action="store_true", help="Force running morning Slack reports now")
    args = parser.parse_args()

    summary_mode = args.summary or (not args.cron and not args.json and not args.force_morning_reports)
    cron_mode = args.cron or args.force_morning_reports or not summary_mode

    summary = run_web_watchdog(
        cron_mode=cron_mode,
        dry_run=args.dry_run,
        run_morning=not args.no_morning_reports,
        force_morning_reports=args.force_morning_reports,
    )

    if args.json:
        print(json.dumps(summary, indent=2))
    elif summary_mode or args.force_morning_reports:
        print(format_web_summary(summary))


if __name__ == "__main__":
    main()
