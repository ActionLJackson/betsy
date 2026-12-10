#!/usr/bin/env python3
"""
venv_python.py
==============
Centralized resolver ensuring all Betsy Python subprocesses and child scripts
execute with the repository's `.venv/bin/python` interpreter (and have `.venv/bin`
prepended to PATH) rather than bare system `python3`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Mapping, Optional

REPO_DIR = Path(__file__).resolve().parent


def resolve_venv_python(repo_dir: Optional[str | Path] = None) -> str:
    """
    Returns the path to the Betsy virtualenv Python executable if present,
    falling back to `sys.executable`.
    """
    base = Path(repo_dir).resolve() if repo_dir else REPO_DIR
    candidates = [
        base / ".venv" / "bin" / "python",
        base / ".venv" / "bin" / "python3",
        Path.home() / "git" / "betsy" / ".venv" / "bin" / "python",
        Path.home() / "git" / "betsy" / ".venv" / "bin" / "python3",
        Path("/home/ubuntu/git/betsy/.venv/bin/python"),
        Path("/Users/joe/git/betsy/.venv/bin/python"),
    ]
    for cand in candidates:
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        except OSError:
            continue
    return sys.executable


def ensure_venv_env(
    env: Optional[Mapping[str, str]] = None,
    repo_dir: Optional[str | Path] = None,
) -> dict[str, str]:
    """
    Returns a copy of `env` (or `os.environ`) with `PYTHON_BIN` set to the
    resolved Betsy `.venv` Python and its `bin/` directory prepended to `PATH`.
    """
    out = dict(env if env is not None else os.environ)
    py_bin = resolve_venv_python(repo_dir=repo_dir)
    out["PYTHON_BIN"] = py_bin

    bin_dir = str(Path(py_bin).parent)
    existing_path = out.get("PATH", "")
    path_parts = [p for p in existing_path.split(os.pathsep) if p]
    if bin_dir and (not path_parts or path_parts[0] != bin_dir):
        path_parts = [bin_dir] + [p for p in path_parts if p != bin_dir]
        out["PATH"] = os.pathsep.join(path_parts)

    venv_root = Path(py_bin).parent.parent
    if venv_root.name == ".venv":
        out["VIRTUAL_ENV"] = str(venv_root)
    return out


def is_flag_enabled(env_var: str, default: bool = False) -> bool:
    raw = os.environ.get(env_var)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def is_cloudflare_paused() -> bool:
    """
    Cloudflare tunnels (`cloudflared` / `betsy-tunnel` / `cloudflared access ssh`)
    are paused by default until explicitly re-enabled via `CLOUDFLARE_PAUSED=0`
    or `ENABLE_CLOUDFLARE=1`.
    """
    if is_flag_enabled("ENABLE_CLOUDFLARE", default=False):
        return False
    raw = os.environ.get("CLOUDFLARE_PAUSED")
    if raw is not None and str(raw).strip():
        return str(raw).strip().lower() not in ("0", "false", "no", "off")
    return True


def is_ollama_paused() -> bool:
    """
    Local Ollama / LM Studio endpoints are paused by default until explicitly
    re-enabled via `ALLOW_OLLAMA=1` or `OLLAMA_PAUSED=0`.
    """
    if is_flag_enabled("ALLOW_OLLAMA", default=False) or is_flag_enabled("ENABLE_OLLAMA", default=False):
        return False
    raw = os.environ.get("OLLAMA_PAUSED")
    if raw is not None and str(raw).strip():
        return str(raw).strip().lower() not in ("0", "false", "no", "off")
    return True


def is_allm_paused() -> bool:
    """
    Local AnythingLLM (`allm`) endpoints are paused by default until explicitly
    re-enabled via `ALLOW_ALLM=1` or `ALLM_PAUSED=0`.
    """
    if is_flag_enabled("ALLOW_ALLM", default=False) or is_flag_enabled("ENABLE_ALLM", default=False):
        return False
    raw = os.environ.get("ALLM_PAUSED")
    if raw is not None and str(raw).strip():
        return str(raw).strip().lower() not in ("0", "false", "no", "off")
    return True


def is_standalone_mode() -> bool:
    """
    Returns True when running as a standalone primary VM (e.g. Azure VM while
    Mac Studio and Lightsail are down). Set `BETSY_REPLICA_MODE=1` or
    `BETSY_STANDALONE=0` to re-enable multi-node Mac Studio <-> Lightsail
    replica behavior.
    """
    if is_flag_enabled("BETSY_REPLICA_MODE", default=False):
        return False
    raw = os.environ.get("BETSY_STANDALONE")
    if raw is not None and str(raw).strip():
        return str(raw).strip().lower() not in ("0", "false", "no", "off")
    return True
