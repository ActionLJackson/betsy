#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
refresh_pikkit_session.py

Selenium-free Pikkit session_id extractor & validator for Betsy.
Extracts the active 24-character hex PIKKIT_SESSION_ID from an already-authenticated
Chrome browser (without requiring selenium) using three automatic methods:
  1. Live Playwright MCP browser (PlaywrightMCPDriver on port 8933 / PLAYWRIGHT_PORT / 8932 / 8931),
     inspecting any open app.pikkit.com tab first (or navigating to https://app.pikkit.com/events).
  2. Live Chrome DevTools Protocol (127.0.0.1:9222) if raw Chrome was launched with --remote-debugging-port=9222.
  3. On-disk Chrome profile Local Storage / Session Storage LevelDB scanner
     (/home/ubuntu/.config/betsy-chrome-profile, /tmp/chrome-profile, ~/.config/google-chrome),
     safe to run even while an interactive Chrome window is open.

Verifies extracted candidates against https://prod-website.pikkit.app/events/all (HTTP 200)
and updates PIKKIT_SESSION_ID in .env / .env.local.
"""

import argparse
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import sys
import tempfile
import time
import urllib.request
import requests

REPO_DIR = os.path.dirname(os.path.realpath(__file__))
if REPO_DIR not in sys.path:
    sys.path.insert(0, REPO_DIR)

HEX_24_EXACT_RE = re.compile(r"^[a-f0-9]{24}$")
HEX_24_FIND_RE = re.compile(r"\b([a-f0-9]{24})\b")
BYTES_HEX24_RE = re.compile(rb"(?<![a-f0-9])([a-f0-9]{24})(?![a-f0-9])")
UTF16LE_HEX24_RE = re.compile(rb"(?<![a-f0-9]\x00)((?:[a-f0-9]\x00){24})(?![a-f0-9]\x00)")


def load_dotenv():
    """Loads environment variables from .env.local and .env files in the script directory."""
    for filename in (".env.local", ".env"):
        path = os.path.join(REPO_DIR, filename)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    if line.startswith("export "):
                        line = line[7:].strip()
                    key, value = line.split("=", 1)
                    key = key.strip()
                    value = value.strip().strip('"').strip("'")
                    if key:
                        os.environ.setdefault(key, value)
        except Exception as exc:
            print(f"Error loading {filename}: {exc}")


def read_current_session_id():
    """Reads the current PIKKIT_SESSION_ID from .env.local, .env, or pikkit_get_today.py."""
    load_dotenv()
    session_id = os.environ.get("PIKKIT_SESSION_ID")
    if session_id:
        return session_id.strip()

    filename = os.path.join(REPO_DIR, "pikkit_get_today.py")
    if not os.path.exists(filename):
        return None
    try:
        with open(filename, "r", encoding="utf-8") as f:
            content = f.read()
        match = re.search(
            r'session_id\s*=\s*(?:os\.environ\.get\(\s*["\']PIKKIT_SESSION_ID["\']\s*,\s*)?["\']([a-f0-9]{24})["\']',
            content,
        )
        if match:
            return match.group(1)
    except Exception as exc:
        print(f"Error reading session_id from {filename}: {exc}")
    return None


def verify_session_id(session_id: str | None, quiet: bool = False) -> bool:
    """Sends an authenticated request to Pikkit API to confirm `session_id` returns HTTP 200."""
    if not session_id or not HEX_24_EXACT_RE.match(session_id):
        return False
    url = "https://prod-website.pikkit.app/events/all"
    headers = {
        "Authorization": session_id,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
        ),
    }
    params = {
        "query_date": datetime.now().strftime("%Y-%m-%d"),
        "league_offset": 0,
    }
    try:
        if not quiet:
            print(f"Verifying session ID {session_id[:6]}...{session_id[-4:]} against Pikkit API...")
        response = requests.get(url, headers=headers, params=params, timeout=10)
        if response.status_code == 200:
            if not quiet:
                print("Session ID is VALID (HTTP 200).")
            return True
        if not quiet:
            print(f"Session ID rejected (HTTP {response.status_code}).")
        return False
    except Exception as exc:
        if not quiet:
            print(f"Error validating session ID: {exc}")
        return False


def update_session_id_in_env(new_session_id: str) -> None:
    """Updates or appends PIKKIT_SESSION_ID in .env (and .env.local if it already defines PIKKIT_SESSION_ID)."""
    local_env_path = os.path.join(REPO_DIR, ".env.local")
    env_path = os.path.join(REPO_DIR, ".env")

    targets = []
    if os.path.isfile(env_path):
        targets.append(env_path)
    if os.path.isfile(local_env_path):
        with open(local_env_path, "r", encoding="utf-8", errors="ignore") as fh:
            if "PIKKIT_SESSION_ID" in fh.read() or not targets:
                targets.append(local_env_path)
    if not targets:
        targets.append(env_path)

    for target_path in targets:
        lines = []
        updated = False
        if os.path.isfile(target_path):
            with open(target_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    stripped = line.strip()
                    if stripped.startswith("PIKKIT_SESSION_ID=") or stripped.startswith("export PIKKIT_SESSION_ID="):
                        lines.append(f"PIKKIT_SESSION_ID={new_session_id}\n")
                        updated = True
                    else:
                        lines.append(line)

        if not updated:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.append(f"PIKKIT_SESSION_ID={new_session_id}\n")

        with open(target_path, "w", encoding="utf-8") as f:
            f.writelines(lines)
        try:
            os.chmod(target_path, 0o600)
        except Exception:
            pass
        print(f"Updated PIKKIT_SESSION_ID in {os.path.basename(target_path)}")


def _collect_candidates_from_storage_dump(dump_obj, out_list: list[str], seen: set[str]) -> None:
    if not dump_obj:
        return
    if isinstance(dump_obj, dict):
        # Prioritize exact 24-hex values and keys mentioning session / token / auth / user
        priority_items = sorted(
            dump_obj.items(),
            key=lambda kv: 0 if any(w in str(kv[0]).lower() for w in ("session", "token", "auth", "user", "pikkit")) else 1,
        )
        for _k, v in priority_items:
            sval = str(v or "").strip().strip('"')
            if HEX_24_EXACT_RE.match(sval) and sval not in seen:
                seen.add(sval)
                out_list.append(sval)
        for _k, v in priority_items:
            for m in HEX_24_FIND_RE.findall(str(v or "")):
                if m not in seen:
                    seen.add(m)
                    out_list.append(m)
    elif isinstance(dump_obj, str):
        for m in HEX_24_FIND_RE.findall(dump_obj):
            if m not in seen:
                seen.add(m)
                out_list.append(m)


def scan_for_session_id(driver) -> str | None:
    """
    Scans localStorage, sessionStorage, and cookies of an active PlaywrightMCPDriver
    (or compatible browser driver) for a verified 24-hex Pikkit session ID.
    """
    candidates: list[str] = []
    seen: set[str] = set()

    # 1. Dump entire localStorage & sessionStorage in two single JS calls
    for storage_expr in (
        "JSON.stringify(Object.assign({}, window.localStorage))",
        "JSON.stringify(Object.assign({}, window.sessionStorage))",
    ):
        try:
            raw_json = driver.execute_script(f"return {storage_expr};")
            if raw_json:
                parsed = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
                _collect_candidates_from_storage_dump(parsed, candidates, seen)
        except Exception as exc:
            print(f"Notice scanning web storage: {exc}")

    # 2. Scan cookies for pikkit.com / pikkit.app
    try:
        try:
            cookies = driver.get_cookies(["https://app.pikkit.com", "https://pikkit.com", "https://prod-website.pikkit.app"])
        except TypeError:
            cookies = driver.get_cookies()
        for cookie in cookies or []:
            val = str(cookie.get("value") or "").strip().strip('"')
            if HEX_24_EXACT_RE.match(val) and val not in seen:
                seen.add(val)
                candidates.append(val)
            else:
                for m in HEX_24_FIND_RE.findall(val):
                    if m not in seen:
                        seen.add(m)
                        candidates.append(m)
    except Exception as exc:
        print(f"Notice scanning cookies: {exc}")

    # Verify candidates against live Pikkit API
    for cand in candidates:
        if verify_session_id(cand, quiet=True):
            print(f"Found verified Pikkit session_id in live browser: {cand[:6]}...{cand[-4:]}")
            return cand

    # If live API verification wasn't reachable or only one exact candidate existed, return first exact match
    if len(candidates) == 1:
        return candidates[0]
    return None


def extract_from_playwright_mcp() -> str | None:
    """Connects to an active Playwright MCP browser server (8933/8932/8931) and extracts PIKKIT_SESSION_ID."""
    try:
        from playwright_mcp_driver import (
            PlaywrightMCPDriver,
            get_configured_playwright_port,
            is_playwright_mcp_available,
        )
    except Exception as exc:
        print(f"PlaywrightMCPDriver unavailable: {exc}")
        return None

    cfg_port = get_configured_playwright_port(8933)
    ports_to_try = []
    for p in (cfg_port, 8933, 8932, 8931):
        if p not in ports_to_try:
            ports_to_try.append(p)

    active_port = None
    for p in ports_to_try:
        if is_playwright_mcp_available(port=p, timeout=3.0):
            active_port = p
            break

    if not active_port:
        return None

    print(f"Connecting to active Playwright MCP browser on 127.0.0.1:{active_port}...")
    drv = PlaywrightMCPDriver(mcp_url=f"http://127.0.0.1:{active_port}/mcp", port=active_port, timeout=30.0)
    try:
        # 1. Check if an app.pikkit.com tab is already open right now!
        switched_to_open_pikkit = False
        try:
            tabs = drv.list_tabs_metadata()
            for tab in tabs or []:
                t_url = (tab.get("url") or "").lower()
                if "pikkit.com" in t_url or "pikkit.app" in t_url:
                    drv.switch_to.window(tab["handle"])
                    switched_to_open_pikkit = True
                    print(f"Switched to already-open Pikkit tab: {tab.get('url')}")
                    break
        except Exception:
            pass

        if switched_to_open_pikkit:
            tok = scan_for_session_id(drv)
            if tok and verify_session_id(tok):
                return tok

        # 2. Navigate to https://app.pikkit.com/events using the authenticated profile
        for url in ("https://app.pikkit.com/events", "https://app.pikkit.com/"):
            print(f"Loading {url} in Playwright MCP browser...")
            drv.get(url)
            time.sleep(4.0)
            tok = scan_for_session_id(drv)
            if tok and verify_session_id(tok):
                return tok
    finally:
        drv.quit()

    return None


def _cdp_ws_eval(ws_url: str, expression: str, timeout: float = 5.0) -> str | None:
    """Minimal stdlib RFC-6455 WebSocket client to evaluate JS on a local Chrome CDP port (9222)."""
    m = re.match(r"^ws://([^/:]+):(\d+)(/.*)$", ws_url)
    if not m:
        return None
    host, port, path = m.group(1), int(m.group(2)), m.group(3)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        f"Sec-WebSocket-Version: 13\r\n\r\n"
    ).encode("ascii")

    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(req)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                return None
            buf += chunk
        header_end = buf.index(b"\r\n\r\n") + 4
        leftover = buf[header_end:]

        payload = json.dumps({
            "id": 1,
            "method": "Runtime.evaluate",
            "params": {"expression": expression, "returnByValue": True},
        }).encode("utf-8")
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        plen = len(payload)
        if plen < 126:
            frame_hdr = struct.pack("!BB", 0x81, 0x80 | plen)
        elif plen < 65536:
            frame_hdr = struct.pack("!BBH", 0x81, 0x80 | 126, plen)
        else:
            frame_hdr = struct.pack("!BBQ", 0x81, 0x80 | 127, plen)
        sock.sendall(frame_hdr + mask + masked)

        # Read single server response frame
        data = leftover
        while len(data) < 2:
            chunk = sock.recv(8192)
            if not chunk:
                return None
            data += chunk
        b1 = data[1] & 0x7F
        idx = 2
        if b1 == 126:
            while len(data) < 4:
                data += sock.recv(8192)
            msg_len = struct.unpack("!H", data[2:4])[0]
            idx = 4
        elif b1 == 127:
            while len(data) < 10:
                data += sock.recv(8192)
            msg_len = struct.unpack("!Q", data[2:10])[0]
            idx = 10
        else:
            msg_len = b1
        while len(data) < idx + msg_len:
            chunk = sock.recv(16384)
            if not chunk:
                break
            data += chunk
        raw_msg = data[idx : idx + msg_len].decode("utf-8", errors="ignore")
        resp_obj = json.loads(raw_msg)
        return (((resp_obj.get("result") or {}).get("result") or {}).get("value"))


def extract_from_cdp_port(port: int = 9222) -> str | None:
    """Extracts PIKKIT_SESSION_ID directly from a running Chrome with --remote-debugging-port=9222."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2.5) as r:
            targets = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None

    candidates: list[str] = []
    seen: set[str] = set()
    for tgt in targets or []:
        t_url = (tgt.get("url") or "").lower()
        ws_url = tgt.get("webSocketDebuggerUrl")
        if not ws_url or ("pikkit.com" not in t_url and "pikkit.app" not in t_url):
            continue
        print(f"Found open Pikkit tab on CDP port {port}: {tgt.get('url')}")
        for expr in (
            "JSON.stringify(Object.assign({}, window.localStorage))",
            "JSON.stringify(Object.assign({}, window.sessionStorage))",
            "document.cookie",
        ):
            try:
                val = _cdp_ws_eval(ws_url, expr)
                if val:
                    try:
                        parsed = json.loads(val)
                    except Exception:
                        parsed = val
                    _collect_candidates_from_storage_dump(parsed, candidates, seen)
            except Exception:
                pass

    for cand in candidates:
        if verify_session_id(cand):
            return cand
    return None


def scan_chrome_profile_storage(profile_dirs: list[str] | None = None) -> str | None:
    """
    Scans Chrome's on-disk Local Storage / Session Storage LevelDB files (UTF-8 & UTF-16LE)
    for 24-hex Pikkit tokens and verifies them live against Pikkit's API.
    Works safely even while Chrome is currently open (copies small LevelDB files to temp dir).
    """
    if not profile_dirs:
        home = os.path.expanduser("~")
        profile_dirs = [
            os.environ.get("CHROME_USER_DATA_DIR") or "",
            "/home/ubuntu/.config/betsy-chrome-profile",
            "/tmp/chrome-profile",
            os.path.join(home, ".config", "betsy-chrome-profile"),
            os.path.join(home, ".config", "google-chrome"),
            os.path.join(home, "Library", "Application Support", "Google", "Chrome"),
        ]

    near_pikkit: list[str] = []
    other_candidates: list[str] = []
    seen: set[str] = set()
    seen_realpaths: set[str] = set()

    pikkit_utf8 = b"pikkit"
    pikkit_utf16 = "pikkit".encode("utf-16le")

    for base in profile_dirs:
        if not base or not os.path.isdir(base):
            continue
        real_base = os.path.realpath(base)
        if real_base in seen_realpaths:
            continue
        seen_realpaths.add(real_base)

        for sub_prof in ("Default", "Profile 1", "Profile 2", "."):
            for storage_rel in (
                os.path.join(sub_prof, "Local Storage", "leveldb"),
                os.path.join(sub_prof, "Session Storage"),
            ):
                src_dir = os.path.join(real_base, storage_rel)
                if not os.path.isdir(src_dir):
                    continue
                with tempfile.TemporaryDirectory() as tmp_dir:
                    try:
                        for entry in os.listdir(src_dir):
                            if entry.endswith((".ldb", ".log", ".sst")):
                                shutil.copy2(os.path.join(src_dir, entry), os.path.join(tmp_dir, entry))
                    except Exception:
                        continue

                    # Sort newest files first (.log contains the most recent uncompacted writes!)
                    files = sorted(
                        Path(tmp_dir).iterdir(),
                        key=lambda p: (0 if p.suffix == ".log" else 1, -p.stat().st_mtime),
                    )
                    for fpath in files:
                        try:
                            blob = fpath.read_bytes()
                        except Exception:
                            continue
                        low_blob = blob.lower()

                        for m in BYTES_HEX24_RE.finditer(low_blob):
                            tok = m.group(1).decode("ascii")
                            if tok in seen:
                                continue
                            window = low_blob[max(0, m.start() - 2048) : min(len(low_blob), m.end() + 2048)]
                            seen.add(tok)
                            if pikkit_utf8 in window or pikkit_utf16 in window:
                                near_pikkit.append(tok)
                            else:
                                other_candidates.append(tok)

                        for m in UTF16LE_HEX24_RE.finditer(low_blob):
                            tok = m.group(1)[::2].decode("ascii")
                            if tok in seen:
                                continue
                            window = low_blob[max(0, m.start() - 4096) : min(len(low_blob), m.end() + 4096)]
                            seen.add(tok)
                            if pikkit_utf8 in window or pikkit_utf16 in window:
                                near_pikkit.append(tok)
                            else:
                                other_candidates.append(tok)

    ordered = near_pikkit + other_candidates[:40]
    if ordered:
        print(
            f"Scanning {len(near_pikkit)} Pikkit-adjacent token(s) "
            f"(+{min(40, len(other_candidates))} fallback) from Chrome profile storage..."
        )
    for cand in ordered:
        if verify_session_id(cand, quiet=True):
            print(f"Verified active Pikkit session_id from Chrome profile storage: {cand[:6]}...{cand[-4:]}")
            return cand

    return None


def main():
    parser = argparse.ArgumentParser(description="Extract and verify Pikkit session ID from open Chrome / Playwright MCP")
    parser.add_argument("--force", action="store_true", help="Force extraction from browser even if current .env PIKKIT_SESSION_ID is valid")
    parser.add_argument("--stealth", action="store_true", help="Compatibility flag (no-op; Selenium removed)")
    parser.add_argument("--profile-dir", default=None, help="Optional Chrome user-data-dir path to scan")
    args = parser.parse_args()

    current_sid = read_current_session_id()
    if current_sid and not args.force:
        if verify_session_id(current_sid):
            print("Current PIKKIT_SESSION_ID in .env is active and valid. No refresh needed.")
            return

    print("Extracting PIKKIT_SESSION_ID from open Chrome browser / profile (Selenium-free)...")

    # 1. Try live Chrome CDP port 9222 first if interactive Chrome was opened with --remote-debugging-port=9222
    token = extract_from_cdp_port(9222)

    # 2. Try live Playwright MCP server (port 8933 / PLAYWRIGHT_PORT / 8932 / 8931)
    if not token:
        token = extract_from_playwright_mcp()

    # 3. Scan Chrome's on-disk Local Storage / Session Storage LevelDB (works even while raw Chrome is open!)
    if not token:
        custom_dirs = [args.profile_dir] if args.profile_dir else None
        token = scan_chrome_profile_storage(profile_dirs=custom_dirs)

    if token:
        update_session_id_in_env(token)
        print(f"✅ Successfully extracted and saved active PIKKIT_SESSION_ID ({token[:6]}...{token[-4:]}).")
        return

    print(
        "❌ Could not find an active Pikkit session in Playwright MCP, CDP :9222, or Chrome profile storage.\n"
        "   Ensure you are logged into https://app.pikkit.com in Chrome (/tmp/chrome-profile) and re-run."
    )
    sys.exit(1)


if __name__ == "__main__":
    main()
