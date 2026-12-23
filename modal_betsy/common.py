"""
modal_betsy/common.py
=====================
Shared Modal image definitions, safe secret/volume bindings, and subprocess runner
for Betsy's isolated daily-routine workers and hardened Gunicorn web server.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_NAME = os.environ.get("MODAL_BETSY_APP_NAME", "betsy-daily-routine")
SECRET_NAME = os.environ.get("MODAL_BETSY_SECRET_NAME", "betsy-secrets")
VOLUME_NAME = os.environ.get("MODAL_BETSY_VOLUME_NAME", "betsy-state")
GIT_VOLUME_NAME = os.environ.get("MODAL_BETSY_GIT_VOLUME_NAME", "betsy-git-repos")
AGENT_AUTH_VOLUME_NAME = os.environ.get("MODAL_BETSY_AGENT_AUTH_VOLUME_NAME", "betsy-app-agent-auth")
GIT_BRANCH = os.environ.get("MODAL_BETSY_GIT_BRANCH", "master3")
LIVE_CHECKOUT_DIR = Path("/tmp/betsy_live")
STATE_VOLUME_MOUNT = Path("/vol/state")
AGENT_AUTH_MOUNT = Path("/vol/agent-auth")
_STATE_COOKIE_FILES = (
    "vsin_cookies.pkl",
    "vsin_cookies.json",
    "vsin_cookies_alt.pkl",
    "vsin_cookies_alt.json",
    "julian_cookies.pkl",
    "julian_cookies.json",
    "pickalerts_cookies.pkl",
    "pickalerts_cookies.json",
)
_STATE_MUTABLE_FILES = (
    "sent_jd_pick_alerts.json",
    "sent_vsin_blogs_state.json",
    "last_jd_link.html",
    "last_somich_link.html",
    "last_blog_link.txt",
    "vsin_cookie_rotation.json",
)
_DEFAULT_GIT_VOLUME = None
_DEFAULT_STATE_VOLUME = None
_DEFAULT_AGENT_AUTH_VOLUME = None


def register_git_volume(vol) -> None:
    """Registers the Modal Git Volume so every worker reloads it before running scripts."""
    global _DEFAULT_GIT_VOLUME
    _DEFAULT_GIT_VOLUME = vol


def register_state_volume(vol) -> None:
    """Registers the Modal State Volume so cookies and dedup state sync across containers."""
    global _DEFAULT_STATE_VOLUME
    _DEFAULT_STATE_VOLUME = vol


def register_agent_auth_volume(vol) -> None:
    """Registers the Modal Agent Auth Volume for persistent Codex and Antigravity/Gemini CLI creds."""
    global _DEFAULT_AGENT_AUTH_VOLUME
    _DEFAULT_AGENT_AUTH_VOLUME = vol

# Packages from requirements.txt that require local desktop browsers and are unnecessary
# in stateless HTTP/API Modal containers.
_EXCLUDED_REQUIREMENTS = frozenset({
    "selenium",
    "webdriver-manager",
    "undetected-chromedriver",
})

# Strictly exclude local secrets, git metadata, logs, large archives, and data lakes
# from being copied into Modal container images.
IMAGE_IGNORE_PATTERNS: list[str] = [
    ".git",
    ".git/**",
    ".venv",
    ".venv/**",
    "**/__pycache__",
    "**/__pycache__/**",
    "**/*.pyc",
    "**/*.pyo",
    ".env",
    ".env.*",
    "**/.env",
    "**/.env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.crt",
    "*.log",
    "**/*.log",
    "*.bak",
    "**/*.bak",
    "*.tar",
    "*.tar.gz",
    "*.tgz",
    "*.gz",
    "*.zip",
    "*.sqlite3",
    "*.db",
    "*.parquet",
    "*.csv",
    "*.pdf",
    "data_lake",
    "data_lake/**",
    "todays_splits",
    "todays_splits/**",
    "pikkit/pikkit_splits",
    "pikkit/pikkit_splits/**",
    "notebooks",
    "notebooks/**",
    "training",
    "training/**",
    "gemini_tests",
    "gemini_tests/**",
    ".vscode",
    ".vscode/**",
    ".agents",
    ".agents/**",
    ".claude",
    ".claude/**",
    ".gemini",
    ".gemini/**",
]


def load_modal_python_packages(requirements_path: Path | None = None) -> list[str]:
    """Reads requirements.txt and filters out desktop-browser-only packages."""
    req_file = requirements_path or (REPO_ROOT / "requirements.txt")
    pkgs: list[str] = []
    if req_file.is_file():
        for raw_line in req_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            pkg_name = line.split(">=")[0].split("==")[0].split("<=")[0].split("<")[0].split(">")[0].split("[")[0].strip().lower()
            if pkg_name in _EXCLUDED_REQUIREMENTS:
                continue
            pkgs.append(line)
    # Ensure core runtime dependencies are always present
    required_floor = ("psycopg2-binary", "gunicorn", "whitenoise", "django-axes", "py-clob-client", "google-genai")
    present_names = {
        p.split(">=")[0].split("==")[0].split("<=")[0].split("<")[0].split(">")[0].split("[")[0].strip().lower()
        for p in pkgs
    }
    for req in required_floor:
        if req not in present_names:
            pkgs.append(req)
    return pkgs


def build_base_image():
    """Builds the shared Debian 3.12 container image with Betsy Python deps and repo code."""
    import modal

    packages = load_modal_python_packages()
    return (
        modal.Image.debian_slim(python_version="3.12")
        .apt_install("git", "gnupg", "libpq-dev", "libxml2", "libxslt1.1", "ca-certificates", "curl")
        .run_commands(
            "curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && apt-get install -y nodejs",
            "npm install -g @openai/codex@latest",
            "curl -fsSL https://antigravity.google/cli/install.sh | bash && ln -sf /root/.local/bin/agy /usr/local/bin/agy",
            "codex --version && agy --version",
        )
        .pip_install(*packages)
        .env({
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": "/app",
            "TZ": "America/New_York",
            "BETSY_ENV": "production",
            "BETSY_STANDALONE": "1",
            "DISABLE_VSIN_BACKGROUND_CRON": "1",
            "RUN_ALL_CRON": "0",
            "VSIN_CRON_ENABLED": "0",
            "CLOUDFLARE_PAUSED": "1",
            "OLLAMA_PAUSED": "1",
            "ALLM_PAUSED": "1",
            "AGY_BIN": "/usr/local/bin/agy",
        })
        .add_local_dir(
            str(REPO_ROOT),
            remote_path="/app",
            copy=True,
            ignore=IMAGE_IGNORE_PATTERNS,
        )
    )


def build_web_image():
    """Builds the web container image with Django static files pre-collected for WhiteNoise."""
    return build_base_image().run_commands(
        "cd /app/django && DJANGO_SECRET_KEY=build-only-collectstatic-key DJANGO_DEBUG=0 "
        "python manage.py collectstatic --noinput"
    )


def build_tailscale_web_image():
    """
    Builds the private Tailscale-only Django web image.
    Installs Tailscale for userspace networking (`tailscaled --tun=userspace-networking` +
    `tailscale serve`) so Betsy Django is reachable ONLY on your private Tailnet with zero
    public Modal web endpoints.
    """
    return build_web_image().run_commands(
        "curl -fsSL https://tailscale.com/install.sh | sh",
        "tailscale version",
    )


def _record_feed_heartbeats(heartbeat_keys: Iterable[str]) -> None:
    keys = [str(k).strip() for k in heartbeat_keys if str(k).strip()]
    if not keys:
        return
    dsn = (os.environ.get("SPORTS_DB_DSN") or os.environ.get("DATABASE_URL") or "").strip()
    if not dsn:
        return
    try:
        import psycopg2

        conn = psycopg2.connect(dsn, connect_timeout=8)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE SCHEMA IF NOT EXISTS sports;
                CREATE TABLE IF NOT EXISTS sports.source_feed_status (
                    source_key TEXT PRIMARY KEY,
                    last_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    note TEXT
                );
                """
            )
            for key in keys:
                cur.execute(
                    """
                    INSERT INTO sports.source_feed_status (source_key, last_updated_at, note)
                    VALUES (%s, NOW(), 'modal')
                    ON CONFLICT (source_key) DO UPDATE
                        SET last_updated_at = NOW(), note = 'modal';
                    """,
                    (key,),
                )
        conn.close()
    except Exception as exc:
        print(f"⚠️ [modal_betsy] Heartbeat update warning for {keys}: {exc}", flush=True)


