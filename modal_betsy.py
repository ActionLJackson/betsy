#!/usr/bin/env python3
"""
modal_betsy.py — Modal Web Replica (via cloudflared) + On-Demand Inference for Betsy.

Architecture:
1. BetsyReplica (min_containers=1, region="us-east"):
   - Connects privately to Mac Studio PostgreSQL (127.0.0.1:5432) via
     `cloudflared access tcp` + Cloudflare Access Service Token (`betsy-pg.gpt-bet.com`).
   - Runs Gunicorn (`myproject.wsgi:application`) on `127.0.0.1:8001` with
     `DISABLE_VSIN_BACKGROUND_CRON=1` and the shared `DJANGO_SECRET_KEY`.
   - Joins the remote-managed `betsy-app` Cloudflare Tunnel ONLY after both
     PostgreSQL and Gunicorn pass live startup checks, giving automatic zero-cost
     Cloudflare Edge load-balancing & failover alongside Mac Studio.
2. run_inference / run_gpu_inference (min_containers=0 -> $0 when idle):
   - Burst CPU (or L4 GPU) serverless functions for occasional ML / LLM inference,
     with optional private PostgreSQL tunnel access to `sports`.

Deploy:
    modal deploy /Users/joe/git/betsy/modal_betsy.py

Check live replica + inference health:
    modal run /Users/joe/git/betsy/modal_betsy.py
"""

from __future__ import annotations

from contextlib import contextmanager
import os
import pathlib
import platform
import signal
import socket
import subprocess
import threading
import time
import urllib.request
from typing import Any

import modal

APP_NAME = "betsy-app"
SECRET_NAME = "betsy-modal-secrets"
LOCAL_BETSY_ROOT = pathlib.Path(__file__).resolve().parent
REMOTE_BETSY_ROOT = "/app/betsy"
REMOTE_DJANGO_DIR = "/app/betsy/django"

SKIP_TOP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "selenium",
    ".playwright-mcp",
    "data_lake",
    "cache_playerprops",
    "cache_espn_boxscores",
    "cache_sharpapi",
    "todays_splits",
    "pikkit_splits",
    "pikkit_db",
    "__pycache__",
    ".cloudflare",
    "notebooks",
}

SKIP_SUFFIXES = {
    ".log",
    ".dump",
    ".bak",
    ".pyc",
    ".pyo",
    ".crx",
    ".sqlite3",
    ".mp4",
    ".png.bak",
}


ALLOWED_SUBDIRS = {
    "django",
    "models",
    "data",
    "gemini",
    "openai",
    "claude",
    "gpt-oss",
    "kimi",
    "pikkit",
    "importers",
    "training",
}


def _ignore_betsy_files(rel_path: pathlib.Path) -> bool:
    parts = rel_path.parts
    if not parts:
        return False
    if any(p == "__pycache__" or p.startswith(".") for p in parts):
        return True
    name = rel_path.name
    if (
        name.startswith(".env")
        or name.startswith("sent_")
        or name.startswith("slack-msg-ts")
        or name.startswith("watchdog_")
        or "cookies" in name
        or name.endswith("_state.json")
        or name.endswith("_summary.json")
        or name.endswith("_last_seen.json")
        or rel_path.suffix.lower() in SKIP_SUFFIXES
    ):
        return True
    # At repo root, only bundle Python modules; inside subdirectories, allow only ALLOWED_SUBDIRS
    if len(parts) == 1:
        full = LOCAL_BETSY_ROOT / rel_path
        if full.is_dir():
            return name not in ALLOWED_SUBDIRS
        return rel_path.suffix.lower() != ".py"
    if parts[0] not in ALLOWED_SUBDIRS:
        return True
    full = LOCAL_BETSY_ROOT / rel_path
    try:
        if full.is_file() and full.stat().st_size > 10 * 1024 * 1024:
            return True
    except OSError:
        return True
    return False


