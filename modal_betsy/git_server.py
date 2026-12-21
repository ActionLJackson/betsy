"""
modal_betsy/git_server.py
=========================
Zero-public-exposure Private Git Server backed by a persistent Modal Volume
(`/vol/git/betsy.git`).

Two private access paths (ZERO public internet exposure):
  1. Authenticated Modal CLI bundle push (`apply_git_bundle` / `job_git_receive_bundle`):
     Pushes `master3` straight into `/vol/git/betsy.git` over Modal's authenticated gRPC API.
  2. Tailscale-only Git Smart HTTP (`GitSmartHTTPServer` wrapping `git-http-backend`):
     Binds strictly to `127.0.0.1:8002` and is exposed ONLY inside your private Tailnet via
     `tailscale serve --bg --https=8443 http://127.0.0.1:8002` (never `funnel`).
     Protected with HTTP Basic Auth (`BETSY_GIT_TOKEN` in `betsy-secrets`) and commits
     the Modal Volume immediately after every `git push` (`git-receive-pack`).

Every Modal worker mounts `/vol/git` and calls `checkout_branch_to_dir()` to run the
latest pushed `master3` code without needing GitHub, Azure DevOps, or image rebuilds.
"""

from __future__ import annotations

import base64
import hmac
import os
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

GIT_VOLUME_MOUNT = Path("/vol/git")
DEFAULT_REPO_NAME = "betsy.git"
DEFAULT_BRANCH = "master3"
GIT_BIND_HOST = "127.0.0.1"
GIT_BIND_PORT = 8002
TAILSCALE_GIT_HTTPS_PORT = 8443