def ensure_db_dsn_env(env: dict[str, str]) -> dict[str, str]:
    """Ensures both SPORTS_DB_DSN and DATABASE_URL are synchronized for scripts and Django."""
    out = dict(env)
    dsn = (out.get("SPORTS_DB_DSN") or "").strip()
    db_url = (out.get("DATABASE_URL") or "").strip()
    if not dsn and db_url:
        out["SPORTS_DB_DSN"] = db_url
    elif not db_url and dsn.startswith(("postgres://", "postgresql://")):
        out["DATABASE_URL"] = dsn
    return out


def resolve_active_repo_dir(
    *,
    git_volume=None,
    branch: str = GIT_BRANCH,
) -> tuple[Path, str | None]:
    """
    Resolves the active Betsy codebase directory inside a Modal container.
    If the private Modal Git Volume (`/vol/git/betsy.git`) is mounted and seeded with
    `branch`, reloads the volume and checks out the latest commit to `/tmp/betsy_live`
    so every worker automatically runs the latest pushed code without rebuilding images.
    Falls back cleanly to `/app` (or local `REPO_ROOT`) if unseeded.
    """
    fallback = Path("/app") if Path("/app").is_dir() else REPO_ROOT
    bare_repo = Path("/vol/git/betsy.git")
    if not bare_repo.is_dir():
        return fallback, None

    vol = git_volume if git_volume is not None else _DEFAULT_GIT_VOLUME
    try:
        if vol is not None:
            vol.reload()
        if not (bare_repo / "HEAD").is_file():
            return fallback, None
        from modal_betsy.git_server import checkout_branch_to_dir

        checkout_dir, sha = checkout_branch_to_dir(
            LIVE_CHECKOUT_DIR,
            repo_path=bare_repo,
            branch=branch,
        )
        if sha and checkout_dir.is_dir():
            return checkout_dir, sha
    except Exception as exc:
        print(f"⚠️ [modal_betsy] Git volume sync warning (falling back to {fallback}): {exc}", flush=True)
    return fallback, None