image = (
    modal.Image.debian_slim(python_version="3.13")
    .apt_install("ca-certificates", "curl", "libpq5")
    .run_commands(
        "curl -fsSL https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 "
        "-o /usr/local/bin/cloudflared && chmod +x /usr/local/bin/cloudflared && /usr/local/bin/cloudflared --version"
    )
    .pip_install(
        "Django>=6.1,<6.2",
        "gunicorn>=23.0",
        "whitenoise>=6.8",
        "psycopg2-binary>=2.9",
        "django-axes>=8.0",
        "django-allow-cidr>=0.7",
        "python-dotenv>=1.0",
        "requests>=2.31",
        "httpx>=0.27",
        "aiohttp>=3.10",
        "aiohttp-retry>=2.8",
        "curl_cffi>=0.7",
        "beautifulsoup4>=4.12",
        "lxml>=5.0",
        "thefuzz>=0.22",
        "RapidFuzz>=3.9",
        "slack_sdk>=3.27",
        "tenacity>=8.2",
        "pydantic>=2.7",
        "cryptography>=43.0",
        "PyJWT>=2.8",
        "PyYAML>=6.0",
        "markdownify>=0.13",
        "python-dateutil>=2.9",
        "numpy>=2.0",
        "pandas>=2.2",
        "scikit-learn>=1.5",
        "scipy>=1.13",
        "xgboost>=2.1",
        "joblib>=1.4",
        "duckdb>=1.1",
        "polars>=1.0",
        "google-genai>=1.0",
        "openai>=1.50",
        "anthropic>=0.40",
        "groq>=0.11",
        "selenium>=4.20",
        "playwright>=1.45",
    )
    .env(
        {
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": f"{REMOTE_BETSY_ROOT}:{REMOTE_DJANGO_DIR}",
            "DJANGO_SETTINGS_MODULE": "myproject.settings",
            "DISABLE_VSIN_BACKGROUND_CRON": "1",
            "DB_HOST": "127.0.0.1",
            "DB_PORT": "5432",
        }
    )
    .add_local_dir(
        LOCAL_BETSY_ROOT,
        remote_path=REMOTE_BETSY_ROOT,
        copy=True,
        ignore=_ignore_betsy_files,
    )
    .run_commands(
        f"cd {REMOTE_DJANGO_DIR} && DJANGO_SECRET_KEY=build-collectstatic-only DJANGO_DEBUG=0 "
        "python manage.py collectstatic --noinput"
    )
)

app = modal.App(APP_NAME)
betsy_secret = modal.Secret.from_name(SECRET_NAME)


