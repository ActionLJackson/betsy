#!/usr/bin/env python3
"""
setup_tailscale.py

Idempotent Linux helper for Betsy (`betsy-web-4gb`) that:
1. Installs Tailscale via official install script if missing.
2. Enables & starts `tailscaled` and OpenSSH (`ssh`), and allows `tailscale0` in `ufw`.
3. Initiates `sudo tailscale up --hostname=betsy --qr=false` in the background if logged out,
   posting any required device authorization URL once to Slack `#betsy-knn` (never exposing
   AuthURL in public telemetry).
4. Returns non-sensitive status metadata for `betsy_watchdog.py` (`health_summary.json`).
"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
POST_SLACK_PY = os.path.join(REPO_DIR, "post_slack.py")
SLACK_CHANNEL = "betsy-knn"

LOCK_FILE = "/tmp/betsy_tailscale_setup.lock"
UP_LOG_FILE = "/tmp/tailscale_up.log"
LAST_AUTH_URL_FILE = "/tmp/betsy_tailscale_last_auth_url.txt"
CONNECTED_IP_FILE = "/tmp/betsy_tailscale_connected_ip.txt"


def _run(cmd, timeout=30, check=False):
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=check,
    )


def _post_slack(message):
    if not os.path.isfile(POST_SLACK_PY):
        return False
    try:
        res = subprocess.run(
            [sys.executable, POST_SLACK_PY, message, SLACK_CHANNEL],
            cwd=REPO_DIR,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return res.returncode == 0
    except Exception as exc:
        print(f"[tailscale] Warning: Slack post failed: {exc}", file=sys.stderr)
        return False


def _read_file_stripped(path):
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
    except Exception:
        pass
    return ""


def _write_file(path, text):
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass


def _get_ssh_listeners():
    try:
        res = _run(["ss", "-tln"], timeout=5)
        if res.returncode == 0:
            listeners = []
            for line in res.stdout.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 4 and (parts[3].endswith(":22") or ":22 " in line):
                    listeners.append(parts[3])
            return listeners
    except Exception:
        pass
    return []


def _parse_tailscale_status():
    ts_bin = shutil.which("tailscale")
    if not ts_bin:
        return None
    for cmd in ([ts_bin, "status", "--json"], ["sudo", "-n", ts_bin, "status", "--json"]):
        try:
            res = _run(cmd, timeout=8)
            if res.stdout and res.stdout.strip():
                return json.loads(res.stdout)
        except Exception:
            pass
    return None


def _get_tailscaled_service_state():
    try:
        res = _run(["systemctl", "is-active", "tailscaled"], timeout=5)
        return (res.stdout or res.stderr or "unknown").strip()
    except Exception:
        return "unknown"


def _sanitize_diag(text):
    if not text:
        return None
    redacted = re.sub(r"https://login\.tailscale\.com/\S+", "[REDACTED_AUTH_URL]", text)
    return " ".join(redacted.split())[-240:] or None


def _extract_auth_url_from_log():
    text = _read_file_stripped(UP_LOG_FILE)
    if not text:
        return ""
    m = re.search(r"https://login\.tailscale\.com/\S+", text)
    return m.group(0).rstrip(".,)") if m else ""


def ensure_tailscale(dry_run=False, verbose=True):
    """
    Ensures Tailscale is installed, `tailscaled` + `ssh` + `ufw` are configured on Linux,
    and initiates `tailscale up` if authentication is needed.
    Returns a safe dict suitable for `health_summary.json` (never includes AuthURL).
    """
    if not sys.platform.startswith("linux"):
        return {
            "supported": False,
            "installed": bool(shutil.which("tailscale")),
            "backend_state": "non_linux",
            "tailscale_ip": None,
        }

    if dry_run:
        st = _parse_tailscale_status() or {}
        ips = st.get("TailscaleIPs") or []
        ipv4 = next((ip for ip in ips if ip.startswith("100.")), None)
        return {
            "supported": True,
            "installed": bool(shutil.which("tailscale")),
            "backend_state": st.get("BackendState", "unknown"),
            "tailscale_ip": ipv4,
            "ssh_listeners": _get_ssh_listeners(),
        }

    lock_fd = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        st = _parse_tailscale_status() or {}
        ips = st.get("TailscaleIPs") or []
        ipv4 = next((ip for ip in ips if ip.startswith("100.")), None)
        return {
            "supported": True,
            "installed": bool(shutil.which("tailscale")),
            "backend_state": st.get("BackendState", "busy"),
            "tailscale_ip": ipv4,
            "ssh_listeners": _get_ssh_listeners(),
        }

    try:
        # 1. Install Tailscale if missing
        if not shutil.which("tailscale"):
            if verbose:
                print("[tailscale] Tailscale binary not found; installing via https://tailscale.com/install.sh ...", flush=True)
            install_res = _run(
                ["bash", "-c", "curl -fsSL https://tailscale.com/install.sh | sudo -n sh"],
                timeout=240,
            )
            if install_res.returncode != 0:
                err_msg = (install_res.stderr or install_res.stdout or "install failed").strip()[-300:]
                if verbose:
                    print(f"[tailscale] ERROR installing Tailscale: {err_msg}", flush=True)
                return {
                    "supported": True,
                    "installed": False,
                    "backend_state": "install_failed",
                    "tailscale_ip": None,
                    "error": err_msg,
                    "ssh_listeners": _get_ssh_listeners(),
                }
            if verbose:
                print("[tailscale] SUCCESS: Tailscale package installed.", flush=True)

        # 2. Ensure tailscaled, OpenSSH, and UFW on tailscale0 are active
        _run(["sudo", "-n", "systemctl", "unmask", "tailscaled", "tailscaled.service"], timeout=10)
        ts_start = _run(["sudo", "-n", "systemctl", "enable", "--now", "tailscaled"], timeout=20)
        _run(["sudo", "-n", "systemctl", "unmask", "ssh", "ssh.socket"], timeout=10)
        _run(["sudo", "-n", "systemctl", "enable", "--now", "ssh"], timeout=15)
        _run(["sudo", "-n", "systemctl", "enable", "--now", "ssh.socket"], timeout=15)
        if shutil.which("ufw"):
            _run(["sudo", "-n", "ufw", "allow", "in", "on", "tailscale0"], timeout=15)
            _run(["sudo", "-n", "ufw", "allow", "22/tcp"], timeout=15)

        # 3. Inspect current Tailscale status
        st = _parse_tailscale_status() or {}
        backend_state = st.get("BackendState") or "Unknown"
        ips = st.get("TailscaleIPs") or []
        ipv4 = next((ip for ip in ips if ip.startswith("100.")), None)
        auth_url = (st.get("AuthURL") or "").strip()

        # 4. If not Running, start `sudo tailscale up` detached and capture AuthURL or Running state
        if backend_state != "Running":
            up_running = _run(["pgrep", "-f", "tailscale up"], timeout=5).returncode == 0
            if not up_running or not (auth_url or _extract_auth_url_from_log()):
                if verbose:
                    print(f"[tailscale] BackendState={backend_state}; launching 'sudo tailscale up --hostname=betsy' ...", flush=True)
                with open(UP_LOG_FILE, "w", encoding="utf-8") as log_f:
                    subprocess.Popen(
                        ["sudo", "-n", "tailscale", "up", "--hostname=betsy", "--qr=false"],
                        stdout=log_f,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )

                for _ in range(12):
                    time.sleep(1.0)
                    st = _parse_tailscale_status() or {}
                    backend_state = st.get("BackendState") or "Unknown"
                    ips = st.get("TailscaleIPs") or []
                    ipv4 = next((ip for ip in ips if ip.startswith("100.")), None)
                    auth_url = (st.get("AuthURL") or "").strip() or _extract_auth_url_from_log()
                    if backend_state == "Running" and ipv4:
                        break
                    if auth_url:
                        break

        if not auth_url and backend_state != "Running":
            auth_url = _extract_auth_url_from_log()

        # 5. Handle notifications
        if backend_state == "Running" and ipv4:
            prev_ip = _read_file_stripped(CONNECTED_IP_FILE)
            if prev_ip != ipv4:
                _run(["sudo", "-n", "systemctl", "reload-or-restart", "ssh"], timeout=15)
                _write_file(CONNECTED_IP_FILE, ipv4)
                _post_slack(
                    f"✅ *Tailscale Connected on Betsy (`betsy-web-4gb`)*\n"
                    f"• Tailscale IPv4: `{ipv4}`\n"
                    f"• OpenSSH & UFW (`tailscale0`) ready for `ssh betsy`."
                )
            if verbose:
                print(f"[tailscale] SUCCESS: Connected to Tailnet with IP {ipv4}", flush=True)
        elif auth_url:
            if verbose:
                print(f"[tailscale] ACTION REQUIRED — Authorize Betsy in Tailscale: {auth_url}", flush=True)
            last_posted = _read_file_stripped(LAST_AUTH_URL_FILE)
            if last_posted != auth_url:
                if _post_slack(
                    f"🔐 *Tailscale Re-installed on Betsy (`betsy-web-4gb`)*\n"
                    f"Click to authorize & connect Betsy to your Tailnet:\n{auth_url}"
                ):
                    _write_file(LAST_AUTH_URL_FILE, auth_url)

        self_node = st.get("Self") or {}
        diag_raw = _read_file_stripped(UP_LOG_FILE) or (ts_start.stderr if ts_start.returncode != 0 else "")
        return {
            "supported": True,
            "installed": True,
            "tailscaled_service": _get_tailscaled_service_state(),
            "backend_state": backend_state,
            "tailscale_ip": ipv4,
            "dns_name": (self_node.get("DNSName") or "").rstrip(".") or None,
            "auth_pending": bool(auth_url and backend_state != "Running"),
            "ssh_listeners": _get_ssh_listeners(),
            "diag": _sanitize_diag(diag_raw) if backend_state != "Running" else None,
        }
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            lock_fd.close()
        except Exception:
            pass


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    result = ensure_tailscale(dry_run=dry, verbose=True)
    print(json.dumps(result, indent=2))