def sync_agent_auth(agent_auth_volume=None) -> list[str]:
    """Reloads `/vol/agent-auth` (when mounted) and symlinks Codex/Antigravity/Gemini dirs into $HOME."""
    vol = agent_auth_volume if agent_auth_volume is not None else _DEFAULT_AGENT_AUTH_VOLUME
    if not AGENT_AUTH_MOUNT.is_dir():
        return []
    try:
        if vol is not None:
            vol.reload()
    except Exception as exc:
        print(f"⚠️ [modal_betsy] Agent auth volume reload warning: {exc}", flush=True)
    home = Path.home()
    mappings = (
        ("codex", home / ".codex"),
        ("antigravity", home / ".antigravity"),
        ("config_antigravity", home / ".config" / "antigravity"),
        ("gemini", home / ".gemini"),
    )
    linked: list[str] = []
    for src_name, target in mappings:
        src = AGENT_AUTH_MOUNT / src_name
        if not src.is_dir():
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                if target.resolve() == src.resolve():
                    linked.append(src_name)
                    continue
                target.unlink()
            elif target.is_dir():
                if any(target.iterdir()):
                    continue
                target.rmdir()
            os.symlink(str(src), str(target))
            linked.append(src_name)
        except Exception as exc:
            print(f"⚠️ [modal_betsy] Failed linking agent auth {src_name} -> {target}: {exc}", flush=True)
    return linked


def sync_state_before(repo_dir: Path, state_volume=None) -> list[str]:
    """Reloads `/vol/state` (when mounted) and copies cookies + dedup state files into `repo_dir`."""
    sync_agent_auth()
    vol = state_volume if state_volume is not None else _DEFAULT_STATE_VOLUME
    if not STATE_VOLUME_MOUNT.is_dir():
        return []
    try:
        if vol is not None:
            vol.reload()
    except Exception as exc:
        print(f"⚠️ [modal_betsy] State volume reload warning: {exc}", flush=True)
    copied: list[str] = []
    for fname in (*_STATE_COOKIE_FILES, *_STATE_MUTABLE_FILES):
        src = STATE_VOLUME_MOUNT / fname
        if src.is_file():
            try:
                dst = repo_dir / fname
                shutil.copy2(src, dst)
                copied.append(fname)
            except Exception as exc:
                print(f"⚠️ [modal_betsy] Failed copying {fname} from /vol/state: {exc}", flush=True)
    return copied


def sync_state_after(repo_dir: Path, state_volume=None) -> list[str]:
    """Copies updated mutable dedup/cursor state files back to `/vol/state` and commits volume."""
    vol = state_volume if state_volume is not None else _DEFAULT_STATE_VOLUME
    if not STATE_VOLUME_MOUNT.is_dir():
        return []
    updated: list[str] = []
    for fname in _STATE_MUTABLE_FILES:
        src = repo_dir / fname
        if src.is_file():
            dst = STATE_VOLUME_MOUNT / fname
            try:
                if not dst.is_file() or src.read_bytes() != dst.read_bytes():
                    shutil.copy2(src, dst)
                    updated.append(fname)
            except Exception as exc:
                print(f"⚠️ [modal_betsy] Failed persisting {fname} to /vol/state: {exc}", flush=True)
    if updated and vol is not None:
        try:
            vol.commit()
        except Exception as exc:
            print(f"⚠️ [modal_betsy] State volume commit warning: {exc}", flush=True)
    return updated


