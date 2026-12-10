import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import django
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.sessions.models import Session
from django.db import connection
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .middleware import (
    get_axes_client_ip,
    get_ddos_shield_snapshot,
    parse_browser_type,
    reset_ddos_shield_state,
)
from .views import is_admin_user, is_betsy_picks_visible

EASTERN_TZ = ZoneInfo("America/New_York")
STUDIO_TUNNEL_PORT = int(os.environ.get("STUDIO_OPS_TUNNEL_PORT", "18001"))

STUDIO_AGENTS_CATALOG = [
    {
        "label": "com.betsy.web",
        "title": "Gunicorn + 15m VSiN / run_all Scheduler",
        "schedule": "KeepAlive + 15m cron",
        "log_key": "web_stdout",
        "log_name": "/tmp/betsy_web_stdout.log",
    },
    {
        "label": "com.betsy.playwright",
        "title": "Metal-GPU Playwright Cluster (8931, 8932, 8935, 8936, 8937)",
        "schedule": "KeepAlive (5 servers)",
        "log_key": "playwright",
        "log_name": "/tmp/betsy_playwright.log",
    },
    {
        "label": "com.betsy.bovada-playwright",
        "title": "Joe Bovada Playwright MCP (8938)",
        "schedule": "KeepAlive",
        "log_key": "bovada_playwright",
        "log_name": "/tmp/betsy_bovada_playwright.log",
    },
    {
        "label": "com.betsy.db-tunnel",
        "title": "Reverse SSH Tunnel (Mac PG:5432 -> Lightsail:15432)",
        "schedule": "KeepAlive",
        "log_key": "db_tunnel",
        "log_name": "/tmp/mac_to_betsy_db_tunnel.log",
    },
    {
        "label": "com.betsy.slack-listener",
        "title": "Slack Socket Mode Listener",
        "schedule": "KeepAlive",
        "log_key": "slack_listener",
        "log_name": "/tmp/betsy_slack_listener.log",
    },
    {
        "label": "com.betsy.prop-snipers",
        "title": "Pre-Tipoff Prop Snipers Guard (#goldmine / #propawinnabaego)",
        "schedule": "Every 10m (600s)",
        "log_key": "prop_snipers",
        "log_name": "/tmp/betsy_prop_snipers.log",
    },
    {
        "label": "com.betsy.watchdog",
        "title": "Pipeline & Scraper Health Watchdog",
        "schedule": "Every 15m (900s)",
        "log_key": "watchdog",
        "log_name": "betsy_watchdog.log",
    },
    {
        "label": "com.betsy.web-watchdog",
        "title": "Web, SQL Latency & 7 AM Morning Reports Watchdog",
        "schedule": "Every 15m (900s)",
        "log_key": "web_watchdog",
        "log_name": "betsy_web_watchdog.log",
    },
    {
        "label": "com.betsy.covers-backfill",
        "title": "Missing Covers Backfill (--days 14)",
        "schedule": "Daily 08:30 EST",
        "log_key": "covers_backfill",
        "log_name": "backfill_missing_covers.log",
    },
    {
        "label": "com.betsy.weekly-nfl",
        "title": "Weekly NFL Cycle",
        "schedule": "Tuesdays 09:00 EST",
        "log_key": "weekly_nfl",
        "log_name": "weekly_nfl.log",
    },
]

SCRAPER_LOGS_CATALOG = [
    ("web_stdout", "Master 15m Scheduler (betsy_web_stdout.log)", "/tmp/betsy_web_stdout.log", "studio"),
    ("web_error", "Gunicorn Error Log (betsy_web_error.log)", "/tmp/betsy_web_error.log", "studio"),
    ("bootstrap_tabs", "7 AM DK/Circa Tab Bootstrap (view=all)", "{repo}/bootstrap_dk_circa_tabs.log", "studio"),
    ("dk_circa", "DK & Circa Browser Splits", "{repo}/update_dk_circa_browser.log", "studio"),
    ("dk_props", "DK Prop Differentials", "{repo}/update_dk_prop_splits.log", "studio"),
    ("pikkit_refresh", "Pikkit Event Refresher", "{repo}/pikkit_refresh_event.log", "studio"),
    ("playerprops", "PlayerProps Splits & 12 AM Resolver", "{repo}/update_playerprops_splits.log", "studio"),
    ("sbd_all", "SportsBettingDime Consensus Splits", "{repo}/monitor_sbd_all.log", "studio"),
    ("live_scores", "Live Scores & In-Play Grading", "{repo}/update_live_scores.log", "studio"),
    ("nba_live", "NBA Live Shot Quality Scanner", "{repo}/betsy_nba_live_scanner.log", "studio"),
    ("nhl_live", "NHL Live Intermission Scanner", "{repo}/betsy_nhl_live_scanner.log", "studio"),
    ("monitor_chao", "Dr. Chao / SICScore Monitor", "{repo}/monitor_chao.log", "studio"),
    ("sicscore_gt", "SICScore Gametime Health Grades", "{repo}/update_sicscore_gametime.log", "studio"),
    ("monitor_jd", "JD NHL Consensus Monitor", "{repo}/monitor_jd.log", "studio"),
    ("start_times", "Game Start Times Sync", "{repo}/update_game_start_times.log", "studio"),
    ("playwright", "Playwright Metal Cluster", "/tmp/betsy_playwright.log", "studio"),
    ("bovada_playwright", "Bovada Playwright (8938)", "/tmp/betsy_bovada_playwright.log", "studio"),
    ("db_tunnel", "Mac -> Lightsail Reverse DB Tunnel", "/tmp/mac_to_betsy_db_tunnel.log", "studio"),
    ("slack_listener", "Slack Socket Mode Listener", "/tmp/betsy_slack_listener.log", "studio"),
    ("prop_snipers", "10m Prop Snipers Guard", "/tmp/betsy_prop_snipers.log", "studio"),
    ("watchdog", "Mac Studio Pipeline Watchdog", "{repo}/betsy_watchdog.log", "studio"),
    ("web_watchdog", "Mac Studio Web Watchdog", "{repo}/betsy_web_watchdog.log", "studio"),
    ("covers_backfill", "Daily Covers Backfill", "{repo}/backfill_missing_covers.log", "studio"),
    ("weekly_nfl", "Weekly NFL Cycle", "{repo}/weekly_nfl.log", "studio"),
    ("lightsail_web_journal", "Lightsail Gunicorn Journal (betsy-web)", "@journal:betsy-web", "lightsail"),
    ("lightsail_watchdog", "Lightsail 5m Watchdog (watchdog.log)", "{repo}/watchdog.log", "lightsail"),
]


