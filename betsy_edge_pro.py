#!/usr/bin/env python3
"""
betsy_edge_pro.py — Headless Modal Inference (agy + codex) with Persistent Auth Volume
and Zero Trust callback to Mac Studio (betsy-edge.gpt-bet.com).
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

import httpx
import modal

APP_NAME = "betsyedgepro"
app = modal.App(APP_NAME)

# Persistent per-workspace volume so OAuth logins survive container cold starts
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
    # Install Node 22 LTS + @openai/codex
    .run_commands(
        "curl -fsSL https://deb.nodesource.com/setup_22.x | bash -",
        "apt-get install -y nodejs",
        "npm install -g @openai/codex@latest",
    )
    # Install Google Antigravity CLI (agy -> /root/.local/bin/agy)
    .run_commands(
        "curl -fsSL https://antigravity.google/cli/install.sh | bash -s -- --skip-aliases --skip-path",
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