def _start_pg_access_bridge(local_port: int = 5432) -> subprocess.Popen:
    pg_host = os.environ["BETSY_PG_HOSTNAME"]
    client_id = os.environ["CF_ACCESS_CLIENT_ID"]
    client_secret = os.environ["CF_ACCESS_CLIENT_SECRET"]
    return subprocess.Popen(
        [
            "/usr/local/bin/cloudflared",
            "access",
            "tcp",
            "--hostname",
            pg_host,
            "--url",
            f"127.0.0.1:{local_port}",
            "--id",
            client_id,
            "--secret",
            client_secret,
            "--loglevel",
            "warn",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_for_postgres(local_port: int = 5432, timeout_s: float = 25.0) -> float:
    import psycopg2

    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        t0 = time.monotonic()
        try:
            conn = psycopg2.connect(
                dbname="sports",
                user="postgres",
                host="127.0.0.1",
                port=local_port,
                connect_timeout=4,
            )
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                cur.fetchone()
            conn.close()
            return round((time.monotonic() - t0) * 1000.0, 2)
        except Exception as exc:
            last_err = exc
            time.sleep(0.6)
    raise RuntimeError(f"PostgreSQL bridge on 127.0.0.1:{local_port} failed: {last_err}")


def _check_local_gunicorn(timeout_s: float = 5.0) -> int:
    req = urllib.request.Request(
        "http://127.0.0.1:8001/accounts/login/",
        headers={
            "Host": "gpt-bet.com",
            "X-Forwarded-Proto": "https",
            "User-Agent": "betsy-modal-healthcheck/1.0",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return resp.status


@contextmanager
def ephemeral_pg_tunnel(local_port: int = 5432):
    """Context manager for scale-to-zero inference tasks that need `sports` Postgres."""
    # Reuse existing listener if running inside a container that already bound 5432
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        if s.connect_ex(("127.0.0.1", local_port)) == 0:
            yield
            return

    proc = _start_pg_access_bridge(local_port=local_port)
    try:
        _wait_for_postgres(local_port=local_port, timeout_s=25.0)
        yield
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()


@app.cls(
    image=image,
    secrets=[betsy_secret],
    cpu=0.5,
    memory=1024,
    min_containers=1,
    max_containers=2,
    scaledown_window=300,
    startup_timeout=180,
    timeout=3600,
    region="us-east",
)
@modal.concurrent(max_inputs=16)
class BetsyReplica:
    """Warm Modal container serving Betsy Django via Gunicorn + cloudflared replica."""

    def _spawn_gunicorn(self) -> subprocess.Popen:
        env = os.environ.copy()
        env["DISABLE_VSIN_BACKGROUND_CRON"] = "1"
        env["DB_HOST"] = "127.0.0.1"
        env["DB_PORT"] = "5432"
        return subprocess.Popen(
            [
                "gunicorn",
                "myproject.wsgi:application",
                "--bind",
                "127.0.0.1:8001",
                "--workers",
                "3",
                "--threads",
                "2",
                "--timeout",
                "300",
                "--access-logfile",
                "-",
                "--error-logfile",
                "-",
            ],
            cwd=REMOTE_DJANGO_DIR,
            env=env,
        )

    def _spawn_web_tunnel(self) -> subprocess.Popen:
        env = os.environ.copy()
        env["TUNNEL_TOKEN"] = os.environ["BETSY_APP_TUNNEL_TOKEN"]
        return subprocess.Popen(
            [
                "/usr/local/bin/cloudflared",
                "tunnel",
                "--no-autoupdate",
                "--loglevel",
                "warn",
                "run",
            ],
            env=env,
        )

    def _watchdog_loop(self) -> None:
        while not self._stopping.is_set():
            time.sleep(5.0)
            if self._stopping.is_set():
                break
            if self._pg_proc.poll() is not None:
                print("[betsy-modal] Restarting cloudflared access tcp bridge...")
                self._pg_proc = _start_pg_access_bridge(5432)
            if self._gunicorn_proc.poll() is not None:
                print("[betsy-modal] Restarting gunicorn...")
                self._gunicorn_proc = self._spawn_gunicorn()
            if self._tunnel_proc.poll() is not None:
                print("[betsy-modal] Restarting cloudflared web tunnel...")
                self._tunnel_proc = self._spawn_web_tunnel()

    @modal.enter()
    def start_services(self) -> None:
        self._started_at = time.time()
        self._stopping = threading.Event()

        print("[betsy-modal] 1/3 Starting private Postgres Access TCP bridge on 127.0.0.1:5432...")
        self._pg_proc = _start_pg_access_bridge(5432)
        pg_ms = _wait_for_postgres(5432, timeout_s=30.0)
        print(f"[betsy-modal] Postgres reachable via Cloudflare Access ({pg_ms} ms).")

        print("[betsy-modal] 2/3 Starting Gunicorn (myproject.wsgi:application) on 127.0.0.1:8001...")
        self._gunicorn_proc = self._spawn_gunicorn()
        deadline = time.monotonic() + 30.0
        http_status = 0
        while time.monotonic() < deadline:
            try:
                http_status = _check_local_gunicorn(timeout_s=3.0)
                if http_status == 200:
                    break
            except Exception:
                time.sleep(0.5)
        if http_status != 200:
            raise RuntimeError(f"Gunicorn failed readiness check on 127.0.0.1:8001 (HTTP {http_status})")
        print("[betsy-modal] Gunicorn ready on 127.0.0.1:8001 (HTTP 200).")

        print("[betsy-modal] 3/3 Joining Cloudflare Tunnel 'betsy-app'...")
        self._tunnel_proc = self._spawn_web_tunnel()
        time.sleep(2.5)
        if self._tunnel_proc.poll() is not None:
            raise RuntimeError(f"cloudflared tunnel exited early with code {self._tunnel_proc.returncode}")

        self._watchdog = threading.Thread(target=self._watchdog_loop, daemon=True)
        self._watchdog.start()
        print("[betsy-modal] BetsyReplica live and serving traffic via Cloudflare Tunnel!")

    @modal.exit()
    def stop_services(self) -> None:
        self._stopping.set()
        print("[betsy-modal] Draining Cloudflare web tunnel before container shutdown...")
        if getattr(self, "_tunnel_proc", None) and self._tunnel_proc.poll() is None:
            self._tunnel_proc.send_signal(signal.SIGTERM)
            try:
                self._tunnel_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._tunnel_proc.kill()
        for proc_attr in ("_gunicorn_proc", "_pg_proc"):
            proc = getattr(self, proc_attr, None)
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()

    @modal.method()
    def status(self) -> dict[str, Any]:
        import psycopg2

        t0 = time.monotonic()
        conn = psycopg2.connect(dbname="sports", user="postgres", host="127.0.0.1", port=5432, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM sports.data;")
            games_count = cur.fetchone()[0]
        conn.close()
        pg_ms = round((time.monotonic() - t0) * 1000.0, 2)
        http_code = _check_local_gunicorn(timeout_s=5.0)
        return {
            "container_host": platform.node(),
            "uptime_seconds": round(time.time() - self._started_at, 1),
            "pg_tunnel_alive": self._pg_proc.poll() is None,
            "gunicorn_alive": self._gunicorn_proc.poll() is None,
            "web_tunnel_alive": self._tunnel_proc.poll() is None,
            "gunicorn_login_http": http_code,
            "postgres_query_ms": pg_ms,
            "sports_data_rows": games_count,
        }


@app.function(
    image=image,
    secrets=[betsy_secret],
    cpu=2.0,
    memory=4096,
    min_containers=0,
    timeout=600,
    region="us-east",
)
def run_inference(task: str = "ping_db", payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """
    On-demand burst CPU / LLM / XGBoost inference worker (scales to 0 when idle -> $0).

    Supported tasks:
      - "ping_db": Verifies on-demand DB tunnel + returns latest game count.
      - "gemini": Runs Gemini generation via google-genai (`payload={"prompt": ..., "model": ...}`).
      - "python_call": Imports and calls any Betsy function (`payload={"module": ..., "func": ..., "kwargs": ...}`).
    """
    payload = payload or {}
    with_db = payload.get("with_db", task in {"ping_db", "python_call"})

    with (ephemeral_pg_tunnel(5432) if with_db else contextmanager(lambda: (yield))()):
        if task == "ping_db":
            import psycopg2

            t0 = time.monotonic()
            conn = psycopg2.connect(dbname="sports", user="postgres", host="127.0.0.1", port=5432, connect_timeout=5)
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM sports.data;")
                rows = cur.fetchone()[0]
            conn.close()
            return {
                "ok": True,
                "task": task,
                "sports_data_rows": rows,
                "query_ms": round((time.monotonic() - t0) * 1000.0, 2),
                "host": platform.node(),
            }

        if task == "gemini":
            from google import genai

            client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
            model_name = payload.get("model") or os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash"
            resp = client.models.generate_content(model=model_name, contents=payload["prompt"])
            return {"ok": True, "model": model_name, "text": resp.text}

        if task == "python_call":
            import importlib

            mod = importlib.import_module(payload["module"])
            fn = getattr(mod, payload["func"])
            result = fn(*payload.get("args", []), **payload.get("kwargs", {}))
            return {"ok": True, "result": result}

        raise ValueError(f"Unknown inference task: {task!r}")


@app.function(
    image=image,
    secrets=[betsy_secret],
    gpu="L4",
    memory=8192,
    min_containers=0,
    timeout=600,
    region="us-east",
)
def run_gpu_inference(prompt: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Scale-to-zero NVIDIA L4 GPU worker ($0 when idle) for occasional local-model / GPU inference."""
    gpu_info = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
        text=True,
    ).strip()
    return {
        "ok": True,
        "gpu": gpu_info,
        "prompt_preview": prompt[:120],
        "payload_keys": sorted((payload or {}).keys()),
    }


# ---------------------------------------------------------------------------
# Headless CLI Agent Inference (agy + codex) & Mac Studio Edge Callback
# ---------------------------------------------------------------------------

auth_vol = modal.Volume.from_name(f"{APP_NAME}-agent-auth", create_if_missing=True)

BOOTSTRAP_SCRIPT = r"""#!/usr/bin/env bash
set -euo pipefail
mkdir -p /auth/.gemini/antigravity-cli /auth/.codex
ln -sfn /auth/.gemini /root/.gemini
ln -sfn /auth/.codex /root/.codex

# Default agy to Gemini 4 Carbon (High)
if [ ! -f /auth/.gemini/antigravity-cli/settings.json ]; then
  cat << 'EOF' > /auth/.gemini/antigravity-cli/settings.json
{
  "model": "gemini-4-carbon-high"
}
EOF
fi

# Default Codex to GPT-6 Luna (high) + file-based headless credential storage
if [ ! -f /auth/.codex/config.toml ]; then
  cat << 'EOF' > /auth/.codex/config.toml
model = "gpt-6-luna"
model_reasoning_effort = "high"
cli_auth_credentials_store = "file"
EOF
fi
"""

agent_image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("curl", "git", "jq", "ca-certificates", "gnupg")
    .run_commands(
        "curl -fsSL https://deb.nodesource.com/setup_22.x | bash -",
        "apt-get install -y nodejs",
        "npm install -g @openai/codex@latest",
    )
    .run_commands(
        "curl -fsSL https://antigravity.google/cli/install.sh | bash -s -- -d /root/.local/bin",
        "ln -sf /root/.local/bin/agy /usr/local/bin/agy",
    )
    .pip_install("httpx", "pydantic")
    .env(
        {
            "PATH": "/root/.local/bin:/usr/local/bin:/usr/bin:/bin",
            "GEMINI_FORCE_FILE_STORAGE": "true",
            "TZ": "UTC",
        }
    )
    .run_commands(
        f"cat << 'BOOTSTRAP' > /usr/local/bin/init-agent-auth\n{BOOTSTRAP_SCRIPT}\nBOOTSTRAP",
        "chmod +x /usr/local/bin/init-agent-auth",
    )
)


@app.function(image=agent_image, volumes={"/auth": auth_vol}, timeout=1800)
def auth_setup() -> None:
    """Target function for `modal shell` one-time interactive OAuth sign-in."""
    subprocess.run(["/usr/local/bin/init-agent-auth"], check=True)
    auth_vol.commit()


@app.function(
    image=agent_image,
    volumes={"/auth": auth_vol},
    secrets=[modal.Secret.from_name("betsy-tunnel-auth")],
    timeout=600,
)
def run_blind_inference(prompt: str, engine: str = "carbon", effort: str = "high") -> str:
    """
    engine='carbon' -> agy --model gemini-4-carbon-{effort} -p <prompt>
    engine='luna'   -> codex exec -c model="gpt-6-luna" -c model_reasoning_effort="{effort}"
    """
    subprocess.run(["/usr/local/bin/init-agent-auth"], check=True)
    if engine == "carbon":
        model_slug = f"gemini-4-carbon-{effort}" if effort in {"low", "medium", "high"} else "gemini-4-carbon-high"
        cmd = ["agy", "--model", model_slug, "-p", prompt]
    elif engine == "luna":
        cmd = [
            "codex",
            "exec",
            "--skip-git-repo-check",
            "-c",
            'model="gpt-6-luna"',
            "-c",
            f'model_reasoning_effort="{effort}"',
            prompt,
        ]
    else:
        raise ValueError(f"Unsupported engine: {engine}")

    res = subprocess.run(cmd, capture_output=True, text=True)
    auth_vol.commit()  # Persist any refreshed OAuth tokens
    if res.returncode != 0:
        raise RuntimeError(f"{engine} exited with {res.returncode}: {res.stderr.strip() or res.stdout.strip()}")
    return res.stdout.strip()


@app.function(
    image=agent_image,
    secrets=[modal.Secret.from_name("betsy-tunnel-auth")],
)
async def call_lincoln_edge(
    path: str,
    payload: dict[str, Any] | None = None,
    method: str = "POST",
) -> dict[str, Any]:
    """Authenticated call from Modal back to mac-studio over betsy-edge.gpt-bet.com."""
    import httpx

    headers = {
        "CF-Access-Client-Id": os.environ["CF_ACCESS_CLIENT_ID"],
        "CF-Access-Client-Secret": os.environ["CF_ACCESS_CLIENT_SECRET"],
    }
    url = f"{os.environ['EDGE_URL'].rstrip('/')}/{path.lstrip('/')}"
    async with httpx.AsyncClient(timeout=30.0) as client:
        if method.upper() == "GET":
            r = await client.get(url, params=payload, headers=headers)
        else:
            r = await client.request(method.upper(), url, json=payload or {}, headers=headers)
        r.raise_for_status()
        return r.json()


@app.local_entrypoint()
def main():
    print("Checking warm BetsyReplica status on Modal...")
    replica_info = BetsyReplica().status.remote()
    print("BetsyReplica:", replica_info)
    print("Testing scale-to-zero run_inference('ping_db')...")
    inf_info = run_inference.remote("ping_db")
    print("run_inference:", inf_info)