def run_repo_script(
    script_rel_path: str,
    args: Sequence[str] = (),
    timeout_sec: int = 240,
    heartbeat_keys: Sequence[str] = (),
    require_db: bool = True,
    git_volume=None,
    commit_state: bool = False,
) -> dict:
    """
    Runs a Betsy repo Python script inside the latest `/vol/git/betsy.git` checkout
    (falling back to `/app`) with strict timeout, streamed logs, and optional
    `sports.source_feed_status` heartbeat recording.
    """
    repo_dir, active_sha = resolve_active_repo_dir(git_volume=git_volume)
    script_path = repo_dir / script_rel_path
    if not script_path.is_file():
        return {
            "ok": False,
            "script": script_rel_path,
            "error": f"Script not found: {script_path}",
            "returncode": -1,
            "duration_s": 0.0,
        }

    sync_state_before(repo_dir)

    env = ensure_db_dsn_env(dict(os.environ))
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONPATH"] = f"{repo_dir}:{repo_dir / 'django'}:{env.get('PYTHONPATH', '')}".rstrip(":")
    env["PATH"] = f"/usr/local/bin:/root/.local/bin:{env.get('PATH', '')}"
    env.setdefault("AGY_BIN", "/usr/local/bin/agy")
    env["BETSY_VENV_REEXEC"] = "1"  # Modal container python already has all dependencies
    if not (env.get("BETSY_BASE_URL") or "").strip():
        base_url_file = STATE_VOLUME_MOUNT / "betsy_base_url.txt"
        if base_url_file.is_file():
            try:
                saved_url = base_url_file.read_text(encoding="utf-8").strip().rstrip("/")
                if saved_url:
                    env["BETSY_BASE_URL"] = saved_url
            except Exception:
                pass

    if require_db and not (env.get("SPORTS_DB_DSN") or env.get("DATABASE_URL") or env.get("PGHOST")):
        msg = (
            "Missing database connection env (`SPORTS_DB_DSN` or `DATABASE_URL`). "
            f"Populate Modal Secret `{SECRET_NAME}` before running `{script_rel_path}`."
        )
        print(f"❌ [modal_betsy] {msg}", flush=True)
        return {
            "ok": False,
            "script": script_rel_path,
            "error": msg,
            "returncode": 2,
            "duration_s": 0.0,
        }

    cmd = [sys.executable, "-u", str(script_path), *[str(a) for a in args]]
    started = time.monotonic()
    sha_tag = f" [git:{active_sha[:10]}]" if active_sha else ""
    print(f"🚀 [modal_betsy]{sha_tag} Running: {' '.join(cmd)} (timeout={timeout_sec}s)", flush=True)

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        duration_s = round(time.monotonic() - started, 2)
        if proc.stdout:
            print(proc.stdout[-8000:], flush=True)
        if proc.stderr:
            print(proc.stderr[-4000:], file=sys.stderr, flush=True)

        ok = proc.returncode == 0
        if ok and heartbeat_keys:
            _record_feed_heartbeats(heartbeat_keys)

        status_icon = "✅" if ok else "❌"
        print(
            f"{status_icon} [modal_betsy] Finished {script_rel_path} "
            f"(exit={proc.returncode}, {duration_s}s)",
            flush=True,
        )
        return {
            "ok": ok,
            "script": script_rel_path,
            "args": list(args),
            "returncode": proc.returncode,
            "duration_s": duration_s,
            "tail": (proc.stdout or proc.stderr or "")[-1200:],
        }
    except subprocess.TimeoutExpired as exc:
        duration_s = round(time.monotonic() - started, 2)
        print(f"⏰ [modal_betsy] Timed out: {script_rel_path} after {timeout_sec}s", flush=True)
        return {
            "ok": False,
            "script": script_rel_path,
            "args": list(args),
            "returncode": 124,
            "duration_s": duration_s,
            "error": f"Timeout after {timeout_sec}s",
            "tail": str(exc.stdout or "")[-800:],
        }
    finally:
        if commit_state:
            sync_state_after(repo_dir)