def find_git_http_backend() -> str:
    """Locates Debian/Linux `git-http-backend` binary."""
    for candidate in (
        "/usr/lib/git-core/git-http-backend",
        "/usr/libexec/git-core/git-http-backend",
    ):
        if Path(candidate).is_file():
            return candidate
    proc = subprocess.run(["git", "--exec-path"], capture_output=True, text=True, check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        p = Path(proc.stdout.strip()) / "git-http-backend"
        if p.is_file():
            return str(p)
    raise FileNotFoundError("git-http-backend not found; ensure `git` is installed in the container image.")


def ensure_bare_repo(
    repo_path: Path | str = GIT_VOLUME_MOUNT / DEFAULT_REPO_NAME,
    default_branch: str = DEFAULT_BRANCH,
) -> Path:
    """Initializes `/vol/git/betsy.git` as a bare repository if missing and enables http-backend push."""
    repo = Path(repo_path)
    repo.parent.mkdir(parents=True, exist_ok=True)
    if not (repo / "HEAD").is_file():
        subprocess.run(
            ["git", "init", "--bare", f"--initial-branch={default_branch}", str(repo)],
            check=True,
            capture_output=True,
            text=True,
        )
    # Allow Smart HTTP push (still strictly loopback + Tailnet + Basic Auth gated)
    subprocess.run(
        ["git", f"--git-dir={repo}", "config", "http.receivepack", "true"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", f"--git-dir={repo}", "config", "receive.denyNonFastForwards", "false"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", f"--git-dir={repo}", "symbolic-ref", "HEAD", f"refs/heads/{default_branch}"],
        check=False,
        capture_output=True,
        text=True,
    )
    return repo


def get_repo_status(
    repo_path: Path | str = GIT_VOLUME_MOUNT / DEFAULT_REPO_NAME,
    branch: str = DEFAULT_BRANCH,
) -> dict[str, Any]:
    """Returns current branch HEAD SHA, commit subject/date, and ref summary for the bare repo."""
    repo = Path(repo_path)
    if not (repo / "HEAD").is_file():
        return {"initialized": False, "repo_path": str(repo), "branch": branch}

    rev = subprocess.run(
        ["git", f"--git-dir={repo}", "rev-parse", "--verify", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if rev.returncode != 0:
        return {
            "initialized": True,
            "has_branch": False,
            "repo_path": str(repo),
            "branch": branch,
        }

    sha = rev.stdout.strip()
    log = subprocess.run(
        ["git", f"--git-dir={repo}", "log", "-1", "--format=%H|%ci|%an|%s", sha],
        capture_output=True,
        text=True,
        check=False,
    )
    parts = (log.stdout.strip().split("|", 3) if log.returncode == 0 else [])
    count_proc = subprocess.run(
        ["git", f"--git-dir={repo}", "rev-list", "--count", sha],
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "initialized": True,
        "has_branch": True,
        "repo_path": str(repo),
        "branch": branch,
        "head_sha": sha,
        "short_sha": sha[:10],
        "commit_date": parts[1] if len(parts) > 1 else "",
        "author": parts[2] if len(parts) > 2 else "",
        "subject": parts[3] if len(parts) > 3 else "",
        "commit_count": int(count_proc.stdout.strip()) if count_proc.returncode == 0 and count_proc.stdout.strip().isdigit() else None,
    }


def apply_git_bundle(
    bundle_bytes: bytes,
    *,
    repo_path: Path | str = GIT_VOLUME_MOUNT / DEFAULT_REPO_NAME,
    branch: str = DEFAULT_BRANCH,
    force: bool = False,
) -> dict[str, Any]:
    """
    Imports a git bundle directly into the bare repository on the Modal Volume,
    updating `refs/heads/<branch>` cleanly.
    """
    repo = ensure_bare_repo(repo_path, default_branch=branch)
    with tempfile.NamedTemporaryFile(prefix="betsy_push_", suffix=".bundle", delete=False) as tmp:
        tmp.write(bundle_bytes)
        bundle_path = Path(tmp.name)

    try:
        refspec = f"{'+' if force else ''}refs/heads/{branch}:refs/heads/{branch}"
        proc = subprocess.run(
            ["git", f"--git-dir={repo}", "fetch", str(bundle_path), refspec],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git fetch from bundle failed: {proc.stderr or proc.stdout}")
        subprocess.run(
            ["git", f"--git-dir={repo}", "symbolic-ref", "HEAD", f"refs/heads/{branch}"],
            check=False,
            capture_output=True,
            text=True,
        )
        return get_repo_status(repo, branch=branch)
    finally:
        bundle_path.unlink(missing_ok=True)


def checkout_branch_to_dir(
    target_dir: Path | str,
    *,
    repo_path: Path | str = GIT_VOLUME_MOUNT / DEFAULT_REPO_NAME,
    branch: str = DEFAULT_BRANCH,
) -> tuple[Path, str | None]:
    """
    Checks out `branch` from the bare Modal Volume repo into `target_dir` (e.g. `/tmp/betsy_live`).
    Returns `(target_path, head_sha)`. Fast incremental update if `target_dir` already exists.
    """
    repo = Path(repo_path)
    target = Path(target_dir)
    if not (repo / "HEAD").is_file():
        return target, None

    rev = subprocess.run(
        ["git", f"--git-dir={repo}", "rev-parse", "--verify", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if rev.returncode != 0:
        return target, None
    want_sha = rev.stdout.strip()

    # Fast path: already checked out at exact SHA
    marker = target / ".modal_git_sha"
    if target.is_dir() and marker.is_file() and marker.read_text(encoding="utf-8").strip() == want_sha:
        return target, want_sha

    if (target / ".git").is_dir():
        subprocess.run(
            ["git", "-C", str(target), "fetch", "--depth", "1", str(repo), f"refs/heads/{branch}:refs/remotes/modal/{branch}"],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "-C", str(target), "checkout", "-B", branch, f"refs/remotes/modal/{branch}"],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "-C", str(target), "reset", "--hard", f"refs/remotes/modal/{branch}"],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--no-hardlinks", "--branch", branch, "--single-branch", "--depth", "1", str(repo), str(target)],
            check=True,
            capture_output=True,
            text=True,
        )

    marker.write_text(want_sha, encoding="utf-8")
    return target, want_sha


def verify_basic_auth(auth_header: str | None, expected_token: str) -> bool:
    """Verifies HTTP Basic Auth password (or username) against `expected_token` in constant time."""
    if not expected_token:
        return True
    if not auth_header or not auth_header.startswith("Basic "):
        return False
    try:
        raw = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
    except Exception:
        return False
    if ":" not in raw:
        return False
    user, password = raw.split(":", 1)
    return hmac.compare_digest(password, expected_token) or hmac.compare_digest(user, expected_token)


def parse_cgi_response(raw_stdout: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
    """Parses CGI headers + body emitted by `git-http-backend`."""
    sep = b"\r\n\r\n"
    idx = raw_stdout.find(sep)
    if idx == -1:
        sep = b"\n\n"
        idx = raw_stdout.find(sep)
    if idx == -1:
        return 500, [("Content-Type", "text/plain")], b"Invalid CGI output from git-http-backend"

    header_blob = raw_stdout[:idx].decode("iso-8859-1")
    body = raw_stdout[idx + len(sep):]
    status_code = 200
    headers: list[tuple[str, str]] = []
    for line in header_blob.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k_strip = k.strip()
        v_strip = v.strip()
        if k_strip.lower() == "status":
            try:
                status_code = int(v_strip.split()[0])
            except Exception:
                status_code = 200
        else:
            headers.append((k_strip, v_strip))
    return status_code, headers, body


class GitSmartHTTPServer:
    """
    Loopback-only (`127.0.0.1:8002`) Git Smart HTTP server backed by `git-http-backend`.
    Intended to be exposed ONLY over your private Tailscale tailnet via `tailscale serve`.
    """

    def __init__(
        self,
        *,
        project_root: Path | str = GIT_VOLUME_MOUNT,
        bind_host: str = GIT_BIND_HOST,
        bind_port: int = GIT_BIND_PORT,
        auth_token: str | None = None,
        on_push: Callable[[], None] | None = None,
        on_read: Callable[[], None] | None = None,
    ) -> None:
        if bind_host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"GitSmartHTTPServer must bind strictly to loopback, got {bind_host!r}")
        self.project_root = Path(project_root)
        self.bind_host = bind_host
        self.bind_port = int(bind_port)
        self.auth_token = (auth_token if auth_token is not None else os.environ.get("BETSY_GIT_TOKEN", "")).strip()
        self.on_push = on_push
        self.on_read = on_read
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._backend_bin = find_git_http_backend()

    def start(self) -> None:
        ensure_bare_repo(self.project_root / DEFAULT_REPO_NAME)
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                print(f"[modal-git] {self.address_string()} - {fmt % args}", flush=True)

            def _handle_git(self) -> None:
                if not verify_basic_auth(self.headers.get("Authorization"), server_ref.auth_token):
                    body = b"Authentication required\n"
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="Betsy Private Modal Git"')
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                parsed = urlsplit(self.path)
                path_info = parsed.path
                if path_info in ("/", "/healthz"):
                    info = get_repo_status(server_ref.project_root / DEFAULT_REPO_NAME)
                    payload = (f"Betsy Private Modal Git OK ({info.get('short_sha', 'empty')})\n").encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                if server_ref.on_read:
                    try:
                        server_ref.on_read()
                    except Exception:
                        pass

                content_length = int(self.headers.get("Content-Length", "0") or "0")
                req_body = self.rfile.read(content_length) if content_length > 0 else b""

                cgi_env = {
                    **os.environ,
                    "GIT_PROJECT_ROOT": str(server_ref.project_root),
                    "GIT_HTTP_EXPORT_ALL": "1",
                    "PATH_INFO": path_info,
                    "QUERY_STRING": parsed.query,
                    "REQUEST_METHOD": self.command,
                    "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                    "CONTENT_LENGTH": str(len(req_body)),
                    "REMOTE_USER": "betsy",
                    "REMOTE_ADDR": self.client_address[0],
                    "HTTP_GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
                }
                proc = subprocess.run(
                    [server_ref._backend_bin],
                    input=req_body,
                    capture_output=True,
                    env=cgi_env,
                    timeout=300,
                    check=False,
                )
                status, headers, resp_body = parse_cgi_response(proc.stdout)

                if (
                    self.command == "POST"
                    and path_info.endswith("/git-receive-pack")
                    and 200 <= status < 300
                    and server_ref.on_push
                ):
                    try:
                        server_ref.on_push()
                        print("✅ [modal-git] Committed git push to Modal Volume.", flush=True)
                    except Exception as exc:
                        print(f"⚠️ [modal-git] Volume commit warning after push: {exc}", flush=True)

                self.send_response(status)
                has_cl = False
                for k, v in headers:
                    if k.lower() == "content-length":
                        has_cl = True
                    self.send_header(k, v)
                if not has_cl:
                    self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)

            def do_GET(self) -> None:
                self._handle_git()

            def do_POST(self) -> None:
                self._handle_git()

        self._httpd = ThreadingHTTPServer((self.bind_host, self.bind_port), _Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="modal-git-http")
        self._thread.start()
        print(
            f"📦 [modal-git] Private Git Smart HTTP server bound to {self.bind_host}:{self.bind_port} "
            f"(root={self.project_root}, auth={'enabled' if self.auth_token else 'tailnet-only'})",
            flush=True,
        )

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        self._thread = None
