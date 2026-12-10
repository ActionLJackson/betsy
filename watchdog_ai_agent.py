#!/usr/bin/env python3
"""
watchdog_ai_agent.py

Playbook-driven, Human-in-the-Loop AI triage & resolution subagent for `betsy_watchdog.py`.
Powered by `agy --model=gemini-4-hydrogen-high` (with automatic fallback to
`gemini-4-hydrogen-medium` / `gemini-4-neon-xhigh` / `gemini-4-carbon-high`).

Key governance guarantees:
1. **Ask Joe in `#betsy-watchfrog`**: When an actionable warning or anomaly is detected,
   the subagent analyzes telemetry against `watchdog_playbook.md` and `watchdog_incident_memory.json`,
   posts a concise diagnosis + numbered options asking Joe how to resolve it in `#betsy-watchfrog`,
   and records a pending ticket in `sports.watchdog_incidents` (replicated across Mac Studio & Lightsail).
   It does NOT blindly execute remediations without Joe's approval.
2. **Strict Joe-Only Authority**: Only accepts replies/commands from Joe's admin Slack account:
   - `UJ6HJ7L2D` (`pickalerts` / Joe, workspace admin/owner)
   Any other user (including `U09P0DP6Z7H` / `@josephw7777` and `U0BSQJM097U` / Julian) is strictly rejected/ignored.
3. **Remembers Joe's Playbook Decisions**: When Joe replies in a `#betsy-watchfrog` thread,
   `gemini-4-hydrogen-high` interprets Joe's direction, executes approved safe allowlisted actions
   (locally or on Mac Studio via the HMAC-signed `:18001` ops bridge), logs Joe's preference into
   `watchdog_incident_memory.json` (and appends to `watchdog_playbook.md` if Joe asks to remember a rule),
   and reports the outcome back in the thread.
"""

import fcntl
import hashlib
import hmac
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_DIR = Path(__file__).resolve().parent
PLAYBOOK_PATH = REPO_DIR / "watchdog_playbook.md"
MEMORY_PATH = REPO_DIR / "watchdog_incident_memory.json"
AI_STATE_PATH = REPO_DIR / "watchdog_ai_state.json"
LOCAL_INCIDENTS_PATH = REPO_DIR / "watchdog_incidents_local.json"
AI_LOCK_PATH = Path("/tmp/betsy_watchdog_ai.lock")
POST_SLACK_PY = REPO_DIR / "post_slack.py"


def _load_dotenv_defaults() -> None:
    """Populate missing env vars from .env / .env.local / env.txt so cron & systemd see Slack/DB config."""
    for fname in (".env", ".env.local", "env.txt"):
        fpath = REPO_DIR / fname
        if not fpath.is_file():
            continue
        try:
            for raw_ln in fpath.read_text(encoding="utf-8", errors="ignore").splitlines():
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

EASTERN = ZoneInfo("America/New_York")
PRIMARY_AI_MODEL = os.environ.get("WATCHDOG_AI_MODEL", "gemini-4-hydrogen-high")
FALLBACK_AI_MODELS = ("gemini-4-hydrogen-medium", "gemini-4-neon-xhigh", "gemini-4-carbon-high")
TRIAGE_COOLDOWN_SEC = int(os.environ.get("WATCHDOG_AI_COOLDOWN_SEC", "1800"))
MAX_MEMORY_ENTRIES = 60

# Strictly Joe's admin Slack account ONLY (`pickalerts` / Joe)
DEFAULT_AUTHORIZED_JOE_IDS = ("UJ6HJ7L2D",)
WATCHFROG_CHANNEL = os.environ.get("BETSY_WATCHFROG_CHANNEL_ID") or "C0CKXSZFC4A"
OPS_BRIDGE_SECRET = b"django-insecure-lurqzi01mosog8mnyuj65@f3wtsv2th0wcvsljjd20x*evpg9r"

ALLOWED_RESTART_SERVICES = {
    "betsy-web",
    "betsy-slack-listener",
    "betsy-playwright",
    "betsy-autopull",
}

ALLOWED_SAFE_ACTIONS = {
    "kill_duplicate_orphans",
    "restart_service",
    "restart_betsy_web_on_config_drift",
    "restart_db_tunnel",
    "heal_placeholder_start_times",
    "trigger_jd_monitor_once",
    "clear_stale_pid_files",
    "pause_vsin",
    "unpause_vsin",
    "remember_only",
    "escalate_only",
}


def get_authorized_joe_user_ids() -> set[str]:
    raw = os.environ.get("WATCHDOG_AUTHORIZED_USER_IDS", "").strip()
    if raw:
        ids = {tok.strip() for tok in raw.split(",") if tok.strip()}
        if ids:
            return ids
    return set(DEFAULT_AUTHORIZED_JOE_IDS)


def is_authorized_joe_user(user_id: str | None) -> bool:
    """Returns True ONLY if `user_id` is one of Joe's verified Slack user IDs."""
    uid = (user_id or "").strip()
    return bool(uid and uid in get_authorized_joe_user_ids())


def _resolve_primary_pg_dsn() -> str:
    """Writes to local Primary PG (:5432 on standalone Azure VM / Mac Studio; :15432 only on replicas)."""
    from venv_python import is_standalone_mode
    if sys.platform == "darwin" or is_standalone_mode():
        return os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
    # On Lightsail replica, prefer reverse tunnel :15432 so writes land on Primary Publisher without replication conflict
    import socket
    try:
        with socket.create_connection(("127.0.0.1", 15432), timeout=2.0):
            return "dbname='sports' user='postgres' host='127.0.0.1' port='15432'"
    except Exception:
        return os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")


