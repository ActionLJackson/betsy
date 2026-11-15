#!/usr/bin/env python3
"""
sharpapi_proxy.py

Centralized ProtonVPN Switzerland proxy helper for all SharpAPI HTTP and WebSocket calls.

Why userspace WireGuard (`wireproxy`) instead of full-tunnel VPN on `betsy`?
- `betsy` is a headless AWS Lightsail server running SSH (port 22), Gunicorn (`betsy-web`),
  and Cloudflared (`betsy-tunnel`). A full-tunnel default-route VPN would sever inbound SSH.
- `betsy-protonvpn-ch.service` runs `wireproxy` with a ProtonVPN Switzerland (CH) WireGuard
  config, exposing:
    * SOCKS5 proxy at `socks5h://127.0.0.1:1085`
    * HTTP proxy   at `http://127.0.0.1:1086`
- Every SharpAPI REST request and WebSocket connection routes through this local Swiss tunnel
  without touching `betsy`'s kernel routing table.
"""

import os
import socket
from urllib.parse import urlparse
import requests
from dotenv import dotenv_values

DEFAULT_SOCKS5_PROXY = "socks5h://127.0.0.1:1085"
DEFAULT_HTTP_PROXY = "http://127.0.0.1:1086"

_PROXY_CACHE = {"checked_at": 0.0, "proxy_url": None}


def _load_env_proxy():
    if os.environ.get("SHARPAPI_PROXY"):
        return os.environ["SHARPAPI_PROXY"].strip()
    for p in (
        "/home/ubuntu/git/betsy/.env.local",
        "/home/ubuntu/git/betsy/.env",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env.local"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
    ):
        if os.path.exists(p):
            try:
                vals = dotenv_values(p)
                if vals.get("SHARPAPI_PROXY"):
                    return str(vals["SHARPAPI_PROXY"]).strip()
            except Exception:
                pass
    return None


def _is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def get_sharpapi_proxy_url(force_refresh: bool = False) -> str | None:
    """
    Returns the active ProtonVPN Switzerland proxy URL (e.g. 'socks5h://127.0.0.1:1085')
    if configured or if the local `wireproxy` Switzerland daemon is listening on 1085/1086.
    """
    import time

    now = time.time()
    if not force_refresh and (now - _PROXY_CACHE["checked_at"]) < 30.0:
        return _PROXY_CACHE["proxy_url"]

    env_proxy = _load_env_proxy()
    if env_proxy:
        parsed = urlparse(env_proxy)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (1085 if "socks" in (parsed.scheme or "") else 1086)
        if _is_port_open(host, port):
            _PROXY_CACHE["checked_at"] = now
            _PROXY_CACHE["proxy_url"] = env_proxy
            return env_proxy

    if _is_port_open("127.0.0.1", 1085):
        _PROXY_CACHE["checked_at"] = now
        _PROXY_CACHE["proxy_url"] = DEFAULT_SOCKS5_PROXY
        return DEFAULT_SOCKS5_PROXY

    if _is_port_open("127.0.0.1", 1086):
        _PROXY_CACHE["checked_at"] = now
        _PROXY_CACHE["proxy_url"] = DEFAULT_HTTP_PROXY
        return DEFAULT_HTTP_PROXY

    _PROXY_CACHE["checked_at"] = now
    _PROXY_CACHE["proxy_url"] = None
    return None


def get_sharpapi_proxies() -> dict[str, str] | None:
    """Returns a `requests`-compatible proxies dict (`{'http': ..., 'https': ...}`) or None."""
    proxy_url = get_sharpapi_proxy_url()
    if not proxy_url:
        return None
    return {"http": proxy_url, "https": proxy_url}


def sharpapi_get(url: str, headers: dict | None = None, params: dict | None = None, timeout: int = 15):
    """Wrapper around `requests.get` that automatically routes through ProtonVPN Switzerland when active."""
    proxies = get_sharpapi_proxies()
    return requests.get(url, headers=headers, params=params, timeout=timeout, proxies=proxies)


def verify_swiss_egress(timeout: int = 8) -> dict:
    """Checks the egress IP and country code through the active SharpAPI proxy."""
    proxy_url = get_sharpapi_proxy_url(force_refresh=True)
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    try:
        resp = requests.get("https://ipinfo.io/json", proxies=proxies, timeout=timeout)
        if resp.status_code == 200:
            data = resp.json()
            return {
                "ok": True,
                "proxied": bool(proxy_url),
                "proxy_url": proxy_url,
                "ip": data.get("ip"),
                "country": data.get("country"),
                "city": data.get("city"),
                "org": data.get("org"),
            }
    except Exception as e:
        return {"ok": False, "proxied": bool(proxy_url), "proxy_url": proxy_url, "error": str(e)}
    return {"ok": False, "proxied": bool(proxy_url), "proxy_url": proxy_url}


if __name__ == "__main__":
    info = verify_swiss_egress()
    if info.get("ok"):
        mode = f"PROXIED via {info['proxy_url']}" if info.get("proxied") else "DIRECT (ProtonVPN CH proxy not active yet)"
        print(f"🌐 SharpAPI Egress [{mode}]: IP={info.get('ip')} | Country={info.get('country')} | City={info.get('city')} | Org={info.get('org')}")
    else:
        print(f"⚠️ Failed to verify SharpAPI egress: {info}")
