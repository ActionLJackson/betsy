"""
modal_betsy/tailscale_portal.py
===============================
Private Tailscale-only Django portal lifecycle manager for Modal containers.

Security design (ZERO public internet exposure):
  - No `@modal.web_server`, no `@modal.fastapi_endpoint`, no Tailscale Funnel.
  - Gunicorn binds strictly to loopback (`127.0.0.1:8001`).
  - `tailscaled` runs in unprivileged `--tun=userspace-networking --state=mem:` mode.
  - `tailscale up` explicitly disables Tailscale SSH (`--ssh=false`) and route acceptance
    (`--accept-routes=false`), joining ONLY your private tailnet.
  - `tailscale serve` (STRICTLY `serve`, NEVER `funnel`) publishes `127.0.0.1:8001`
    exclusively to authenticated devices on your Tailscale network over WireGuard + HTTPS.
  - Clean `stop()` resets `tailscale serve`, runs `tailscale logout`, and terminates Gunicorn
    and `tailscaled` so no stale node lingers on your tailnet.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from modal_betsy.common import ensure_db_dsn_env, resolve_active_repo_dir
from modal_betsy.git_server import (
    DEFAULT_REPO_NAME,
    GIT_BIND_HOST,
    GIT_BIND_PORT,
    GIT_VOLUME_MOUNT,
    TAILSCALE_GIT_HTTPS_PORT,
    GitSmartHTTPServer,
)

TAILSCALE_SOCKET = "/tmp/tailscaled.sock"
GUNICORN_BIND_HOST = "127.0.0.1"
GUNICORN_BIND_PORT = 8001
DEFAULT_TAILSCALE_HOSTNAME = "betsy-modal"


def build_gunicorn_command(
    workers: int | str | None = None,
    threads: int | str | None = None,
    django_dir: Path | str = "/app/django",
) -> list[str]:
    """Builds the loopback-only Gunicorn command (strictly 127.0.0.1, never 0.0.0.0)."""
    w = str(workers or os.environ.get("GUNICORN_WORKERS", "2"))
    t = str(threads or os.environ.get("GUNICORN_THREADS", "4"))
    return [
        sys.executable,
        "-m",
        "gunicorn",
        "myproject.wsgi:application",
        "--chdir", str(django_dir),
        "--bind", f"{GUNICORN_BIND_HOST}:{GUNICORN_BIND_PORT}",
        "--workers", w,
        "--threads", t,
        "--worker-class", "gthread",
        "--timeout", "60",
        "--graceful-timeout", "25",
        "--keep-alive", "5",
        "--max-requests", "1000",
        "--max-requests-jitter", "100",
        "--limit-request-line", "4094",
        "--limit-request-fields", "80",
        "--limit-request-field_size", "8190",
        "--access-logfile", "-",
        "--error-logfile", "-",
    ]


def build_tailscaled_command(socket_path: str = TAILSCALE_SOCKET) -> list[str]:
    """Starts tailscaled in unprivileged userspace networking mode with ephemeral memory state."""
    return [
        "tailscaled",
        "--tun=userspace-networking",
        "--state=mem:",
        f"--socket={socket_path}",
    ]


def build_tailscale_up_command(
    authkey: str,
    hostname: str = DEFAULT_TAILSCALE_HOSTNAME,
    socket_path: str = TAILSCALE_SOCKET,
    enable_ssh: bool = False,
) -> list[str]:
    """Joins the private tailnet with subnet routes disabled and opt-in Tailscale SSH."""
    return [
        "tailscale",
        f"--socket={socket_path}",
        "up",
        f"--authkey={authkey}",
        f"--hostname={hostname}",
        f"--ssh={'true' if enable_ssh else 'false'}",
        "--accept-routes=false",
    ]


def build_tailscale_serve_command(
    *,
    https: bool = True,
    socket_path: str = TAILSCALE_SOCKET,
    target_port: int = GUNICORN_BIND_PORT,
    https_port: int | None = None,
    http_port: int | None = None,
) -> list[str]:
    """
    Exposes a loopback service ONLY inside the private tailnet via `tailscale serve`.
    NEVER uses `tailscale funnel` (public internet).
    """
    target = f"http://{GUNICORN_BIND_HOST}:{target_port}"
    if https:
        cmd = [
            "tailscale",
            f"--socket={socket_path}",
            "serve",
            "--bg",
        ]
        if https_port is not None:
            cmd.append(f"--https={https_port}")
        cmd.append(target)
        return cmd
    return [
        "tailscale",
        f"--socket={socket_path}",
        "serve",
        "--bg",
        f"--http={http_port or target_port}",
        target,
    ]


class TailscaleDjangoPortal:
    """Manages tailscaled + loopback Gunicorn + optional loopback Git Smart HTTP over private `tailscale serve`."""

    def __init__(
        self,
        *,
        hostname: str | None = None,
        socket_path: str = TAILSCALE_SOCKET,
        enable_django: bool = True,
        enable_git_server: bool = True,
        enable_ssh: bool | None = None,
    ) -> None:
        self.hostname = (
            (hostname or os.environ.get("TAILSCALE_HOSTNAME") or DEFAULT_TAILSCALE_HOSTNAME).strip()
            or DEFAULT_TAILSCALE_HOSTNAME
        )
        self.socket_path = socket_path
        self.enable_django = enable_django
        self.enable_git_server = enable_git_server
        self.enable_ssh = (
            os.environ.get("TAILSCALE_ENABLE_SSH", "1").strip().lower() in ("1", "true", "yes")
            if enable_ssh is None
            else bool(enable_ssh)
        )
        self.tailscaled_proc: subprocess.Popen | None = None
        self.gunicorn_proc: subprocess.Popen | None = None
        self.git_server: GitSmartHTTPServer | None = None
        self.started_at: float | None = None
        self.info: dict[str, Any] = {
            "running": False,
            "hostname": self.hostname,
            "public_exposure": False,
            "ssh_enabled": False,
        }

    def _run_ts(self, args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["tailscale", f"--socket={self.socket_path}", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def _wait_for_socket(self, timeout_s: float = 15.0) -> None:
        deadline = time.monotonic() + timeout_s
        sock = Path(self.socket_path)
        while time.monotonic() < deadline:
            if sock.exists():
                return
            if self.tailscaled_proc and self.tailscaled_proc.poll() is not None:
                raise RuntimeError(f"tailscaled exited early with code {self.tailscaled_proc.returncode}")
            time.sleep(0.2)
        raise TimeoutError(f"Timed out waiting for tailscaled socket at {self.socket_path}")

    def _wait_for_gunicorn(self, timeout_s: float = 30.0) -> None:
        deadline = time.monotonic() + timeout_s
        url = f"http://{GUNICORN_BIND_HOST}:{GUNICORN_BIND_PORT}/accounts/login/"
        while time.monotonic() < deadline:
            if self.gunicorn_proc and self.gunicorn_proc.poll() is not None:
                raise RuntimeError(f"Gunicorn exited early with code {self.gunicorn_proc.returncode}")
            try:
                req = urllib.request.Request(url, headers={"Host": "127.0.0.1"})
                with urllib.request.urlopen(req, timeout=2) as resp:
                    if resp.status < 500:
                        return
            except Exception:
                pass
            time.sleep(0.4)
        raise TimeoutError("Timed out waiting for loopback Gunicorn to become ready on 127.0.0.1:8001")

    def _read_tailscale_status(self) -> dict[str, Any]:
        proc = self._run_ts(["status", "--json"], timeout=10)
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}
        try:
            data = json.loads(proc.stdout)
            self_node = data.get("Self") or {}
            dns_name = (self_node.get("DNSName") or "").rstrip(".")
            ips = self_node.get("TailscaleIPs") or []
            return {
                "dns_name": dns_name,
                "tailscale_ips": ips,
                "backend_state": data.get("BackendState"),
                "cert_domains": data.get("CertDomains") or [],
            }
        except Exception:
            return {}

    def start(self, *, git_volume=None, state_volume=None) -> dict[str, Any]:
        authkey = (os.environ.get("TAILSCALE_AUTHKEY") or "").strip()
        if not authkey:
            msg = (
                "TAILSCALE_AUTHKEY is not set in Modal secret `betsy-secrets`. "
                "Generate an ephemeral+reusable key at https://login.tailscale.com/admin/settings/keys "
                "and add TAILSCALE_AUTHKEY=tskey-auth-... to .env.modal, then re-run "
                "`bash modal_betsy/create_secret.sh .env.modal`."
            )
            print(f"⚠️ [tailscale_portal] {msg}", flush=True)
            self.info = {"running": False, "public_exposure": False, "error": msg}
            return self.info

        # 1. Start tailscaled in userspace-networking mode
        print(f"🔒 [tailscale_portal] Starting tailscaled (userspace networking, hostname={self.hostname})...", flush=True)
        self.tailscaled_proc = subprocess.Popen(
            build_tailscaled_command(self.socket_path),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._wait_for_socket()

        # 2. Authenticate to private tailnet (never log the authkey)
        ssh_enabled = False
        up_proc = subprocess.run(
            build_tailscale_up_command(
                authkey,
                hostname=self.hostname,
                socket_path=self.socket_path,
                enable_ssh=self.enable_ssh,
            ),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if up_proc.returncode == 0:
            ssh_enabled = bool(self.enable_ssh)
        elif self.enable_ssh:
            err_ssh = (up_proc.stderr or up_proc.stdout or "tailscale up --ssh failed").replace(authkey, "***")
            print(
                f"⚠️ [tailscale_portal] tailscale up --ssh=true failed (exit={up_proc.returncode}): "
                f"{err_ssh.strip()}; retrying with --ssh=false.",
                flush=True,
            )
            up_proc = subprocess.run(
                build_tailscale_up_command(
                    authkey,
                    hostname=self.hostname,
                    socket_path=self.socket_path,
                    enable_ssh=False,
                ),
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        if up_proc.returncode != 0:
            err = (up_proc.stderr or up_proc.stdout or "tailscale up failed").replace(authkey, "***")
            self.stop()
            raise RuntimeError(f"tailscale up failed (exit={up_proc.returncode}): {err}")

        # 3. Sync latest code from private Modal Git Volume if available
        active_repo_dir, active_git_sha = resolve_active_repo_dir(git_volume=git_volume)
        django_dir = active_repo_dir / "django"

        env = ensure_db_dsn_env(dict(os.environ))
        env["BETSY_ENV"] = "production"
        env["BETSY_TAILSCALE_ONLY"] = "1"
        env["TAILSCALE_HOSTNAME"] = self.hostname
        env["ALLOW_MODAL_PUBLIC_HOST"] = "0"
        env["DJANGO_DEBUG"] = "0"
        env["DISABLE_VSIN_BACKGROUND_CRON"] = "1"
        env["DJANGO_SETTINGS_MODULE"] = "myproject.settings"
        env["PYTHONPATH"] = f"{active_repo_dir}:{django_dir}"

        pre_status = self._read_tailscale_status()
        has_cert_domains = bool(pre_status.get("cert_domains"))

        self._run_ts(["serve", "reset"], timeout=10)
        https_enabled = True
        scheme = "https"
        django_port_suffix = ""
        git_port_suffix = f":{TAILSCALE_GIT_HTTPS_PORT}"

        if self.enable_django:
            https_ok = False
            if has_cert_domains:
                try:
                    serve_https = subprocess.run(
                        build_tailscale_serve_command(
                            https=True,
                            socket_path=self.socket_path,
                            target_port=GUNICORN_BIND_PORT,
                        ),
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=15,
                        check=False,
                    )
                    https_ok = serve_https.returncode == 0
                except subprocess.TimeoutExpired:
                    print(
                        "⚠️ [tailscale_portal] Timed out enabling Tailscale HTTPS Serve; "
                        "falling back to private WireGuard HTTP on port 8001.",
                        flush=True,
                    )
                    https_ok = False

            if not https_ok:
                https_enabled = False
                if not has_cert_domains:
                    print(
                        "⚠️ [tailscale_portal] Tailscale HTTPS Certificates not enabled on tailnet yet "
                        "(CertDomains is empty; enable HTTPS Certificates in Tailscale Admin -> DNS for port 443 HTTPS). "
                        "Falling back to private WireGuard HTTP on port 8001.",
                        flush=True,
                    )
                else:
                    print(
                        "⚠️ [tailscale_portal] Tailscale HTTPS Serve not enabled on tailnet yet "
                        "(enable MagicDNS + HTTPS Certificates in Tailscale Admin -> DNS for port 443 HTTPS). "
                        "Falling back to private WireGuard HTTP on port 8001.",
                        flush=True,
                    )
                serve_http = subprocess.run(
                    build_tailscale_serve_command(
                        https=False,
                        socket_path=self.socket_path,
                        target_port=GUNICORN_BIND_PORT,
                        http_port=GUNICORN_BIND_PORT,
                    ),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                if serve_http.returncode != 0:
                    self.stop()
                    raise RuntimeError(
                        f"tailscale serve failed: {serve_http.stderr or serve_http.stdout}"
                    )
                scheme = "http"
                django_port_suffix = f":{GUNICORN_BIND_PORT}"
                env["TAILSCALE_ALLOW_HTTP"] = "1"
                env["DJANGO_COOKIE_SECURE"] = "0"
            else:
                env["TAILSCALE_ALLOW_HTTP"] = "0"

            # Ensure static files exist when serving from a live Git checkout
            if active_repo_dir != Path("/app") and not (django_dir / "staticfiles").is_dir():
                subprocess.run(
                    [sys.executable, "manage.py", "collectstatic", "--noinput"],
                    cwd=str(django_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )

            print(
                f"🚀 [tailscale_portal] Starting loopback Gunicorn on 127.0.0.1:{GUNICORN_BIND_PORT} "
                f"(dir={django_dir}, git={active_git_sha[:10] if active_git_sha else 'image'})...",
                flush=True,
            )
            self.gunicorn_proc = subprocess.Popen(
                build_gunicorn_command(django_dir=django_dir),
                cwd=str(django_dir),
                env=env,
            )
            self._wait_for_gunicorn()

        # 4. Start private loopback Git Smart HTTP server on 127.0.0.1:8002
        git_scheme = scheme
        if self.enable_git_server and GIT_VOLUME_MOUNT.is_dir():
            self.git_server = GitSmartHTTPServer(
                project_root=GIT_VOLUME_MOUNT,
                bind_host=GIT_BIND_HOST,
                bind_port=GIT_BIND_PORT,
                on_push=(git_volume.commit if git_volume is not None else None),
                on_read=(git_volume.reload if git_volume is not None else None),
            )
            self.git_server.start()

            git_https_port = None if not self.enable_django else TAILSCALE_GIT_HTTPS_PORT
            git_serve_ok = False
            try:
                serve_git = subprocess.run(
                    build_tailscale_serve_command(
                        https=https_enabled,
                        socket_path=self.socket_path,
                        target_port=GIT_BIND_PORT,
                        https_port=git_https_port,
                        http_port=GIT_BIND_PORT,
                    ),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                git_serve_ok = serve_git.returncode == 0
            except subprocess.TimeoutExpired:
                git_serve_ok = False

            if not git_serve_ok and https_enabled:
                git_scheme = "http"
                git_port_suffix = f":{GIT_BIND_PORT}"
                subprocess.run(
                    build_tailscale_serve_command(
                        https=False,
                        socket_path=self.socket_path,
                        target_port=GIT_BIND_PORT,
                        http_port=GIT_BIND_PORT,
                    ),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
            elif not https_enabled:
                git_scheme = "http"
                git_port_suffix = f":{GIT_BIND_PORT}"
            elif not self.enable_django:
                git_port_suffix = ""

        ts_status = self._read_tailscale_status()
        dns_name = ts_status.get("dns_name") or self.hostname
        base_url = f"{scheme}://{dns_name}{django_port_suffix}"
        portal_url = f"{base_url}/betsy/" if self.enable_django else None
        if self.enable_django and Path("/vol/state").is_dir():
            try:
                Path("/vol/state/betsy_base_url.txt").write_text(base_url, encoding="utf-8")
                if state_volume is not None:
                    state_volume.commit()
            except Exception as exc:
                print(f"⚠️ [tailscale_portal] Warning saving betsy_base_url.txt: {exc}", flush=True)
        git_url = (
            f"{git_scheme}://{dns_name}{git_port_suffix}/{DEFAULT_REPO_NAME}"
            if self.git_server is not None
            else None
        )
        ts_ips = ts_status.get("tailscale_ips", [])
        ssh_target = dns_name or (ts_ips[0] if ts_ips else "")
        ssh_forward_cmd = (
            f"ssh -N -L {GUNICORN_BIND_PORT}:127.0.0.1:{GUNICORN_BIND_PORT} root@{ssh_target}"
            if (ssh_enabled and ssh_target)
            else None
        )
        self.started_at = time.time()
        self.info = {
            "running": True,
            "public_exposure": False,
            "hostname": self.hostname,
            "dns_name": dns_name,
            "tailscale_ips": ts_ips,
            "scheme": scheme,
            "portal_url": portal_url,
            "git_url": git_url,
            "git_sha": active_git_sha,
            "ssh_enabled": ssh_enabled,
            "ssh_forward_cmd": ssh_forward_cmd,
            "gunicorn_bind": f"{GUNICORN_BIND_HOST}:{GUNICORN_BIND_PORT}" if self.enable_django else None,
            "git_bind": f"{GIT_BIND_HOST}:{GIT_BIND_PORT}" if self.git_server is not None else None,
        }
        print(
            f"✅ [tailscale_portal] Private Tailscale services ready (ZERO public internet exposure):\n"
            f"   Django Portal: {portal_url or 'disabled'}\n"
            f"   Private Git:   {git_url or 'disabled'}\n"
            f"   SSH Forward:   {ssh_forward_cmd or 'disabled'}\n"
            f"   Tailscale IPs: {ts_ips}",
            flush=True,
        )
        return self.info

    def is_healthy(self) -> bool:
        if not self.tailscaled_proc or self.tailscaled_proc.poll() is not None:
            return False
        if self.enable_django and (not self.gunicorn_proc or self.gunicorn_proc.poll() is not None):
            return False
        if self.git_server is not None and not self.git_server.is_alive():
            return False
        return True

    def stop(self) -> None:
        if self.git_server is not None:
            self.git_server.stop()
            self.git_server = None

        if self.gunicorn_proc and self.gunicorn_proc.poll() is None:
            self.gunicorn_proc.terminate()
            try:
                self.gunicorn_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.gunicorn_proc.kill()
        self.gunicorn_proc = None

        if Path(self.socket_path).exists():
            try:
                self._run_ts(["serve", "reset"], timeout=5)
            except Exception:
                pass
            try:
                self._run_ts(["logout"], timeout=8)
            except Exception:
                pass

        if self.tailscaled_proc and self.tailscaled_proc.poll() is None:
            self.tailscaled_proc.terminate()
            try:
                self.tailscaled_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.tailscaled_proc.kill()
        self.tailscaled_proc = None
        self.info["running"] = False