def _repo_dir() -> Path:
    return Path(settings.BASE_DIR).resolve().parent


def _is_mac_studio() -> bool:
    return sys.platform == "darwin"


def _make_node_sig(ts_str: str) -> str:
    secret = (settings.SECRET_KEY or "betsy-ops").encode("utf-8")
    return hmac.new(secret, f"betsy-ops-node:{ts_str}".encode("utf-8"), hashlib.sha256).hexdigest()


def _verify_node_sig(request) -> bool:
    remote = (request.META.get("REMOTE_ADDR") or "").strip()
    if remote not in ("127.0.0.1", "::1"):
        return False
    ts_str = (request.headers.get("X-Betsy-Ops-Ts") or "").strip()
    sig = (request.headers.get("X-Betsy-Ops-Sig") or "").strip()
    if not ts_str or not sig or not ts_str.isdigit():
        return False
    if abs(int(time.time()) - int(ts_str)) > 90:
        return False
    expected = _make_node_sig(ts_str)
    return hmac.compare_digest(sig, expected)


def _fetch_from_studio_tunnel(params: dict, timeout: float = 4.5) -> dict | None:
    from venv_python import is_standalone_mode
    if is_standalone_mode():
        return None
    ts_str = str(int(time.time()))
    sig = _make_node_sig(ts_str)
    qs = urllib.parse.urlencode(params)
    url = f"http://127.0.0.1:{STUDIO_TUNNEL_PORT}/betsy/api/ops/studio-node/?{qs}"
    req = urllib.request.Request(
        url,
        headers={
            "X-Betsy-Ops-Ts": ts_str,
            "X-Betsy-Ops-Sig": sig,
            "Host": "127.0.0.1",
            "User-Agent": "betsy-ops-proxy/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return {"ok": False, "tunnel_error": str(exc)}


def _post_to_studio_tunnel(params: dict, body: dict | None = None, timeout: float = 6.0) -> dict | None:
    ts_str = str(int(time.time()))
    sig = _make_node_sig(ts_str)
    qs = urllib.parse.urlencode(params)
    url = f"http://127.0.0.1:{STUDIO_TUNNEL_PORT}/betsy/api/ops/studio-node/?{qs}"
    payload = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "X-Betsy-Ops-Ts": ts_str,
            "X-Betsy-Ops-Sig": sig,
            "Host": "127.0.0.1",
            "Content-Type": "application/json",
            "User-Agent": "betsy-ops-proxy/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return {"ok": False, "tunnel_error": str(exc)}


def _get_local_vsin_control_state() -> dict:
    repo = _repo_dir()
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    paused = False
    tripwire_active = False
    tripwire_reason = ""
    try:
        from vsin_captcha_guard import get_tripwire_state, read_vsin_paused_flag
        paused = read_vsin_paused_flag(repo_dir=repo)
        tw = get_tripwire_state()
        if tw:
            tripwire_active = True
            tripwire_reason = str(tw.get("reason") or "CAPTCHA challenge detected")
    except Exception:
        paused = str(os.getenv("VSIN_PAUSED") or "").strip().lower() in ("1", "true", "yes")
    return {
        "vsin_paused": paused,
        "vsin_env_value": "1" if paused else "0",
        "vsin_tripwire_active": tripwire_active,
        "vsin_tripwire_reason": tripwire_reason,
    }


def _apply_local_vsin_control(paused: bool, trigger_refresh: bool = False) -> dict:
    repo = _repo_dir()
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    from vsin_captcha_guard import set_vsin_paused_flag

    res = set_vsin_paused_flag(paused=paused, repo_dir=repo)
    refresh_pid = None
    refresh_error = ""
    if trigger_refresh and not paused:
        script = repo / "update_dk_circa_browser.py"
        if script.is_file():
            venv_py = repo / ".venv" / "bin" / "python"
            py_bin = str(venv_py) if venv_py.is_file() else sys.executable
            log_path = repo / "update_dk_circa_browser.log"
            child_env = os.environ.copy()
            child_env["VSIN_PAUSED"] = "0"
            try:
                log_fh = open(log_path, "a", encoding="utf-8")
                proc = subprocess.Popen(
                    [py_bin, str(script)],
                    cwd=str(repo),
                    env=child_env,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                refresh_pid = proc.pid
            except Exception as exc:
                refresh_error = str(exc)
    return {
        "ok": True,
        **res,
        "refresh_started": bool(refresh_pid),
        "refresh_pid": refresh_pid,
        "refresh_error": refresh_error,
    }


def _format_age(mtime: float | None) -> str:
    if not mtime:
        return "—"
    delta = max(0.0, time.time() - mtime)
    if delta < 60:
        return f"{int(delta)}s ago"
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 86400:
        return f"{delta / 3600:.1f}h ago"
    return f"{delta / 86400:.1f}d ago"


def _format_bytes(size: int | None) -> str:
    if size is None:
        return "—"
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.2f} MB"


def _collect_local_studio_status() -> dict:
    repo = _repo_dir()
    launchctl_map = {}
    if shutil.which("launchctl"):
        try:
            out = subprocess.check_output(["launchctl", "list"], text=True, timeout=3)
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 3:
                    pid_s, rc_s, lbl = parts[0].strip(), parts[1].strip(), parts[2].strip()
                    launchctl_map[lbl] = {"pid": pid_s, "rc": rc_s}
        except Exception:
            pass

    # Check active Playwright ports
    pw_ports = []
    if shutil.which("lsof"):
        try:
            l_out = subprocess.check_output(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"], text=True, timeout=3)
            for p in (8931, 8932, 8935, 8936, 8937, 8938):
                if f":{p} (LISTEN)" in l_out:
                    pw_ports.append(p)
        except Exception:
            pass

    agents = []
    for item in STUDIO_AGENTS_CATALOG:
        lbl = item["label"]
        info = launchctl_map.get(lbl)
        raw_log = item["log_name"]
        log_path = Path(raw_log) if raw_log.startswith("/") else (repo / raw_log)
        mtime = log_path.stat().st_mtime if log_path.is_file() else None
        size = log_path.stat().st_size if log_path.is_file() else None

        if info:
            pid_s, rc_s = info["pid"], info["rc"]
            if pid_s != "-":
                state = "active"
                badge = f"Active (PID {pid_s})"
            elif rc_s == "0":
                state = "loaded"
                badge = "Loaded (rc=0)"
            else:
                state = "error"
                badge = f"Exited (rc={rc_s})"
        else:
            state = "inactive"
            badge = "Unloaded"

        agents.append({
            **item,
            "state": state,
            "badge": badge,
            "log_age": _format_age(mtime),
            "log_size": _format_bytes(size),
            "full_path": str(log_path),
        })

    # Also gather scraper log freshness
    scraper_logs = []
    for key, title, path_tpl, node in SCRAPER_LOGS_CATALOG:
        if node != "studio":
            continue
        p = Path(path_tpl.format(repo=str(repo)))
        exists = p.is_file()
        mtime = p.stat().st_mtime if exists else None
        size = p.stat().st_size if exists else None
        scraper_logs.append({
            "log_key": key,
            "title": title,
            "path": str(p),
            "exists": exists,
            "age": _format_age(mtime),
            "size": _format_bytes(size),
            "mtime": mtime or 0,
        })

    vsin_ctrl = _get_local_vsin_control_state()

    return {
        "ok": True,
        "host": os.uname().nodename,
        "django_version": django.get_version(),
        "playwright_ports": pw_ports,
        "agents": agents,
        "scraper_logs": scraper_logs,
        **vsin_ctrl,
    }


def _read_local_log(log_key: str, max_lines: int = 250, query: str = "") -> dict:
    repo = _repo_dir()
    entry = next((x for x in SCRAPER_LOGS_CATALOG if x[0] == log_key), None)
    if not entry:
        return {"ok": False, "error": f"Unknown log key: {log_key}"}

    key, title, path_tpl, node = entry
    max_lines = max(20, min(int(max_lines or 250), 3000))
    query = (query or "").strip()

    if path_tpl.startswith("@journal:"):
        unit = path_tpl.split(":", 1)[1]
        if not shutil.which("journalctl"):
            return {"ok": False, "error": "journalctl is only available on Lightsail Linux host."}
        try:
            n_fetch = "2000" if query else str(max_lines)
            out = subprocess.check_output(
                ["journalctl", "-u", unit, "-n", n_fetch, "--no-pager"],
                stderr=subprocess.STDOUT,
                text=True,
                timeout=5,
            )
            all_lines = out.splitlines()
            if query:
                q_low = query.lower()
                matched = [ln for ln in all_lines if q_low in ln.lower()]
                lines = matched[-max_lines:]
                total_matched = len(matched)
            else:
                lines = all_lines[-max_lines:]
                total_matched = len(lines)
            return {
                "ok": True,
                "log_key": key,
                "title": title,
                "path": f"journalctl -u {unit}",
                "node": node,
                "size": f"{len(out):,} chars",
                "age": "live",
                "lines": lines,
                "total_matched": total_matched,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    fpath = Path(path_tpl.format(repo=str(repo)))
    if not fpath.is_file():
        return {
            "ok": True,
            "log_key": key,
            "title": title,
            "path": str(fpath),
            "node": node,
            "size": "0 B",
            "age": "not created yet",
            "lines": [f"[Log file {fpath} is currently empty or has not been written yet.]"],
            "total_matched": 0,
        }

    stat = fpath.stat()
    # Read up to last 2.5 MB for fast searching/tailing without memory spikes
    max_bytes = 2_500_000 if query else min(stat.st_size, max(262_144, max_lines * 500))
    with open(fpath, "rb") as f:
        if stat.st_size > max_bytes:
            f.seek(stat.st_size - max_bytes)
            raw = f.read().decode("utf-8", errors="replace")
            all_lines = raw.splitlines()[1:]
        else:
            raw = f.read().decode("utf-8", errors="replace")
            all_lines = raw.splitlines()

    if query:
        try:
            rx = re.compile(query, re.IGNORECASE)
            matched = [ln for ln in all_lines if rx.search(ln)]
        except re.error:
            q_low = query.lower()
            matched = [ln for ln in all_lines if q_low in ln.lower()]
        lines = matched[-max_lines:]
        total_matched = len(matched)
    else:
        lines = all_lines[-max_lines:]
        total_matched = len(lines)

    return {
        "ok": True,
        "log_key": key,
        "title": title,
        "path": str(fpath),
        "node": node,
        "size": _format_bytes(stat.st_size),
        "age": _format_age(stat.st_mtime),
        "mtime": stat.st_mtime,
        "lines": lines,
        "total_matched": total_matched,
    }


def _collect_lightsail_or_local_services() -> list[dict]:
    items = []
    from venv_python import is_cloudflare_paused
    cf_paused = is_cloudflare_paused()
    if shutil.which("systemctl"):
        for unit, desc in (
            ("betsy-web", "Lightsail Gunicorn WSGI (betsy.gpt-bet.com)"),
            ("betsy-tunnel", "Cloudflare Tunnel (betsy-app)"),
            ("postgresql", "PostgreSQL 16 Logical Replica"),
            ("cron", "Lightsail Cron Daemon (5m Watchdog)"),
        ):
            if unit == "betsy-tunnel" and cf_paused:
                items.append({"unit": unit, "desc": desc, "state": "paused"})
                continue
            try:
                st = subprocess.check_output(
                    ["systemctl", "is-active", unit], stderr=subprocess.STDOUT, text=True, timeout=2
                ).strip()
            except Exception:
                st = "unknown"
            items.append({"unit": unit, "desc": desc, "state": st})
    try:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT subname, pid, received_lsn::text, latest_end_time FROM pg_stat_subscription LIMIT 1;"
            )
            row = cur.fetchone()
            if row:
                subname, pid, lsn, end_ts = row
                items.append({
                    "unit": f"pg_sub:{subname}",
                    "desc": f"PG Logical Subscription (LSN {lsn})",
                    "state": "active" if pid else "disconnected",
                })
            else:
                cur.execute("SELECT client_addr::text, state, sent_lsn::text FROM pg_stat_replication LIMIT 1;")
                rep = cur.fetchone()
                if rep:
                    items.append({
                        "unit": "pg_pub:betsy_data_pub",
                        "desc": f"PG Logical Publisher ({rep[1]}, LSN {rep[2]})",
                        "state": "active" if rep[1] == "streaming" else rep[1],
                    })
    except Exception:
        pass
    return items


def _collect_security_and_audit(request) -> dict:
    User = get_user_model()
    now = timezone.now()
    current_key = request.session.session_key or ""
    client_ip = get_axes_client_ip(request) or request.META.get("REMOTE_ADDR") or "unknown"

    # Load recent axes_accesslog entries for IP/UA correlation
    axes_logs = []
    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT username, ip_address, attempt_time, logout_time, COALESCE(user_agent, '')
                FROM public.axes_accesslog
                ORDER BY attempt_time DESC
                LIMIT 20
                """
            )
            for uname, ip_addr, att_ts, out_ts, ua in cur.fetchall():
                axes_logs.append({
                    "username": uname,
                    "ip_address": ip_addr or "local/cli",
                    "login_est": att_ts.astimezone(EASTERN_TZ).strftime("%Y-%m-%d %I:%M:%S %p EST") if att_ts else "—",
                    "logout_est": out_ts.astimezone(EASTERN_TZ).strftime("%Y-%m-%d %I:%M:%S %p EST") if out_ts else None,
                    "browser": parse_browser_type(ua) or "Browser",
                    "ua_short": (ua or "")[:72],
                })
    except Exception:
        pass

    active_sessions = []
    total_active_sessions = 0
    try:
        qs_active = Session.objects.filter(expire_date__gt=now).order_by("-expire_date")
        total_active_sessions = qs_active.count()
        for s in qs_active[:50]:
            decoded = s.get_decoded()
            uid = decoded.get("_auth_user_id")
            if not uid:
                continue
            u = User.objects.filter(pk=uid).first()
            uname = u.username if u else f"uid:{uid}"
            # Estimate session login time assuming 14-day SESSION_COOKIE_AGE
            age_sec = getattr(settings, "SESSION_COOKIE_AGE", 1209600)
            est_created = s.expire_date - timezone.timedelta(seconds=age_sec)
            active_sessions.append({
                "key_prefix": s.session_key[:8],
                "session_key": s.session_key,
                "is_current": s.session_key == current_key,
                "username": uname,
                "is_superuser": bool(u and u.is_superuser),
                "created_est": est_created.astimezone(EASTERN_TZ).strftime("%b %d, %I:%M %p EST"),
                "expires_est": s.expire_date.astimezone(EASTERN_TZ).strftime("%b %d, %I:%M %p"),
            })
    except Exception:
        pass

    recent_analyses = []
    try:
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT s.id::text, s.sports_data_id, s.selection_text, s.created_at, u.username
                FROM public.sports_gameanalysissnapshot s
                LEFT JOIN public.auth_user u ON u.id = s.requested_by_id
                ORDER BY s.created_at DESC
                LIMIT 12
                """
            )
            for sid, gid, sel_txt, created_at, uname in cur.fetchall():
                recent_analyses.append({
                    "id": sid,
                    "id_short": sid[:8],
                    "sports_data_id": gid,
                    "selection_text": sel_txt or f"Game #{gid}",
                    "created_est": created_at.astimezone(EASTERN_TZ).strftime("%b %d, %I:%M:%S %p EST") if created_at else "—",
                    "actor": uname if uname else "Automated Cron (check_starting_soon_alerts.py)",
                    "is_automated": not bool(uname),
                })
    except Exception:
        pass

    ddos_shield = get_ddos_shield_snapshot()
    guard_active_bans = 0
    try:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM sports_login_guard WHERE banned_until IS NOT NULL AND banned_until > %s",
                [datetime.utcnow()],
            )
            row = cur.fetchone()
            guard_active_bans = int(row[0] or 0) if row else 0
    except Exception:
        guard_active_bans = 0

    axes_active_lockouts = 0
    try:
        from axes.models import AccessAttempt
        limit = int(getattr(settings, "AXES_FAILURE_LIMIT", 4))
        axes_active_lockouts = AccessAttempt.objects.filter(failures_since_start__gte=limit).count()
    except Exception:
        axes_active_lockouts = 0

    total_active_lockouts = int(ddos_shield.get("active_ban_count", 0)) + guard_active_bans + axes_active_lockouts

    return {
        "client_ip": client_ip,
        "django_version": django.get_version(),
        "total_active_sessions": total_active_sessions,
        "active_sessions": active_sessions,
        "axes_logs": axes_logs[:12],
        "recent_analyses": recent_analyses,
        "ddos_shield": ddos_shield,
        "guard_active_bans": guard_active_bans,
        "axes_active_lockouts": axes_active_lockouts,
        "total_active_lockouts": total_active_lockouts,
    }


def _clear_all_local_lockouts() -> dict:
    ddos_cleared = reset_ddos_shield_state(clear_shared_file=True)
    guard_cleared = 0
    try:
        with connection.cursor() as cur:
            cur.execute("DELETE FROM sports_login_guard")
            if cur.rowcount and cur.rowcount > 0:
                guard_cleared = int(cur.rowcount)
    except Exception:
        pass
    axes_cleared = 0
    try:
        from axes.models import AccessAttempt
        axes_cleared, _ = AccessAttempt.objects.all().delete()
    except Exception:
        pass
    return {
        "ok": True,
        "ddos_cleared": ddos_cleared,
        "guard_cleared": guard_cleared,
        "axes_cleared": int(axes_cleared or 0),
    }


@csrf_exempt
def ops_studio_node_api(request):
    """Loopback HMAC-verified endpoint on Mac Studio serving live LaunchAgent, log data & local LLM/agy execution to Lightsail."""
    if not _verify_node_sig(request):
        return HttpResponseForbidden("Invalid studio node signature.")

    mode = (request.GET.get("mode") or "status").strip()
    if mode == "revoke_all_except" and request.method == "POST":
        keep_key = (request.GET.get("keep") or "").strip()
        qs = Session.objects.exclude(session_key=keep_key) if keep_key else Session.objects.all()
        deleted_cnt, _ = qs.delete()
        return JsonResponse({"ok": True, "revoked": deleted_cnt})

    if mode == "clear_lockouts" and request.method == "POST":
        return JsonResponse(_clear_all_local_lockouts())

    if mode == "sync_user_password_hash" and request.method == "POST":
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
            from .management.commands.rotate_admin_password import apply_encoded_password_hash
            res = apply_encoded_password_hash(
                username=(body.get("username") or "joe").strip(),
                encoded_hash=(body.get("encoded_hash") or "").strip(),
                ensure_admin=True,
                keep_session_key=(body.get("keep_session_key") or "").strip() or None,
                revoke_sessions=True,
                clear_lockouts=True,
            )
            return JsonResponse({"ok": True, **res})
        except Exception as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    if mode == "set_vsin_paused" and request.method == "POST":
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            body = {}
        paused = bool(body.get("paused", False))
        trigger_refresh = bool(body.get("trigger_refresh", False))
        return JsonResponse(_apply_local_vsin_control(paused=paused, trigger_refresh=trigger_refresh))

    if mode == "watchdog_action" and request.method == "POST":
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)
        try:
            repo = str(_repo_dir())
            if repo not in sys.path:
                sys.path.insert(0, repo)
            import watchdog_ai_agent
            res = watchdog_ai_agent.execute_safe_action(body, target_host="mac_studio_primary", dry_run=False)
            return JsonResponse(res)
        except Exception as exc:
            return JsonResponse({"action": body.get("action"), "status": "error", "detail": str(exc)}, status=500)

    if mode == "log":
        log_key = (request.GET.get("log") or "web_stdout").strip()
        lines = int(request.GET.get("lines") or 250)
        query = request.GET.get("q") or ""
        return JsonResponse(_read_local_log(log_key=log_key, max_lines=lines, query=query))

    if mode == "llm_chat" and request.method == "POST":
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)
        prompt = (body.get("prompt") or "").strip()
        model = (body.get("model") or "gemini-4-carbon-high").strip()
        if "argon" in model.lower():
            model = "gemini-4-carbon-high"
        effort = (body.get("effort") or "high").strip()
        runner = (body.get("runner") or "agy").strip().lower()
        if not prompt:
            return JsonResponse({"ok": False, "error": "Empty prompt"}, status=400)

        repo = _repo_dir()
        from venv_python import is_ollama_paused
        from .analysis import is_grok_disabled

        # 1. Optional local free LLM check (Ollama on 11434 or LM Studio on 1234) when runner == "local_llm"
        # Paused by default (security hold) unless ALLOW_OLLAMA=1; falls directly to agy gpt-oss-120b-medium.
        if runner == "local_llm":
            if not is_ollama_paused():
                # Try Ollama (http://127.0.0.1:11434/api/generate) or LM Studio (http://127.0.0.1:1234/v1/chat/completions)
                try:
                    req_o = urllib.request.Request(
                        "http://127.0.0.1:11434/api/generate",
                        data=json.dumps({"model": model if model not in ("local", "free") else "llama3.3", "prompt": prompt, "stream": False}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(req_o, timeout=90) as r_o:
                        d_o = json.loads(r_o.read().decode("utf-8"))
                        if (d_o.get("response") or "").strip():
                            return JsonResponse({"ok": True, "text": d_o["response"].strip(), "model": d_o.get("model", model), "machine": "Mac Studio (Local LLM)"})
                except Exception:
                    pass
                try:
                    req_lm = urllib.request.Request(
                        "http://127.0.0.1:1234/v1/chat/completions",
                        data=json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.3}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(req_lm, timeout=90) as r_lm:
                        d_lm = json.loads(r_lm.read().decode("utf-8"))
                        txt = (((d_lm.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                        if txt:
                            return JsonResponse({"ok": True, "text": txt, "model": d_lm.get("model", model), "machine": "Mac Studio (Local LLM)"})
                except Exception:
                    pass
            # Fallback to free GPT-OSS 120B via Mac Studio agy
            if model in ("local", "free", "economical", ""):
                model = "gpt-oss-120b-medium"

        if runner == "grok":
            if is_grok_disabled():
                return JsonResponse({"ok": False, "error": "Grok runner is paused (set ENABLE_GROK=1 to re-enable)."}, status=503)
            grok_bin = (
                os.environ.get("GROK_BIN")
                or shutil.which("grok")
                or (os.path.expanduser("~/.grok/bin/grok") if os.path.exists(os.path.expanduser("~/.grok/bin/grok")) else None)
                or os.path.expanduser("~/.local/bin/grok")
            )
            if grok_bin and os.path.exists(grok_bin):
                g_model = model if (model and model.lower().startswith("grok")) else "grok-4.7"
                g_effort = (effort or "xhigh").strip().lower()
                if g_effort not in ("low", "medium", "high", "xhigh"):
                    g_effort = "xhigh"
                try:
                    g_res = subprocess.run(
                        [
                            grok_bin,
                            "-m", g_model,
                            "--reasoning-effort", g_effort,
                            "-p", prompt,
                            "--max-turns", "8",
                            "--permission-mode", "bypassPermissions",
                            "--always-approve",
                            "--output-format", "json",
                            "--no-memory",
                        ],
                        cwd=str(repo),
                        capture_output=True,
                        text=True,
                        timeout=300,
                    )
                    raw_out = (g_res.stdout or "").strip()
                    out_txt = ""
                    if raw_out:
                        try:
                            out_txt = (json.loads(raw_out).get("text") or "").strip()
                        except Exception:
                            out_txt = raw_out
                    if g_res.returncode == 0 and out_txt:
                        return JsonResponse({"ok": True, "text": out_txt, "model": g_model, "effort": g_effort, "machine": "Mac Studio"})
                    return JsonResponse({"ok": False, "error": (g_res.stderr or raw_out or "grok failed")[:300]}, status=500)
                except Exception as exc:
                    return JsonResponse({"ok": False, "error": str(exc)}, status=500)
            return JsonResponse({"ok": False, "error": "grok binary not found on Mac Studio"}, status=500)

        if runner == "codex":
            codex_bin = shutil.which("codex") or "/opt/homebrew/bin/codex" or "/usr/local/bin/codex"
            if os.path.exists(codex_bin):
                import tempfile
                out_f = tempfile.NamedTemporaryFile(delete=False, suffix=".md")
                out_f.close()
                try:
                    c_res = subprocess.run(
                        [
                            codex_bin, "exec", "-m", model,
                            "-c", f"model_reasoning_effort={effort}",
                            "-c", 'web_search="disabled"',
                            "--ephemeral", "--dangerously-bypass-approvals-and-sandbox",
                            "-o", out_f.name,
                        ],
                        input=prompt,
                        cwd=str(repo),
                        capture_output=True,
                        text=True,
                        timeout=220,
                    )
                    out_txt = Path(out_f.name).read_text(encoding="utf-8", errors="replace").strip() if Path(out_f.name).exists() else ""
                    if c_res.returncode == 0 and out_txt:
                        return JsonResponse({"ok": True, "text": out_txt, "model": model, "machine": "Mac Studio"})
                except Exception as exc:
                    return JsonResponse({"ok": False, "error": str(exc)}, status=500)
                finally:
                    Path(out_f.name).unlink(missing_ok=True)

        # Default: Run via Mac Studio Antigravity CLI (agy)
        agy_bin = os.environ.get("AGY_BIN") or shutil.which("agy") or "/Users/joe/.gemini/bin/agy"
        cli_model = model
        if not (cli_model.startswith("gpt-oss-") or cli_model.startswith("gemini-pro-orchestrator")):
            base_m = re.sub(r"-(?:low|medium|high|xhigh|max)$", "", cli_model)
            if base_m in {
                "gemini-4-neon", "gemini-4-hydrogen",
                "gemini-4-carbon", "gemini-3.8-flash", "claude-opus-5-5", "claude-sonnet-5-5",
            }:
                eff_norm = effort.lower() if effort else "high"
                if eff_norm in ("xhigh", "max"):
                    eff_norm = "xhigh" if base_m in {"gemini-4-neon", "gemini-4-hydrogen"} else "high"
                elif eff_norm not in ("low", "medium", "high"):
                    eff_norm = "high"
                cli_model = f"{base_m}-{eff_norm}"
        try:
            res = subprocess.run(
                [
                    agy_bin, "--print", prompt,
                    f"--model={cli_model}",
                    "--print-timeout=220s", "--dangerously-skip-permissions",
                ],
                cwd=str(repo),
                capture_output=True,
                text=True,
                timeout=235,
            )
            if res.returncode == 0 and (res.stdout or "").strip():
                return JsonResponse({"ok": True, "text": res.stdout.strip(), "model": model, "machine": "Mac Studio"})
            return JsonResponse({"ok": False, "error": (res.stderr or res.stdout or "agy failed")[:300]}, status=500)
        except Exception as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=500)

    return JsonResponse(_collect_local_studio_status())


@login_required
def ops_dashboard(request):
    if not is_admin_user(request.user):
        messages.error(request, "Admin privileges required.")
        return redirect("board")

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "revoke_all_sessions" and is_admin_user(request.user):
            if not request.session.session_key:
                request.session.save()
            current_key = request.session.session_key
            now_ts = timezone.now()
            other_active_cnt = Session.objects.filter(expire_date__gt=now_ts).exclude(session_key=current_key).count()
            Session.objects.exclude(session_key=current_key).delete()

            # If running on Lightsail, also purge non-current sessions on Mac Studio via loopback tunnel
            studio_revoked_note = ""
            if not _is_mac_studio():
                try:
                    ts_str = str(int(time.time()))
                    sig = _make_node_sig(ts_str)
                    qs = urllib.parse.urlencode({"mode": "revoke_all_except", "keep": current_key})
                    req_s = urllib.request.Request(
                        f"http://127.0.0.1:{STUDIO_TUNNEL_PORT}/betsy/api/ops/studio-node/?{qs}",
                        data=b"{}",
                        method="POST",
                        headers={
                            "X-Betsy-Ops-Ts": ts_str,
                            "X-Betsy-Ops-Sig": sig,
                            "Host": "127.0.0.1",
                            "Content-Type": "application/json",
                        },
                    )
                    with urllib.request.urlopen(req_s, timeout=4.0) as r_s:
                        d_s = json.loads(r_s.read().decode("utf-8"))
                        if d_s.get("ok"):
                            studio_revoked_note = f" (+ {d_s.get('revoked', 0)} on Mac Studio)"
                except Exception:
                    pass

            messages.success(
                request,
                f"Revoked ALL {other_active_cnt} other active session(s) across all users{studio_revoked_note}. Only your current session ({get_axes_client_ip(request)}) remains signed in.",
            )
            return redirect("ops_dashboard")
        elif action == "revoke_other_sessions" and is_admin_user(request.user):
            if not request.session.session_key:
                request.session.save()
            current_key = request.session.session_key
            revoked = 0
            for s in Session.objects.filter(expire_date__gt=timezone.now()):
                if s.session_key == current_key:
                    continue
                data = s.get_decoded()
                if str(data.get("_auth_user_id")) == str(request.user.pk):
                    s.delete()
                    revoked += 1
            messages.success(
                request,
                f"Account locked down: revoked {revoked} other session(s) for {request.user.username}. Only your current session ({get_axes_client_ip(request)}) remains active.",
            )
            return redirect("ops_dashboard")
        elif action == "revoke_single_session" and is_admin_user(request.user):
            target_prefix = (request.POST.get("key_prefix") or "").strip()
            current_key = request.session.session_key
            if target_prefix:
                for s in Session.objects.filter(session_key__startswith=target_prefix):
                    if s.session_key != current_key:
                        s.delete()
                messages.success(request, f"Revoked session {target_prefix}…")
            return redirect("ops_dashboard")
        elif action == "clear_lockouts_and_ddos_bans" and is_admin_user(request.user):
            local_res = _clear_all_local_lockouts()
            studio_note = ""
            if not _is_mac_studio():
                s_res = _post_to_studio_tunnel({"mode": "clear_lockouts"}, body={}, timeout=5.0)
                if s_res and s_res.get("ok"):
                    studio_note = " (and synced on Mac Studio)"
            messages.success(
                request,
                f"Cleared active lockouts{studio_note}: {local_res['ddos_cleared']} edge IP ban(s), "
                f"{local_res['guard_cleared']} auth guard record(s), and {local_res['axes_cleared']} Axes lockout(s).",
            )
            return redirect("ops_dashboard")
        elif action == "rotate_joe_password" and request.user.is_superuser:
            if not request.session.session_key:
                request.session.save()
            current_key = request.session.session_key
            from .management.commands.rotate_admin_password import rotate_user_password
            rot = rotate_user_password(
                username="joe",
                length=36,
                ensure_admin=True,
                create_if_missing=True,
                keep_session_key=current_key,
                revoke_sessions=True,
                clear_lockouts=True,
            )
            User = get_user_model()
            joe_user = User.objects.filter(username__iexact="joe").first()
            if joe_user and request.user.pk == joe_user.pk:
                update_session_auth_hash(request, joe_user)

            sync_note = ""
            if not _is_mac_studio():
                s_res = _post_to_studio_tunnel(
                    {"mode": "sync_user_password_hash"},
                    body={
                        "username": rot["username"],
                        "encoded_hash": rot["encoded_hash"],
                        "keep_session_key": current_key,
                    },
                    timeout=5.0,
                )
                if s_res and s_res.get("ok"):
                    sync_note = ", synced hash to Mac Studio"
                else:
                    sync_note = ", local updated (Mac Studio tunnel unreachable — run ./rotate_joe_password.sh on Mac Studio)"

            one_time_rotated_secret = {
                "username": rot["username"],
                "password": rot["password"],
                "entropy_bits": rot["entropy_bits"],
                "sync_note": sync_note,
            }
            messages.success(
                request,
                f"Rotated '{rot['username']}' to a fresh 36-char (~{rot['entropy_bits']}-bit) password "
                f"and revoked {rot['revoked_sessions']} stale session(s){sync_note}.",
            )
            # Render directly without redirecting so the one-time secret never enters session storage
            if _is_mac_studio():
                studio_data = _collect_local_studio_status()
            else:
                studio_data = _fetch_from_studio_tunnel({"mode": "status"}) or {"ok": False, "agents": [], "scraper_logs": []}
            context = {
                "raw_is_admin": True,
                "show_betsy_picks": is_betsy_picks_visible(),
                "user_role": "Admin",
                "is_mac_local": _is_mac_studio(),
                "studio": studio_data,
                "lightsail_services": _collect_lightsail_or_local_services(),
                "security": _collect_security_and_audit(request),
                "all_log_choices": [{"key": k, "title": t, "node": n} for k, t, _, n in SCRAPER_LOGS_CATALOG],
                "initial_log_key": request.GET.get("log") or "web_stdout",
                "one_time_rotated_secret": one_time_rotated_secret,
            }
            resp = render(request, "sports/ops_console.html", context)
            resp["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
            return resp
        elif action in ("force_vsin_unpause", "refresh_dk_circa_now", "set_vsin_paused") and is_admin_user(request.user):
            want_paused = (action == "set_vsin_paused")
            want_refresh = action in ("force_vsin_unpause", "refresh_dk_circa_now")
            if _is_mac_studio():
                res = _apply_local_vsin_control(paused=want_paused, trigger_refresh=want_refresh)
            else:
                res = _post_to_studio_tunnel(
                    {"mode": "set_vsin_paused"},
                    body={"paused": want_paused, "trigger_refresh": want_refresh},
                    timeout=8.0,
                )
            if res and res.get("ok"):
                if want_paused:
                    messages.success(request, "⏸️ Set VSIN_PAUSED=1 on Mac Studio (.env & .env.local). VSiN scrapers are now paused.")
                elif res.get("refresh_started"):
                    messages.success(
                        request,
                        f"▶️ Set VSIN_PAUSED=0 on Mac Studio and started DK & Circa browser refresh (PID {res.get('refresh_pid')}). Tail 'DK & Circa Browser Splits' below to watch progress.",
                    )
                else:
                    messages.success(request, "▶️ Set VSIN_PAUSED=0 on Mac Studio (.env & .env.local). VSiN scrapers are active.")
            else:
                err_txt = (res or {}).get("tunnel_error") or (res or {}).get("error") or "Mac Studio tunnel unreachable"
                messages.error(request, f"Failed updating VSIN_PAUSED on Mac Studio: {err_txt}")
            return redirect("ops_dashboard")

    if _is_mac_studio():
        studio_data = _collect_local_studio_status()
    else:
        studio_data = _fetch_from_studio_tunnel({"mode": "status"}) or {"ok": False, "agents": [], "scraper_logs": []}

    lightsail_services = _collect_lightsail_or_local_services()
    sec_data = _collect_security_and_audit(request)

    all_log_choices = [
        {"key": k, "title": t, "node": n}
        for k, t, _, n in SCRAPER_LOGS_CATALOG
    ]

    context = {
        "raw_is_admin": True,
        "show_betsy_picks": is_betsy_picks_visible(),
        "user_role": "Admin",
        "is_mac_local": _is_mac_studio(),
        "studio": studio_data,
        "lightsail_services": lightsail_services,
        "security": sec_data,
        "all_log_choices": all_log_choices,
        "initial_log_key": request.GET.get("log") or "web_stdout",
    }
    return render(request, "sports/ops_console.html", context)


@login_required
def ops_log_tail_api(request):
    if not is_admin_user(request.user):
        return HttpResponseForbidden("Admin access required.")

    log_key = (request.GET.get("log") or "web_stdout").strip()
    try:
        max_lines = int(request.GET.get("lines") or 250)
    except ValueError:
        max_lines = 250
    query = request.GET.get("q") or ""

    entry = next((x for x in SCRAPER_LOGS_CATALOG if x[0] == log_key), None)
    if not entry:
        return JsonResponse({"ok": False, "error": f"Unknown log key: {log_key}"}, status=404)

    _, _, _, node = entry
    if node == "studio" and not _is_mac_studio():
        proxied = _fetch_from_studio_tunnel({"mode": "log", "log": log_key, "lines": max_lines, "q": query}, timeout=6.0)
        if proxied and proxied.get("ok"):
            return JsonResponse(proxied)
        return JsonResponse({
            "ok": False,
            "error": f"Mac Studio tunnel (127.0.0.1:{STUDIO_TUNNEL_PORT}) unreachable: {(proxied or {}).get('tunnel_error', 'disconnected')}",
        })

    return JsonResponse(_read_local_log(log_key=log_key, max_lines=max_lines, query=query))


@login_required
@require_POST
def ops_ask_antigravity_api(request):
    """Posts a highlighted log snippet + question to #betsy-knn for Antigravity / team triage."""
    if not is_admin_user(request.user):
        return HttpResponseForbidden("Admin access required.")

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except Exception:
        return JsonResponse({"ok": False, "error": "Invalid JSON body"}, status=400)

    log_title = (payload.get("log_title") or "Log").strip()
    log_path = (payload.get("log_path") or "").strip()
    snippet = (payload.get("snippet") or "").strip()
    question = (payload.get("question") or "Investigate this log snippet and explain what happened.").strip()

    if not snippet:
        return JsonResponse({"ok": False, "error": "No highlighted log text provided."}, status=400)

    clipped = snippet[:2800]
    slack_msg = (
        f"🤖 *Antigravity Log Triage Request* (from `{request.user.username}` via `/betsy/ops/`)\n"
        f"• *Log*: `{log_title}` (`{log_path}`)\n"
        f"• *Question*: {question}\n"
        f"```\n{clipped}\n```"
    )

    repo = _repo_dir()
    post_slack_py = repo / "post_slack.py"
    try:
        res = subprocess.run(
            [sys.executable, str(post_slack_py), "--channel", "betsy-knn", "--message", slack_msg],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=12,
        )
        if res.returncode == 0:
            return JsonResponse({"ok": True, "message": "Sent highlighted log & question to #betsy-knn."})
        return JsonResponse({"ok": False, "error": (res.stderr or res.stdout or "post_slack failed")[:300]}, status=500)
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=500)