def load_incident_memory() -> list[dict]:
    if MEMORY_PATH.is_file():
        try:
            data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return []


def save_incident_memory(entries: list[dict]) -> None:
    try:
        MEMORY_PATH.write_text(
            json.dumps(entries[-MAX_MEMORY_ENTRIES:], indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[watchdog-ai] Warning saving {MEMORY_PATH}: {exc}", file=sys.stderr)


def append_joe_playbook_rule(rule_text: str) -> bool:
    """Appends a permanent learned preference from Joe to `watchdog_playbook.md`."""
    clean = (rule_text or "").strip()
    if not clean or not PLAYBOOK_PATH.is_file():
        return False
    try:
        existing = PLAYBOOK_PATH.read_text(encoding="utf-8")
        if clean.lower() in existing.lower():
            return False
        stamp = datetime.now(EASTERN).strftime("%Y-%m-%d %H:%M ET")
        section_hdr = "## 3. Joe's Learned Preferences (From `#betsy-watchfrog`)"
        addition = f"- **[{stamp}]** {clean}\n"
        if section_hdr in existing:
            updated = existing.rstrip() + "\n" + addition
        else:
            updated = existing.rstrip() + f"\n\n---\n\n{section_hdr}\n{addition}"
        PLAYBOOK_PATH.write_text(updated, encoding="utf-8")
        return True
    except Exception as exc:
        print(f"[watchdog-ai] Warning appending playbook rule: {exc}", file=sys.stderr)
        return False


def load_ai_state() -> dict:
    if AI_STATE_PATH.is_file():
        try:
            data = json.loads(AI_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_ai_state(state: dict) -> None:
    try:
        AI_STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception as exc:
        print(f"[watchdog-ai] Warning saving {AI_STATE_PATH}: {exc}", file=sys.stderr)


def compute_issue_signature(warnings: list[dict], cluster_health: dict) -> str:
    keys = sorted(str(w.get("key") or "") for w in (warnings or []))
    anomalies = sorted(str(a) for a in (cluster_health or {}).get("anomalies", []))
    raw = json.dumps({"keys": keys, "anomalies": anomalies}, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _extract_json_object(raw_text: str) -> dict | None:
    if not raw_text:
        return None
    text = raw_text.strip()
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    candidates = list(reversed(fenced)) if fenced else []
    first_b = text.find("{")
    last_b = text.rfind("}")
    if first_b != -1 and last_b > first_b:
        candidates.append(text[first_b : last_b + 1])
    for cand in candidates:
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            continue
    return None


def _resolve_agy_bin() -> str:
    env_bin = (os.environ.get("AGY_BIN") or "").strip()
    if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK):
        return env_bin
    found = shutil.which(env_bin or "agy")
    if found:
        return found
    for cand in (
        Path.home() / ".local" / "bin" / "agy",
        Path("/home/ubuntu/.local/bin/agy"),
        Path("/usr/local/bin/agy"),
        Path("/opt/homebrew/bin/agy"),
    ):
        try:
            if cand.is_file() and os.access(str(cand), os.X_OK):
                return str(cand)
        except OSError:
            continue
    return env_bin or "agy"


def _run_agy_hydrogen(prompt: str, timeout_sec: int = 180) -> tuple[dict | None, str, str]:
    agy_bin = _resolve_agy_bin()
    models = [PRIMARY_AI_MODEL] + [m for m in FALLBACK_AI_MODELS if m != PRIMARY_AI_MODEL]
    from venv_python import ensure_venv_env
    run_env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
    extra_bins = [str(Path.home() / ".local" / "bin"), "/home/ubuntu/.local/bin", "/usr/local/bin"]
    path_parts = [p for p in run_env.get("PATH", "").split(os.pathsep) if p]
    for eb in extra_bins:
        if eb not in path_parts:
            path_parts.append(eb)
    run_env["PATH"] = os.pathsep.join(path_parts)

    last_err = ""
    for model in models:
        cmd = [
            agy_bin,
            f"--model={model}",
            f"--print-timeout={timeout_sec}s",
            "--disable-slash-commands",
            "--dangerously-skip-permissions",
            "--print",
            prompt,
        ]
        try:
            res = subprocess.run(
                cmd,
                cwd=str(REPO_DIR),
                env=run_env,
                capture_output=True,
                text=True,
                timeout=timeout_sec + 25,
                check=False,
            )
            combined = (res.stdout or "").strip()
            parsed = _extract_json_object(combined)
            if parsed is not None:
                return parsed, model, ""
            err_snip = (res.stderr or combined or f"exit={res.returncode}")[-300:]
            last_err = f"{model}: failed to parse JSON (rc={res.returncode}): {err_snip}"
        except FileNotFoundError:
            return None, model, f"agy binary not found ({agy_bin})"
        except subprocess.TimeoutExpired:
            last_err = f"{model}: timed out after {timeout_sec}s"
        except Exception as exc:
            last_err = f"{model}: {exc}"
    return None, models[-1], last_err


def _call_mac_studio_watchdog_action(action_spec: dict) -> dict:
    """Proxies a Joe-approved watchdog action from Lightsail to Mac Studio over :18001 HMAC bridge."""
    ts_str = str(int(time.time()))
    sig = hmac.new(OPS_BRIDGE_SECRET, f"betsy-ops-node:{ts_str}".encode("utf-8"), hashlib.sha256).hexdigest()
    url = "http://127.0.0.1:18001/betsy/api/ops/studio-node/?mode=watchdog_action"
    payload = json.dumps(action_spec).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Betsy-Ops-Ts": ts_str,
            "X-Betsy-Ops-Sig": sig,
            "Host": "127.0.0.1",
            "User-Agent": "betsy-watchdog-ai/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return {"action": action_spec.get("action"), "status": "error", "detail": f"Mac Studio bridge error: {exc}"}


def execute_safe_action(action_spec: dict, target_host: str | None = None, dry_run: bool = False) -> dict:
    """Executes one strictly allowlisted, idempotent remediation action (locally or on Mac Studio via :18001)."""
    action = str(action_spec.get("action") or "").strip()
    target = str(action_spec.get("target") or "").strip()
    reason = str(action_spec.get("reason") or "").strip()

    if action not in ALLOWED_SAFE_ACTIONS:
        return {"action": action, "status": "rejected", "detail": "Not in safe allowlist"}

    if action in ("escalate_only", "remember_only"):
        return {"action": action, "status": "ok", "detail": reason or "Recorded without executing system changes"}

    if dry_run:
        return {"action": action, "target": target, "status": "dry_run", "detail": f"Would execute {action} ({target})"}

    # Proxy Mac Studio actions ONLY in multi-node replica mode (run locally on standalone Azure VM)
    from venv_python import is_standalone_mode
    if not is_standalone_mode() and target_host == "mac_studio_primary" and sys.platform != "darwin":
        return _call_mac_studio_watchdog_action(action_spec)

    if action == "clear_stale_pid_files":
        removed = []
        for p in Path("/tmp").glob("betsy_bg_*.pid"):
            try:
                raw = p.read_text(encoding="utf-8").strip().split(":")
                pid = int(raw[0])
                os.kill(pid, 0)
            except Exception:
                try:
                    p.unlink()
                    removed.append(p.name)
                except Exception:
                    pass
        return {"action": action, "status": "ok", "detail": f"Cleared stale PID files: {removed}"}

    if action == "kill_duplicate_orphans":
        allowed_targets = ("monitor_jd.py", "monitor_vsin_blogs.py", "monitor_chao.py")
        scripts = [target] if target in allowed_targets else list(allowed_targets)
        killed = []
        try:
            ps_out = subprocess.check_output(["ps", "-eo", "pid,ppid,command"], text=True, timeout=5)
            by_script: dict[str, list[tuple[int, int]]] = {s: [] for s in scripts}
            for ln in ps_out.splitlines()[1:]:
                parts = ln.strip().split(None, 2)
                if len(parts) < 3:
                    continue
                pid, ppid, cmdline = int(parts[0]), int(parts[1]), parts[2]
                if pid == os.getpid():
                    continue
                argv_head = cmdline.split()[:5]
                exe0 = os.path.basename(argv_head[0]).lower() if argv_head else ""
                if not exe0.startswith("python"):
                    continue
                head_joined = " ".join(argv_head)
                for s in scripts:
                    if s in head_joined and "betsy_watchdog" not in head_joined:
                        by_script[s].append((pid, ppid))
            for s, procs in by_script.items():
                if len(procs) <= 1:
                    continue
                non_orphans = [p for p in procs if p[1] != 1]
                keep_pid = max(p[0] for p in non_orphans) if non_orphans else max(p[0] for p in procs)
                for pid, _ppid in procs:
                    if pid == keep_pid:
                        continue
                    try:
                        subprocess.run(["pkill", "-TERM", "-P", str(pid)], check=False, timeout=3)
                        os.kill(pid, signal.SIGTERM)
                        killed.append({"script": s, "pid": pid})
                    except Exception:
                        pass
            if killed:
                time.sleep(1.5)
                for item in killed:
                    try:
                        os.kill(item["pid"], 0)
                        os.kill(item["pid"], signal.SIGKILL)
                    except Exception:
                        pass
            return {"action": action, "status": "ok", "detail": f"Terminated {len(killed)} duplicate/orphan process(es): {killed}"}
        except Exception as exc:
            return {"action": action, "status": "error", "detail": str(exc)}

    from venv_python import ensure_venv_env, resolve_venv_python
    venv_py = resolve_venv_python(REPO_DIR)
    venv_env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)
    use_mac_bridge = (not is_standalone_mode()) and (sys.platform != "darwin")

    if action == "restart_service":
        svc = target.removesuffix(".service")
        if svc not in ALLOWED_RESTART_SERVICES:
            return {
                "action": action,
                "target": target,
                "status": "rejected",
                "detail": f"Service '{target}' not in allowlist ({sorted(ALLOWED_RESTART_SERVICES)})",
            }
        if sys.platform == "darwin":
            return {"action": action, "target": svc, "status": "skipped", "detail": "systemd restart only applies on Linux"}
        res = subprocess.run(["sudo", "-n", "systemctl", "restart", svc], capture_output=True, text=True, timeout=25, check=False)
        return {
            "action": action,
            "target": svc,
            "status": "ok" if res.returncode == 0 else "error",
            "detail": (res.stderr or res.stdout or f"restarted {svc} (rc={res.returncode})").strip()[:200],
        }

    if action == "restart_betsy_web_on_config_drift":
        if sys.platform == "darwin":
            return {"action": action, "status": "skipped", "detail": "Only applies on Linux systemd hosts"}
        res = subprocess.run(["sudo", "-n", "systemctl", "restart", "betsy-web"], capture_output=True, text=True, timeout=20, check=False)
        return {
            "action": action,
            "status": "ok" if res.returncode == 0 else "error",
            "detail": (res.stderr or res.stdout or f"rc={res.returncode}").strip()[:200],
        }

    if action == "restart_db_tunnel":
        if use_mac_bridge:
            return _call_mac_studio_watchdog_action(action_spec)
        if sys.platform != "darwin":
            return {"action": action, "status": "skipped", "detail": "No Mac Studio DB tunnel in standalone mode"}
        plist = Path.home() / "Library" / "LaunchAgents" / "com.betsy.db-tunnel.plist"
        if not plist.is_file():
            return {"action": action, "status": "skipped", "detail": "com.betsy.db-tunnel.plist not found"}
        subprocess.run(["launchctl", "unload", str(plist)], check=False, timeout=10)
        time.sleep(1)
        res = subprocess.run(["launchctl", "load", "-w", str(plist)], capture_output=True, text=True, timeout=10, check=False)
        return {"action": action, "status": "ok" if res.returncode == 0 else "error", "detail": f"Reloaded com.betsy.db-tunnel (rc={res.returncode})"}

    if action == "heal_placeholder_start_times":
        if use_mac_bridge:
            return _call_mac_studio_watchdog_action(action_spec)
        if subprocess.run(["pgrep", "-f", "update_game_start_times.py"], capture_output=True).returncode == 0:
            return {"action": action, "status": "skipped", "detail": "update_game_start_times.py already running"}
        script = REPO_DIR / "update_game_start_times.py"
        with open(REPO_DIR / "update_game_start_times.log", "a", encoding="utf-8") as lf:
            subprocess.Popen([venv_py, str(script)], cwd=str(REPO_DIR), env=venv_env, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
        return {"action": action, "status": "ok", "detail": "Spawned update_game_start_times.py"}

    if action == "trigger_jd_monitor_once":
        if use_mac_bridge:
            return _call_mac_studio_watchdog_action(action_spec)
        try:
            from vsin_captcha_guard import is_vsin_captcha_tripped
            if is_vsin_captcha_tripped(probe_chrome=False):
                return {"action": action, "status": "skipped", "detail": "VSiN CAPTCHA tripwire active"}
        except Exception:
            pass
        script = REPO_DIR / "monitor_jd.py"
        with open(REPO_DIR / "monitor_jd.log", "a", encoding="utf-8") as lf:
            subprocess.Popen([venv_py, "-u", str(script)], cwd=str(REPO_DIR), env=venv_env, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
        return {"action": action, "status": "ok", "detail": "Spawned single monitor_jd.py run"}

    if action in ("pause_vsin", "unpause_vsin"):
        if use_mac_bridge:
            return _call_mac_studio_watchdog_action(action_spec)
        val = "1" if action == "pause_vsin" else "0"
        for fn in (".env", ".env.local"):
            ep = REPO_DIR / fn
            if ep.is_file():
                lines = ep.read_text(encoding="utf-8", errors="ignore").splitlines()
                found = False
                new_lines = []
                for ln in lines:
                    if ln.strip().startswith("VSIN_PAUSED="):
                        new_lines.append(f"VSIN_PAUSED={val}")
                        found = True
                    else:
                        new_lines.append(ln)
                if not found:
                    new_lines.append(f"VSIN_PAUSED={val}")
                ep.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        if action == "unpause_vsin":
            try:
                Path("/tmp/betsy_vsin_captcha_tripwire.json").unlink(missing_ok=True)
            except Exception:
                pass
        return {"action": action, "status": "ok", "detail": f"Set VSIN_PAUSED={val}"}

    return {"action": action, "status": "skipped", "detail": "No-op"}


def _post_watchfrog_question(
    host_role: str,
    report: dict,
    dry_run: bool = False,
) -> tuple[bool, str | None, str]:
    """
    Posts the watchdog subagent's diagnosis + numbered resolution options to `#betsy-watchfrog`,
    explicitly pinging Joe (`<@UJ6HJ7L2D>`) and asking how he wants to resolve it.
    Returns `(ok, posted_ts, channel_used)`.
    """
    channel = (
        os.environ.get("BETSY_WATCHFROG_CHANNEL_ID")
        or os.environ.get("BETSY_WATCHDOG_CHANNEL")
        or "C0CKXSZFC4A"
    )
    sev_icon = "🚨" if report.get("severity") == "critical" else "🐸"
    if host_role == "standalone_primary":
        host_lbl = "Azure VM"
    elif host_role == "mac_studio_primary":
        host_lbl = "Mac Studio"
    else:
        host_lbl = "Lightsail"
    rule_lbl = report.get("playbook_rule") or "novel"
    proposed = report.get("proposed_actions") or []
    question = (report.get("question_for_joe") or "How would you like me to resolve this?").strip()

    lines = [
        f"{sev_icon} *Watchfrog AI Triage* (`{host_lbl}` • Rule `{rule_lbl}` • `{report.get('model')}`)",
        f"Hey <@UJ6HJ7L2D> — I spotted an issue and held off on making changes until you tell me how you want to handle it:",
        "",
        f"*Issue:* {report.get('summary', '')}",
        f"*Likely Root Cause:* {report.get('root_cause', '')}",
    ]
    if proposed:
        lines.append("")
        lines.append("*Proposed Options (reply in this thread with a number or instructions):*")
        for idx, opt in enumerate(proposed[:4], start=1):
            act = opt.get("action", "escalate_only")
            tgt = f" (`{opt['target']}`)" if opt.get("target") else ""
            rsn = opt.get("reason") or opt.get("label") or act
            lines.append(f"  *{idx}.* `{act}`{tgt} — {rsn}")
    lines.append("")
    lines.append(f"❓ *{question}*")
    lines.append("_🔒 Only replies from Joe (`@pickalerts` / admin) will be accepted in this thread._")
    msg = "\n".join(lines)

    if dry_run:
        print(f"[watchdog-ai] [dry-run] Would ask Joe in #{channel}:\n{msg}")
        return True, "dry-run-ts", channel

    if not POST_SLACK_PY.is_file():
        return False, None, channel

    from venv_python import ensure_venv_env, resolve_venv_python
    venv_py = resolve_venv_python(REPO_DIR)
    venv_env = ensure_venv_env(os.environ, repo_dir=REPO_DIR)

    last_out = ""
    for provider in ("gemini", "pickalerts"):
        cmd = [venv_py, str(POST_SLACK_PY), "--slack-provider", provider, msg, channel]
        res = subprocess.run(cmd, cwd=str(REPO_DIR), env=venv_env, capture_output=True, text=True, timeout=20, check=False)
        out = (res.stdout or "") + "\n" + (res.stderr or "")
        last_out = out
        if res.returncode == 0:
            ts_match = re.findall(r"at ts (\d+\.\d+)", out)
            posted_ts = ts_match[-1] if ts_match else None
            return True, posted_ts, channel

    print(f"[watchdog-ai] Could not post question to {channel}: {last_out.strip()[:300]}", file=sys.stderr)
    return False, None, channel


def _ensure_watchdog_incidents_table(cur) -> None:
    """Ensure sports.watchdog_incidents exists on fresh/standalone PostgreSQL databases."""
    cur.execute(
        """
        CREATE SCHEMA IF NOT EXISTS sports;
        CREATE TABLE IF NOT EXISTS sports.watchdog_incidents (
            id SERIAL PRIMARY KEY,
            signature TEXT,
            host_role TEXT,
            channel_id TEXT,
            thread_ts TEXT UNIQUE NOT NULL,
            status TEXT NOT NULL DEFAULT 'awaiting_joe',
            severity TEXT,
            playbook_rule TEXT,
            summary TEXT,
            root_cause TEXT,
            question_text TEXT,
            proposed_actions JSONB,
            warnings JSONB,
            joe_user_id TEXT,
            joe_reply TEXT,
            resolution_summary TEXT,
            actions_executed JSONB,
            resolved_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            modified_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )


def _load_local_incidents() -> dict[str, dict]:
    if LOCAL_INCIDENTS_PATH.is_file():
        try:
            data = json.loads(LOCAL_INCIDENTS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_local_incidents(store: dict[str, dict]) -> None:
    try:
        # Keep the 100 most recent incidents by thread_ts
        items = sorted(store.items(), key=lambda kv: str(kv[0]), reverse=True)[:100]
        LOCAL_INCIDENTS_PATH.write_text(
            json.dumps(dict(items), indent=2, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[watchdog-ai] Warning saving {LOCAL_INCIDENTS_PATH}: {exc}", file=sys.stderr)


def _save_pending_incident_db(
    signature: str,
    host_role: str,
    channel_id: str,
    thread_ts: str | None,
    report: dict,
    warnings: list[dict],
) -> None:
    if not thread_ts or thread_ts == "dry-run-ts":
        return

    record = {
        "signature": signature,
        "host_role": host_role,
        "channel_id": channel_id,
        "thread_ts": str(thread_ts),
        "status": "awaiting_joe",
        "severity": report.get("severity", "warning"),
        "playbook_rule": report.get("playbook_rule", "unknown"),
        "summary": report.get("summary", ""),
        "root_cause": report.get("root_cause", ""),
        "question_text": report.get("question_for_joe", ""),
        "proposed_actions": report.get("proposed_actions") or [],
        "warnings": warnings[:10],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "modified_at": datetime.now(timezone.utc).isoformat(),
    }
    local_store = _load_local_incidents()
    local_store[str(thread_ts)] = record
    _save_local_incidents(local_store)

    try:
        import psycopg2
        dsn = _resolve_primary_pg_dsn()
        with psycopg2.connect(dsn, connect_timeout=4) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                _ensure_watchdog_incidents_table(cur)
                cur.execute(
                    """
                    INSERT INTO sports.watchdog_incidents (
                        signature, host_role, channel_id, thread_ts, status, severity,
                        playbook_rule, summary, root_cause, question_text,
                        proposed_actions, warnings
                    )
                    VALUES (%s, %s, %s, %s, 'awaiting_joe', %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
                    ON CONFLICT (thread_ts) DO UPDATE SET
                        summary = EXCLUDED.summary,
                        proposed_actions = EXCLUDED.proposed_actions,
                        modified_at = NOW();
                    """,
                    (
                        signature,
                        host_role,
                        channel_id,
                        str(thread_ts),
                        report.get("severity", "warning"),
                        report.get("playbook_rule", "unknown"),
                        report.get("summary", ""),
                        report.get("root_cause", ""),
                        report.get("question_for_joe", ""),
                        json.dumps(report.get("proposed_actions") or []),
                        json.dumps(warnings[:10]),
                    ),
                )
    except Exception as exc:
        print(f"[watchdog-ai] Warning saving incident to sports.watchdog_incidents: {exc}", file=sys.stderr)


def get_pending_incident_by_thread(thread_ts: str) -> dict | None:
    if not thread_ts:
        return None
    ts_str = str(thread_ts)
    try:
        import psycopg2
        import psycopg2.extras
        dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
        with psycopg2.connect(dsn, connect_timeout=4) as conn:
            conn.autocommit = True
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _ensure_watchdog_incidents_table(cur)
                cur.execute(
                    "SELECT * FROM sports.watchdog_incidents WHERE thread_ts = %s LIMIT 1",
                    (ts_str,),
                )
                row = cur.fetchone()
                if row:
                    return dict(row)
    except Exception:
        pass
    local_store = _load_local_incidents()
    if ts_str in local_store:
        return dict(local_store[ts_str])
    return None


def get_latest_open_incident(channel_id: str | None = None, max_age_hours: float = 24.0) -> dict | None:
    """Returns the most recent unresolved Watchfrog incident (PG first, local JSON fallback)."""
    try:
        import psycopg2
        import psycopg2.extras
        dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
        with psycopg2.connect(dsn, connect_timeout=4) as conn:
            conn.autocommit = True
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                _ensure_watchdog_incidents_table(cur)
                if channel_id:
                    cur.execute(
                        """
                        SELECT * FROM sports.watchdog_incidents
                        WHERE status IN ('awaiting_joe', 'in_progress')
                          AND channel_id = %s
                          AND created_at >= NOW() - (%s * INTERVAL '1 hour')
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        (str(channel_id), float(max_age_hours)),
                    )
                else:
                    cur.execute(
                        """
                        SELECT * FROM sports.watchdog_incidents
                        WHERE status IN ('awaiting_joe', 'in_progress')
                          AND created_at >= NOW() - (%s * INTERVAL '1 hour')
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        (float(max_age_hours),),
                    )
                row = cur.fetchone()
                if row:
                    return dict(row)
    except Exception:
        pass

    cutoff = time.time() - (max_age_hours * 3600.0)
    local_store = _load_local_incidents()
    candidates = []
    for inc in local_store.values():
        if inc.get("status") not in ("awaiting_joe", "in_progress"):
            continue
        if channel_id and inc.get("channel_id") and str(inc.get("channel_id")) != str(channel_id):
            continue
        try:
            ts_val = float(inc.get("thread_ts") or 0.0)
        except (TypeError, ValueError):
            ts_val = 0.0
        if ts_val >= cutoff or ts_val == 0.0:
            candidates.append((ts_val, inc))
    if candidates:
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        return dict(candidates[0][1])
    return None


def handle_joe_watchfrog_reply(
    channel_id: str,
    thread_ts: str,
    sender_user_id: str,
    reply_text: str,
    incident: dict | None = None,
    dry_run: bool = False,
) -> dict:
    """
    Processes a reply in a `#betsy-watchfrog` incident thread.
    STRICTLY rejects any non-Joe user (only admin `UJ6HJ7L2D` is authorized).
    When Joe replies, asks `gemini-4-hydrogen-high` to interpret Joe's instructions,
    executes approved safe allowlisted actions, saves Joe's preference to memory/playbook,
    and returns a concise reply string to post back in the thread.
    """
    if not is_authorized_joe_user(sender_user_id):
        return {
            "authorized": False,
            "reply": "",
            "reason": f"Ignored reply from unauthorized user {sender_user_id}",
        }

    inc = incident or get_pending_incident_by_thread(thread_ts)
    if not inc:
        return {
            "authorized": True,
            "handled": False,
            "reply": "",
            "reason": "No watchdog incident found for thread",
        }

    playbook_txt = PLAYBOOK_PATH.read_text(encoding="utf-8") if PLAYBOOK_PATH.is_file() else ""
    memory_entries = load_incident_memory()
    from venv_python import is_standalone_mode
    default_host = "standalone_primary" if is_standalone_mode() else "mac_studio_primary"
    target_host = inc.get("host_role") or default_host

    prompt = (
        "You are Betsy's Watchfrog AI Subagent. Joe (the authorized owner) just replied in `#betsy-watchfrog` "
        "with instructions on how to resolve an active incident.\n"
        "Interpret Joe's exact intent carefully. ONLY select actions from the safe allowlist that Joe explicitly "
        "approved or directed (if Joe says ignore/leave it/monitor only, use `remember_only` and do NOT run system actions).\n"
        "Respond with ONLY a valid JSON object matching:\n"
        "{\n"
        '  "understood_intent": "1 sentence summary of what Joe asked",\n'
        '  "actions": [{"action": "<one of: kill_duplicate_orphans, restart_service, restart_betsy_web_on_config_drift, restart_db_tunnel, heal_placeholder_start_times, trigger_jd_monitor_once, clear_stale_pid_files, pause_vsin, unpause_vsin, remember_only, escalate_only>", "target": "optional (for restart_service: betsy-web, betsy-slack-listener, betsy-playwright, or betsy-autopull)", "reason": "why"}],\n'
        '  "mark_resolved": true,\n'
        '  "memory_lesson": "concise preference/lesson from Joe to remember next time",\n'
        '  "permanent_playbook_rule": "non-empty ONLY if Joe explicitly asked to remember a permanent playbook rule, else empty string",\n'
        '  "reply_to_joe": "concise, clear confirmation reply for the Slack thread"\n'
        "}\n\n"
        "=== ACTIVE INCIDENT ===\n"
        f"{json.dumps({'host_role': target_host, 'playbook_rule': inc.get('playbook_rule'), 'summary': inc.get('summary'), 'root_cause': inc.get('root_cause'), 'proposed_actions': inc.get('proposed_actions')}, indent=2, default=str)}\n\n"
        "=== JOE'S REPLY ===\n"
        f"{reply_text}\n\n"
        "=== OPERATIONAL PLAYBOOK ===\n"
        f"{playbook_txt}\n\n"
        "=== RECENT INCIDENT MEMORY ===\n"
        f"{json.dumps(memory_entries[-12:], indent=2)}\n"
    )

    parsed, model_used, err = _run_agy_hydrogen(prompt, timeout_sec=120)
    if parsed is None:
        return {
            "authorized": True,
            "handled": True,
            "ok": False,
            "reply": f"⚠️ Got your reply, Joe, but `{model_used}` hit an error parsing the decision (`{err[:160]}`). No changes were executed.",
        }

    action_results = []
    for act in (parsed.get("actions") or [])[:4]:
        if isinstance(act, dict):
            action_results.append(execute_safe_action(act, target_host=target_host, dry_run=dry_run))

    rule_added = False
    perm_rule = (parsed.get("permanent_playbook_rule") or "").strip()
    if perm_rule and not dry_run:
        rule_added = append_joe_playbook_rule(perm_rule)

    lesson = (parsed.get("memory_lesson") or "").strip()
    if not dry_run:
        memory_entries.append({
            "timestamp_et": datetime.now(EASTERN).strftime("%Y-%m-%d %H:%M ET"),
            "host": target_host,
            "rule": inc.get("playbook_rule") or "joe_directed",
            "joe_user_id": sender_user_id,
            "joe_instruction": reply_text[:220],
            "actions": [f"{a.get('action')}:{a.get('status')}" for a in action_results],
            "lesson": lesson[:240],
        })
        save_incident_memory(memory_entries)

        new_status = "resolved" if parsed.get("mark_resolved", True) else "in_progress"
        local_store = _load_local_incidents()
        ts_key = str(thread_ts)
        if ts_key in local_store:
            local_store[ts_key]["status"] = new_status
            local_store[ts_key]["joe_user_id"] = sender_user_id
            local_store[ts_key]["joe_reply"] = reply_text
            local_store[ts_key]["resolution_summary"] = parsed.get("understood_intent", "")
            local_store[ts_key]["actions_executed"] = action_results
            local_store[ts_key]["modified_at"] = datetime.now(timezone.utc).isoformat()
            if new_status == "resolved":
                local_store[ts_key]["resolved_at"] = datetime.now(timezone.utc).isoformat()
            _save_local_incidents(local_store)

        try:
            import psycopg2
            dsn = _resolve_primary_pg_dsn()
            with psycopg2.connect(dsn, connect_timeout=4) as conn:
                conn.autocommit = True
                with conn.cursor() as cur:
                    _ensure_watchdog_incidents_table(cur)
                    cur.execute(
                        """
                        UPDATE sports.watchdog_incidents
                        SET status = %s,
                            joe_user_id = %s,
                            joe_reply = %s,
                            resolution_summary = %s,
                            actions_executed = %s::jsonb,
                            resolved_at = CASE WHEN %s = 'resolved' THEN NOW() ELSE resolved_at END,
                            modified_at = NOW()
                        WHERE thread_ts = %s;
                        """,
                        (
                            new_status,
                            sender_user_id,
                            reply_text,
                            parsed.get("understood_intent", ""),
                            json.dumps(action_results),
                            new_status,
                            ts_key,
                        ),
                    )
        except Exception as db_exc:
            print(f"[watchdog-ai] Warning updating incident DB row: {db_exc}", file=sys.stderr)

    reply_lines = [f"✅ {parsed.get('reply_to_joe') or parsed.get('understood_intent') or 'Got it, Joe.'}"]
    if action_results:
        act_chips = []
        for ar in action_results:
            act_chips.append(f"`{ar.get('action')}` → *{ar.get('status')}* ({ar.get('detail', '')[:120]})")
        reply_lines.append("*Executed:* " + " | ".join(act_chips))
    if lesson:
        reply_lines.append(f"🧠 *Remembered:* {lesson}")
    if rule_added:
        reply_lines.append("📘 *Playbook updated* with your permanent rule.")
    reply_lines.append(f"_`{model_used}` • Joe-verified (`{sender_user_id}`)_")

    return {
        "authorized": True,
        "handled": True,
        "ok": True,
        "model": model_used,
        "actions_executed": action_results,
        "reply": "\n".join(reply_lines),
    }


def run_ai_watchdog_triage(
    warnings: list[dict],
    system: dict,
    pg: dict,
    cron_logs: dict,
    cluster_health: dict,
    dry_run: bool = False,
    force: bool = False,
    ask_joe_in_slack: bool = True,
) -> dict | None:
    """
    Invokes `gemini-4-hydrogen-high` with `watchdog_playbook.md` + `watchdog_incident_memory.json`
    + live telemetry whenever actionable warnings/anomalies exist.
    Posts diagnosis + numbered options to `#betsy-watchfrog` asking Joe how to resolve
    (never executes system actions without Joe's explicit approval in `#betsy-watchfrog`).
    """
    if os.environ.get("WATCHDOG_AI_ENABLED", "1").strip().lower() in ("0", "false", "no"):
        return None

    anomalies = (cluster_health or {}).get("anomalies") or []
    if not warnings and not anomalies and not force:
        return None

    sig = compute_issue_signature(warnings, cluster_health)
    ai_state = load_ai_state()
    now_ts = time.time()
    last_sig = ai_state.get("last_signature")
    last_ts = float(ai_state.get("last_run_ts") or 0.0)
    last_asked = bool((ai_state.get("last_result") or {}).get("asked_in_slack"))
    has_critical = any(w.get("level") == "critical" for w in (warnings or []))

    # Never let a prior --summary run (asked_in_slack=False) suppress a subsequent Slack alert in cron mode.
    if (
        not force
        and last_sig == sig
        and (now_ts - last_ts) < TRIAGE_COOLDOWN_SEC
        and (not ask_joe_in_slack or last_asked)
    ):
        return {
            "skipped": True,
            "reason": f"cooldown ({int(now_ts - last_ts)}s < {TRIAGE_COOLDOWN_SEC}s for signature {sig})",
            "last_triage": ai_state.get("last_result"),
        }
    if (
        not force
        and not has_critical
        and (now_ts - last_ts) < 300
        and (not ask_joe_in_slack or last_asked)
    ):
        return {
            "skipped": True,
            "reason": f"rate-limited ({int(now_ts - last_ts)}s since last AI triage)",
            "last_triage": ai_state.get("last_result"),
        }

    lock_fd = None
    try:
        lock_fd = open(AI_LOCK_PATH, "w", encoding="utf-8")
        os.set_inheritable(lock_fd.fileno(), False)
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_fd.write(f"{os.getpid()}:{now_ts}\n")
        lock_fd.flush()
    except BlockingIOError:
        return {"skipped": True, "reason": "another watchdog AI triage is already running"}
    except Exception:
        pass

    try:
        playbook_txt = PLAYBOOK_PATH.read_text(encoding="utf-8") if PLAYBOOK_PATH.is_file() else "(Playbook missing)"
        memory_entries = load_incident_memory()
        recent_mem = memory_entries[-15:]

        from venv_python import is_standalone_mode
        if is_standalone_mode():
            host_role = "standalone_primary"
        else:
            host_role = "mac_studio_primary" if sys.platform == "darwin" else "lightsail_web_replica"
        compact_telemetry = {
            "host_role": host_role,
            "timestamp_et": datetime.now(EASTERN).isoformat(),
            "active_warnings": warnings[:12],
            "cluster_health": cluster_health,
            "system": {
                "ram_percent_used": system.get("ram_percent_used"),
                "ram_available_mb": system.get("ram_available_mb"),
                "disk_percent_used": system.get("disk_percent_used"),
                "load_avg": system.get("load_avg"),
            },
            "postgres": {
                "status": pg.get("status"),
                "total_connections": pg.get("total_connections"),
                "logical_subscriptions": pg.get("logical_subscriptions"),
                "placeholder_count": len(pg.get("placeholder_start_times") or []),
                "model_stats_24h": pg.get("model_stats_24h"),
                "late_alerts_count": len(pg.get("late_alerts_24h") or []),
            },
            "services": (cron_logs or {}).get("services"),
            "cron_errors": (cron_logs or {}).get("cron_errors", [])[:5],
        }

        prompt = (
            "You are Betsy's Operations Watchfrog SRE Subagent.\n"
            "Analyze the live telemetry strictly using the Operational Playbook and Past Incident Memory below.\n"
            "IMPORTANT: Do NOT assume automatic execution — prepare clear, concise proposed options and ask Joe "
            "in `#betsy-watchfrog` how he would like to resolve the issue (taking into account any past preferences "
            "Joe gave in Incident Memory).\n"
            "Respond with ONLY a valid JSON object (no surrounding prose) matching this exact schema:\n"
            "{\n"
            '  "summary": "1-2 sentence technical diagnosis",\n'
            '  "playbook_rule": "PB-01..PB-08 or novel",\n'
            '  "root_cause": "concise root cause",\n'
            '  "severity": "healthy|warning|critical",\n'
            '  "proposed_actions": [{"action": "<one of: kill_duplicate_orphans, restart_service, restart_betsy_web_on_config_drift, restart_db_tunnel, heal_placeholder_start_times, trigger_jd_monitor_once, clear_stale_pid_files, pause_vsin, unpause_vsin, remember_only, escalate_only>", "target": "optional (for restart_service: betsy-web, betsy-slack-listener, betsy-playwright, or betsy-autopull)", "reason": "clear explanation of what this option does"}],\n'
            '  "question_for_joe": "direct, concise question asking Joe which option he wants or how to handle it",\n'
            '  "memory_lesson": "concise observation to remember"\n'
            "}\n\n"
            "=== OPERATIONAL PLAYBOOK ===\n"
            f"{playbook_txt}\n\n"
            "=== RECENT INCIDENT MEMORY (most recent last) ===\n"
            f"{json.dumps(recent_mem, indent=2)}\n\n"
            "=== LIVE TELEMETRY SNAPSHOT ===\n"
            f"{json.dumps(compact_telemetry, indent=2)}\n"
        )

        parsed, model_used, err = _run_agy_hydrogen(prompt, timeout_sec=150)
        if parsed is None:
            return {
                "ok": False,
                "model": model_used,
                "error": err,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

        report = {
            "ok": True,
            "model": model_used,
            "host_role": host_role,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "signature": sig,
            "playbook_rule": parsed.get("playbook_rule", "unknown"),
            "severity": parsed.get("severity", "warning"),
            "summary": parsed.get("summary", ""),
            "root_cause": parsed.get("root_cause", ""),
            "proposed_actions": parsed.get("proposed_actions") or [],
            "question_for_joe": parsed.get("question_for_joe", "How would you like me to resolve this?"),
            "memory_lesson": parsed.get("memory_lesson", ""),
            "awaiting_joe": True,
            "asked_in_slack": False,
            "thread_ts": None,
            "channel": None,
        }

        if ask_joe_in_slack and report["severity"] != "healthy":
            ok_post, posted_ts, ch_used = _post_watchfrog_question(host_role, report, dry_run=dry_run)
            report["asked_in_slack"] = ok_post
            report["thread_ts"] = posted_ts
            report["channel"] = ch_used
            if ok_post and posted_ts and not dry_run:
                _save_pending_incident_db(sig, host_role, ch_used, posted_ts, report, warnings)

        if not dry_run:
            memory_entries.append({
                "timestamp_et": datetime.now(EASTERN).strftime("%Y-%m-%d %H:%M ET"),
                "host": host_role,
                "rule": report["playbook_rule"],
                "warning_keys": [w.get("key") for w in (warnings or [])[:6]],
                "root_cause": report["root_cause"][:220],
                "status": "awaiting_joe_in_watchfrog" if report["asked_in_slack"] else "triaged",
                "lesson": report["memory_lesson"][:220],
            })
            save_incident_memory(memory_entries)
            ai_state["last_signature"] = sig
            ai_state["last_run_ts"] = now_ts
            ai_state["last_result"] = report
            save_ai_state(ai_state)

        return report
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                lock_fd.close()
            except Exception:
                pass
