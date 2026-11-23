#!/usr/bin/env python3
"""
vsin_chrome_manager.py

Multi-flavor Chrome / Chrome-for-Testing launcher, ChromeDriver version matcher,
WallSt (wallstsports) profile manager, Proton VPN extension IP rotator (for vsin.com
split-tunneling), VSiN cookie injector, and bootstrap_dk_circa_tabs.py runner.

Features:
1. Discovers all installed Chrome/Chromium flavors on macOS/Linux:
   - Google Chrome Stable (/Applications/Google Chrome.app)
   - Google Chrome for Testing builds in ~/.cache/selenium/chrome/ (e.g. 156, 157, 159 Beta, 160 Dev)
   - Google Chrome Beta / Dev / Canary / Chromium / Brave if installed
2. Randomly selects a Chrome flavor (or uses --flavor <name>) so each session can rotate browser fingerprints.
3. Automatically pairs any running or launched Chrome flavor on port 9222 with its exact matching
   chromedriver binary via ~/.cache/selenium/chromedriver or selenium-manager (--skip-driver-in-path).
4. Syncs and loads the WallSt ('Profile 3' / wallstsports@gmail.com) profile into
   ~/.betsy-gemini-chrome/WallSt and ensures the Proton VPN extension (jplgfhpmjnbigmhklmmbgecoobifkmpa)
   is loaded and configured with split-tunneling for vsin.com.
5. Rotates Proton VPN to a random server before scraping VSiN.
6. Loads VSiN cookies (vsin_cookies.pkl / vsin_cookies.json) so VSiN Pro is logged in, then runs
   bootstrap_dk_circa_tabs.py with a 15-18s wait to set up the 2 main tabs (DK & Circa) and seed "other" games.
"""

import argparse
import glob
import io
import json
import os
import pickle
import random
import re
import shutil
import signal
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

PROTON_VPN_EXT_ID = "jplgfhpmjnbigmhklmmbgecoobifkmpa"
GEMINI_PROFILE_ROOT = Path(os.environ.get("GEMINI_PROFILE_ROOT", Path.home() / ".betsy-gemini-chrome"))
WALLST_USER_DATA_DIR = Path(os.environ.get("WALLST_USER_DATA_DIR", GEMINI_PROFILE_ROOT / "PickAlerts"))
WALLST_SRC_PROFILE = os.environ.get("WALLST_SRC_PROFILE", "")
DEFAULT_MAC_CHROME_USER_DATA_DIR = Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
PROTON_VPN_UNPACKED_DIR = GEMINI_PROFILE_ROOT / "extensions" / "proton-vpn"
LAST_FLAVOR_STATE_FILE = Path("/tmp/betsy_vsin_chrome_flavor_state.json")
LAST_VPN_SERVER_FILE = Path("/tmp/betsy_vsin_proton_vpn_state.json")

COOKIE_PKL_PATH = REPO_DIR / "vsin_cookies.pkl"
COOKIE_JSON_PATH = REPO_DIR / "vsin_cookies.json"


def find_selenium_manager() -> str | None:
    """Finds the selenium-manager binary in the active virtualenv or system."""
    candidates = [
        REPO_DIR / ".venv" / "lib" / "python3.13" / "site-packages" / "selenium" / "webdriver" / "common" / "macos" / "selenium-manager",
        REPO_DIR / ".venv" / "lib" / "python3.13" / "site-packages" / "selenium" / "webdriver" / "common" / "linux" / "selenium-manager",
    ]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    try:
        import selenium
        sel_dir = Path(selenium.__file__).resolve().parent
        for sub in ("macos", "linux"):
            sm = sel_dir / "webdriver" / "common" / sub / "selenium-manager"
            if sm.is_file() and os.access(sm, os.X_OK):
                return str(sm)
    except Exception:
        pass
    return shutil.which("selenium-manager")


def get_binary_version(binary_path: str) -> str:
    """Returns version string (e.g. '157.0.8103.51') for a Chrome/Chromium binary."""
    try:
        out = subprocess.check_output([binary_path, "--version"], stderr=subprocess.DEVNULL, text=True, timeout=5).strip()
        m = re.search(r"(\d+\.\d+\.\d+\.\d+)", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", binary_path)
    return m.group(1) if m else ""


def discover_chrome_flavors() -> list[dict]:
    """
    Discovers all available Chrome / Chrome for Testing / Chromium binaries on this machine.
    Returns list of dicts: [{'name': ..., 'binary': ..., 'version': ..., 'major': ..., 'is_cft': ...}]
    """
    flavors = []
    seen_bins = set()

    # 1. Google Chrome for Testing builds in ~/.cache/selenium/chrome/
    cft_patterns = [
        str(Path.home() / ".cache" / "selenium" / "chrome" / "*" / "*" / "Google Chrome for Testing.app" / "Contents" / "MacOS" / "Google Chrome for Testing"),
        str(Path.home() / ".cache" / "selenium" / "chrome" / "*" / "*" / "chrome"),
    ]
    for pat in cft_patterns:
        for path_str in sorted(glob.glob(pat)):
            if os.path.isfile(path_str) and os.access(path_str, os.X_OK) and path_str not in seen_bins:
                ver = get_binary_version(path_str)
                major = ver.split(".")[0] if ver else "unknown"
                channel_tag = ""
                if major == "159":
                    channel_tag = "-beta"
                elif major == "160":
                    channel_tag = "-dev"
                flavors.append({
                    "name": f"cft-{major}{channel_tag}",
                    "label": f"Google Chrome for Testing {ver}",
                    "binary": path_str,
                    "version": ver,
                    "major": major,
                    "is_cft": True,
                })
                seen_bins.add(path_str)

    # 2. Standard macOS / Linux Chrome & Chromium applications
    standard_candidates = [
        ("chrome-stable", "WallSt Chrome App", "/Applications/Chrome.app/Contents/MacOS/Google Chrome", False),
        ("chrome-beta", "Google Chrome Beta", "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta", False),
        ("chrome-dev", "Google Chrome Dev", "/Applications/Google Chrome Dev.app/Contents/MacOS/Google Chrome Dev", False),
        ("chrome-canary", "Google Chrome Canary", "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary", False),
        ("chromium", "Chromium", "/Applications/Chromium.app/Contents/MacOS/Chromium", True),
        ("chrome-for-testing-app", "Google Chrome for Testing App", "/Applications/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing", True),
        ("linux-chrome-stable", "Google Chrome Stable (Linux)", "/usr/bin/google-chrome-stable", False),
        ("linux-chromium", "Chromium (Linux)", "/usr/bin/chromium-browser", True),
    ]
    for name, label, bin_path, is_cft in standard_candidates:
        if os.path.isfile(bin_path) and os.access(bin_path, os.X_OK) and bin_path not in seen_bins:
            ver = get_binary_version(bin_path)
            major = ver.split(".")[0] if ver else "unknown"
            flavors.append({
                "name": name,
                "label": f"{label} ({ver})" if ver else label,
                "binary": bin_path,
                "version": ver,
                "major": major,
                "is_cft": is_cft,
            })
            seen_bins.add(bin_path)

    return flavors


def resolve_chromedriver_for_major(major_version: str) -> str | None:
    """
    Finds or downloads the exact matching chromedriver binary for `major_version` (e.g. '156', '157', '159', '160').
    Avoids using a mismatched /Users/joe/.local/bin/chromedriver when running other Chrome flavors.
    """
    if not major_version or not str(major_version).isdigit():
        return shutil.which("chromedriver")

    # 1. Check ~/.cache/selenium/chromedriver/*/<major>.*
    sel_cache_matches = sorted(
        glob.glob(str(Path.home() / ".cache" / "selenium" / "chromedriver" / "*" / f"{major_version}.*" / "chromedriver")),
        reverse=True,
    )
    for m in sel_cache_matches:
        if os.path.isfile(m) and os.access(m, os.X_OK):
            return m

    # 2. Check ~/.wdm/drivers/chromedriver/*/<major>.*
    wdm_matches = sorted(
        glob.glob(str(Path.home() / ".wdm" / "drivers" / "chromedriver" / "*" / f"{major_version}.*" / "*" / "chromedriver")),
        reverse=True,
    )
    for m in wdm_matches:
        if os.path.isfile(m) and os.access(m, os.X_OK):
            return m

    # 3. Ask selenium-manager to fetch/resolve the driver for this major version (skipping PATH)
    sm = find_selenium_manager()
    if sm:
        try:
            out = subprocess.check_output(
                [sm, "--browser", "chrome", "--browser-version", str(major_version), "--skip-driver-in-path", "--output", "json"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=60,
            )
            data = json.loads(out)
            drv = (data.get("result") or {}).get("driver_path")
            if drv and os.path.isfile(drv) and os.access(drv, os.X_OK):
                return drv
        except Exception:
            pass

    return shutil.which("chromedriver")


def get_debugger_version_info(host: str = "127.0.0.1", port: int = 8932, timeout: float = 2.0) -> dict | None:
    """
    Checks if Playwright MCP server (default port 8932) or Chrome debugger is reachable.
    """
    try:
        from playwright_mcp_driver import is_playwright_mcp_available, resolve_mcp_url

        if is_playwright_mcp_available(host=host, port=port, timeout=timeout):
            return {"Browser": "Playwright-MCP/WallSt", "mcp_url": resolve_mcp_url(host=host, port=port)}
    except Exception:
        pass
    try:
        url = f"http://{host}:{port}/json/version"
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        pass
    return None


PROFILE_PICKER_WALLST_JS = """
(() => {
  try {
    const collectProfileCards = (root) => {
      const found = [];
      if (!root) return found;
      const cards = root.querySelectorAll ? Array.from(root.querySelectorAll('profile-card')) : [];
      found.push(...cards);
      const all = root.querySelectorAll ? Array.from(root.querySelectorAll('*')) : [];
      for (const el of all) {
        if (el.shadowRoot) {
          found.push(...collectProfileCards(el.shadowRoot));
        }
      }
      return found;
    };
    const cards = collectProfileCards(document);
    let chosenCard = null;
    for (const card of cards) {
      const ps = card.profileState || {};
      const srText = (card.shadowRoot && card.shadowRoot.textContent) || card.textContent || '';
      const blob = [ps.localProfileName, ps.gaiaName, ps.userName, ps.profilePath, srText].filter(Boolean).join(' ').toLowerCase();
      if (blob.includes('pickalerts') || blob.includes('pick alerts')) {
        chosenCard = card;
        break;
      }
    }
    if (!chosenCard) {
      for (const card of cards) {
        const ps = card.profileState || {};
        const srText = (card.shadowRoot && card.shadowRoot.textContent) || card.textContent || '';
        const blob = [ps.localProfileName, ps.gaiaName, ps.userName, ps.profilePath, srText].filter(Boolean).join(' ').toLowerCase();
        if (blob.includes('wallst')) {
          chosenCard = card;
          break;
        }
      }
    }
    if (!chosenCard && cards.length > 0) {
      chosenCard = cards.find(c => {
        const p = (c.profileState && c.profileState.profilePath) || '';
        return p.endsWith('/Default') || p.endsWith('\\\\Default');
      }) || cards[0];
    }
    if (chosenCard) {
      const ps = chosenCard.profileState || {};
      if (ps.profilePath && typeof chrome !== 'undefined' && typeof chrome.send === 'function') {
        try { chrome.send('launchSelectedProfile', [ps.profilePath]); } catch (e) {}
      }
      const btn = (chosenCard.shadowRoot && chosenCard.shadowRoot.querySelector('#profileCardButton, cr-button, button')) || chosenCard;
      try { btn.click(); } catch (e) {}
      return { selected: true, profileName: ps.localProfileName || ps.gaiaName || 'WallSt', profilePath: ps.profilePath || null };
    }
    if (typeof chrome !== 'undefined' && typeof chrome.send === 'function') {
      try {
        chrome.send('launchSelectedProfile', ['/tmp/chrome-profile/Default']);
        return { selected: true, profileName: 'Default (fallback)', profilePath: '/tmp/chrome-profile/Default' };
      } catch (e) {}
    }
    return { selected: false, reason: 'no_profile_cards_found' };
  } catch (err) {
    return { selected: false, error: String(err) };
  }
})()
"""


def select_wallst_profile_if_picker_shown(driver=None, host: str = "127.0.0.1", port: int = 9222) -> bool:
    """
    Checks if the Chrome profile picker ('chrome://profile-picker' / "Who's using Chrome?")
    is currently shown. If so, automatically selects the WallSt profile ('WallSt' /
    'wallstsports@gmail.com' / 'Default') and ensures an active browser page tab is open.
    """
    selected = False

    # 1. If a PlaywrightMCPDriver or Selenium driver is provided, check open tabs/pages
    if driver is not None:
        try:
            if hasattr(driver, "select_wallst_profile_if_picker_shown"):
                if driver.select_wallst_profile_if_picker_shown():
                    return True
            handles = list(getattr(driver, "window_handles", []) or [])
            for h in handles:
                try:
                    driver.switch_to.window(h)
                    u = (driver.current_url or "").lower()
                    t = (getattr(driver, "title", "") or "").lower()
                    if "profile-picker" in u or "who's using chrome" in t or "whos using chrome" in t:
                        print("👤 [profile-picker] Chrome profile picker detected — selecting WallSt profile...", flush=True)
                        res = driver.execute_script(f"return {PROFILE_PICKER_WALLST_JS};")
                        print(f"   ✅ [profile-picker] WallSt selection result: {res}", flush=True)
                        selected = True
                        time.sleep(1.5)
                        break
                except Exception:
                    continue
        except Exception:
            pass

    # 2. If local Chrome CDP on port 9222 is reachable, check /json/list for chrome://profile-picker
    if int(port or 9222) == 9222:
        try:
            list_url = f"http://{host}:{port}/json/list"
            with urllib.request.urlopen(list_url, timeout=2.0) as resp:
                targets = json.loads(resp.read().decode("utf-8", errors="replace")) or []
            picker_targets = [
                t for t in targets
                if isinstance(t, dict)
                and (
                    "profile-picker" in str(t.get("url") or "").lower()
                    or "using chrome" in str(t.get("title") or "").lower()
                )
            ]
            if picker_targets:
                print(f"👤 [profile-picker] Detected Chrome profile picker on {host}:{port} — selecting WallSt profile...", flush=True)
                ws_url = picker_targets[0].get("webSocketDebuggerUrl")
                if ws_url:
                    try:
                        import websocket  # websocket-client if installed
                        ws = websocket.create_connection(ws_url, timeout=3.0)
                        ws.send(json.dumps({
                            "id": 1,
                            "method": "Runtime.evaluate",
                            "params": {"expression": PROFILE_PICKER_WALLST_JS, "returnByValue": True},
                        }))
                        _ = ws.recv()
                        ws.close()
                        selected = True
                        time.sleep(1.5)
                    except Exception:
                        pass
                # Ensure at least one 'page' target exists after dismissing picker
                ensure_at_least_one_page_tab(host=host, port=port)
        except Exception:
            pass

    return selected


def ensure_at_least_one_page_tab(host: str = "127.0.0.1", port: int = 8932):
    """
    Ensures Chrome on host:port has at least one open 'page' target.
    PlaywrightMCPDriver automatically guarantees at least 1 tab in _run_playwright_js.
    """
    if int(port or 8932) != 9222:
        return
    try:
        list_url = f"http://{host}:{port}/json/list"
        with urllib.request.urlopen(list_url, timeout=2.0) as resp:
            targets = json.loads(resp.read().decode("utf-8", errors="replace"))
        page_targets = [t for t in (targets or []) if isinstance(t, dict) and t.get("type") == "page"]
        if not page_targets:
            new_url = f"http://{host}:{port}/json/new?about:blank"
            req = urllib.request.Request(new_url, method="PUT")
            with urllib.request.urlopen(req, timeout=3.0):
                pass
            time.sleep(0.5)
    except Exception:
        pass


def connect_chrome_debugger(host: str = "127.0.0.1", port: int = 8932, mcp_url: str | None = None):
    """
    Connects to the Playwright MCP server (default: http://127.0.0.1:8932/mcp)
    and returns a Selenium-compatible PlaywrightMCPDriver.
    """
    from playwright_mcp_driver import connect_playwright_mcp, is_playwright_mcp_available

    if is_playwright_mcp_available(host=host, port=port, mcp_url=mcp_url, timeout=3.0):
        return connect_playwright_mcp(host=host, port=port, mcp_url=mcp_url)

    raise RuntimeError(
        f"Playwright MCP server is not responding on {mcp_url or f'http://{host}:{port if port != 9222 else 8932}/mcp'}"
    )


def ensure_proton_vpn_extension_unpacked() -> Path:
    """
    Ensures the official Proton VPN Chrome extension (jplgfhpmjnbigmhklmmbgecoobifkmpa)
    is unpacked at ~/.betsy-gemini-chrome/extensions/proton-vpn.
    Because its manifest.json includes the official RSA public key, Chrome assigns it
    the exact ID `jplgfhpmjnbigmhklmmbgecoobifkmpa`, sharing extension storage with WallSt.
    """
    manifest_file = PROTON_VPN_UNPACKED_DIR / "manifest.json"
    if manifest_file.is_file():
        try:
            data = json.loads(manifest_file.read_text(encoding="utf-8"))
            if "Proton VPN" in (data.get("name") or ""):
                return PROTON_VPN_UNPACKED_DIR
        except Exception:
            pass

    print(f"📦 [proton-vpn] Downloading & unpacking official Proton VPN extension ({PROTON_VPN_EXT_ID})...", flush=True)
    url = (
        f"https://clients2.google.com/service/update2/crx?response=redirect"
        f"&prodversion=130.0.0.0&acceptformat=crx2,crx3&x=id%3D{PROTON_VPN_EXT_ID}%26uc"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()

    magic, version, header_len = struct.unpack("<4sII", raw[:12])
    if magic != b"Cr24":
        raise RuntimeError(f"Unexpected CRX magic header: {magic!r}")
    zip_offset = 12 + header_len
    if PROTON_VPN_UNPACKED_DIR.exists():
        shutil.rmtree(PROTON_VPN_UNPACKED_DIR)
    PROTON_VPN_UNPACKED_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(raw[zip_offset:])) as zf:
        zf.extractall(PROTON_VPN_UNPACKED_DIR)
    print(f"✅ [proton-vpn] Unpacked Proton VPN extension to {PROTON_VPN_UNPACKED_DIR}", flush=True)
    return PROTON_VPN_UNPACKED_DIR


def sync_wallst_profile(target_dir: Path = WALLST_USER_DATA_DIR, src_profile: str = WALLST_SRC_PROFILE, force: bool = False) -> Path:
    """
    Syncs the user's WallSt Chrome profile ('Profile 3' / wallstsports@gmail.com)
    into ~/.betsy-gemini-chrome/WallSt/Default so any Chrome flavor can remote-debug it
    on port 9222 without Chrome's default-data-dir block or profile lock conflicts.
    """
    default_sub = target_dir / "Default"
    default_sub.mkdir(parents=True, exist_ok=True)

    src_dir = (DEFAULT_MAC_CHROME_USER_DATA_DIR / src_profile) if src_profile else None
    prefs_target = default_sub / "Preferences"

    if src_dir and (force or not prefs_target.is_file()):
        if src_dir.exists():
            try:
                # Test readability (macOS TCC App Data protection requires running from iTerm/Warp or FDA)
                os.listdir(src_dir)
                print(f"🔄 [wallst-profile] Syncing Chrome profile '{src_profile}' (wallstsports) -> {default_sub}...", flush=True)
                local_state_src = DEFAULT_MAC_CHROME_USER_DATA_DIR / "Local State"
                if local_state_src.is_file():
                    try:
                        shutil.copy2(local_state_src, target_dir / "Local State")
                    except Exception:
                        pass
                subprocess.run(
                    [
                        "rsync",
                        "-a",
                        "--exclude=*Cache*",
                        "--exclude=Cache*",
                        "--exclude=Service Worker",
                        "--exclude=GPUCache*",
                        "--exclude=Singleton*",
                        f"{src_dir}/",
                        f"{default_sub}/",
                    ],
                    check=False,
                    timeout=60,
                )
                print(f"✅ [wallst-profile] Synced '{src_profile}' into {default_sub}", flush=True)
            except PermissionError:
                if not prefs_target.is_file():
                    print(
                        f"ℹ️ [wallst-profile] Note: macOS App Data TCC blocked reading '{src_dir}' from this background process. "
                        f"Using {target_dir} (run `./open_vsin_chrome.sh --sync-profile` once in iTerm/Warp to copy saved WallSt profile data).",
                        flush=True,
                    )
            except Exception as exc:
                print(f"⚠️ [wallst-profile] Warning syncing profile: {exc}", flush=True)

    # Clear stale SingletonLock/SingletonCookie/SingletonSocket ONLY if the PID in SingletonLock is dead
    singleton_lock = target_dir / "SingletonLock"
    lock_owner_alive = False
    if singleton_lock.exists() or singleton_lock.is_symlink():
        try:
            target_link = os.readlink(singleton_lock)
            pid_str = target_link.rsplit("-", 1)[-1]
            if pid_str.isdigit():
                os.kill(int(pid_str), 0)
                lock_owner_alive = True
        except Exception:
            lock_owner_alive = False
    if not lock_owner_alive:
        for lock_name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            lock_path = target_dir / lock_name
            if lock_path.exists() or lock_path.is_symlink():
                try:
                    lock_path.unlink()
                except Exception:
                    pass

    # Patch Preferences & Local State to suppress crash restore bubbles, disable profile picker, and pin WallSt
    for pfile in (default_sub / "Preferences", target_dir / "Preferences", target_dir / "Local State"):
        if pfile.is_file():
            try:
                data = json.loads(pfile.read_text(encoding="utf-8"))
                prof = data.setdefault("profile", {})
                prof["exit_type"] = "Normal"
                prof["exited_cleanly"] = True
                if pfile.name == "Local State":
                    info_cache = prof.setdefault("info_cache", {})
                    wallst_meta = None
                    for k, meta in list(info_cache.items()):
                        if isinstance(meta, dict):
                            blob = " ".join(str(meta.get(f) or "") for f in ("name", "gaia_given_name", "gaia_name", "user_name")).lower()
                            if "wallst" in blob:
                                wallst_meta = dict(meta)
                                break
                    if wallst_meta:
                        info_cache["Default"] = wallst_meta
                    prof["picker_shown"] = False
                    prof["last_used"] = "Default"
                    prof["last_active_profiles"] = ["Default"]
                    data.setdefault("profiles", {})["picker_shown_on_startup"] = False
                pfile.write_text(json.dumps(data), encoding="utf-8")
            except Exception:
                pass

    return target_dir


def stop_chrome_on_port(port: int = 9222):
    """Terminates any Chrome process currently bound to `--remote-debugging-port=<port>`."""
    try:
        out = subprocess.check_output(["ps", "aux"], text=True, timeout=5)
        pids = []
        for line in out.splitlines():
            if f"--remote-debugging-port={port}" in line and "--type=" not in line and "vsin_chrome_manager" not in line:
                parts = line.split()
                if len(parts) > 1 and parts[1].isdigit():
                    pids.append(int(parts[1]))
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        if pids:
            time.sleep(1.5)
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            time.sleep(0.5)
    except Exception:
        pass


def choose_chrome_flavor(flavor_arg: str = "random") -> dict:
    """
    Selects a Chrome flavor from discover_chrome_flavors().
    When flavor_arg == 'random', picks randomly (preferring a different flavor than last time if >1 exist).
    """
    flavors = discover_chrome_flavors()
    if not flavors:
        raise RuntimeError("No Chrome or Chrome-for-Testing binaries found on this machine.")

    if flavor_arg and flavor_arg.lower() != "random":
        q = flavor_arg.lower().strip()
        for f in flavors:
            if f["name"].lower() == q or q in f["name"].lower() or q == f["major"]:
                return f
        raise ValueError(f"Requested flavor {flavor_arg!r} not found. Available: {[f['name'] for f in flavors]}")

    # Prefer Chrome-for-Testing flavors + Chrome Stable so --load-extension and profile extensions work cleanly
    last_name = None
    if LAST_FLAVOR_STATE_FILE.is_file():
        try:
            last_name = json.loads(LAST_FLAVOR_STATE_FILE.read_text(encoding="utf-8")).get("name")
        except Exception:
            pass

    pool = [f for f in flavors if f["name"] != last_name] if len(flavors) > 1 else flavors
    chosen = random.choice(pool)
    try:
        LAST_FLAVOR_STATE_FILE.write_text(
            json.dumps({
                "name": chosen["name"],
                "label": chosen["label"],
                "binary": chosen["binary"],
                "version": chosen["version"],
                "major": chosen["major"],
                "selected_at": time.time(),
            }, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass
    return chosen


def launch_chrome_flavor(
    flavor_name: str = "random",
    port: int = 9222,
    user_data_dir: Path = WALLST_USER_DATA_DIR,
    sync_profile: bool = False,
    restart_existing: bool = True,
) -> dict:
    """
    Launches a (random or named) Chrome flavor on `port` with the WallSt profile and Proton VPN extension.
    """
    existing = get_debugger_version_info(port=port)
    if existing and not restart_existing:
        print(f"♻️ [chrome-flavor] Reusing existing browser on port {port}: {existing.get('Browser')}", flush=True)
        ensure_at_least_one_page_tab(port=port)
        return {"reused": True, "Browser": existing.get("Browser")}

    if existing or restart_existing:
        stop_chrome_on_port(port=port)

    chosen = choose_chrome_flavor(flavor_name)
    profile_dir = sync_wallst_profile(target_dir=user_data_dir, force=sync_profile)
    ext_dir = ensure_proton_vpn_extension_unpacked()

    cmd = [
        chosen["binary"],
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
        "--hide-crash-restore-bubble",
        "--disable-session-crashed-bubble",
    ]
    # Chrome for Testing and Chromium support --load-extension natively
    if chosen.get("is_cft"):
        cmd.append(f"--load-extension={ext_dir}")

    cmd.append("about:blank")

    print(
        f"🚀 [chrome-flavor] Launching [{chosen['name']}] {chosen['label']} on port {port}\n"
        f"   Profile Dir : {profile_dir} (WallSt / wallstsports)\n"
        f"   Proton VPN  : {ext_dir} ({PROTON_VPN_EXT_ID})",
        flush=True,
    )
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    for _ in range(20):
        time.sleep(0.75)
        info = get_debugger_version_info(port=port)
        if info:
            ensure_at_least_one_page_tab(port=port)
            drv = resolve_chromedriver_for_major(chosen["major"])
            print(
                f"✅ [chrome-flavor] {info.get('Browser')} ready on 127.0.0.1:{port} "
                f"(paired chromedriver: {drv})",
                flush=True,
            )
            return {**chosen, "debugger": info, "chromedriver": drv}

    raise TimeoutError(f"Browser {chosen['name']} did not start listening on port {port} within 15s.")


def rotate_proton_vpn_server(driver, prefer_country: str = "US", wait_seconds: float = 4.5) -> dict:
    """
    Opens the Proton VPN extension popup (chrome-extension://jplgfhpmjnbigmhklmmbgecoobifkmpa/popup.html)
    in a temporary tab, ensures split-tunneling includes `vsin.com` (withSubDomains=True),
    and selects a random VPN server/location so `vsin.com` gets a fresh IP on each scrape.
    Never fails the caller if the extension is not installed or not signed in yet.
    """
    result = {"status": "skipped", "server": None, "split_tunneling_vsin": False}
    original_handle = None
    temp_handle = None
    try:
        original_handle = driver.current_window_handle
    except Exception:
        if driver.window_handles:
            original_handle = driver.window_handles[0]

    popup_url = f"chrome-extension://{PROTON_VPN_EXT_ID}/popup.html"
    try:
        driver.switch_to.new_window("tab")
        temp_handle = driver.current_window_handle
        driver.get(popup_url)
        time.sleep(2.5)

        # 1. Ensure split-tunneling in chrome.storage.local includes vsin.com + subdomains
        st_res = driver.execute_async_script(
            """
            const done = arguments[arguments.length - 1];
            try {
                if (typeof chrome === 'undefined' || !chrome.storage || !chrome.storage.local) {
                    return done({ ok: false, reason: 'no_chrome_storage' });
                }
                chrome.storage.local.get(['split-tunneling'], (items) => {
                    let st = (items && items['split-tunneling']) || {};
                    let valObj = (st && typeof st.value === 'object' && st.value !== null && !Array.isArray(st.value))
                        ? st.value
                        : st;
                    let list = Array.isArray(valObj.value) ? valObj.value.slice() : [];
                    const hasVsin = list.some(x => x && x.domain === 'vsin.com');
                    if (!hasVsin) {
                        list.push({ domain: 'vsin.com', withSubDomains: true, mode: 'include' });
                    }
                    const updatedInner = {
                        enabled: true,
                        mode: 'include',
                        value: list
                    };
                    const payload = ('value' in st && typeof st.value === 'object' && !Array.isArray(st.value))
                        ? { 'split-tunneling': Object.assign({}, st, { value: updatedInner }) }
                        : { 'split-tunneling': updatedInner };
                    chrome.storage.local.set(payload, () => {
                        done({ ok: true, config: updatedInner });
                    });
                });
            } catch (e) {
                done({ ok: false, reason: String(e) });
            }
            """
        )
        if isinstance(st_res, dict) and st_res.get("ok"):
            result["split_tunneling_vsin"] = True

        # 2. Check if logged into Proton VPN extension and pick a random server
        last_choice = None
        if LAST_VPN_SERVER_FILE.is_file():
            try:
                last_choice = json.loads(LAST_VPN_SERVER_FILE.read_text(encoding="utf-8")).get("server")
            except Exception:
                pass

        pick_res = driver.execute_script(
            """
            const preferCountry = arguments[0] || 'US';
            const lastChoice = arguments[1] || '';
            const signInView = document.querySelector('#sign-in-view');
            if (signInView && window.getComputedStyle(signInView).display !== 'none') {
                return { logged_in: false, reason: 'Proton VPN extension is on the Sign-In screen' };
            }
            const allButtons = Array.from(
                document.querySelectorAll('#servers button.connect-option.connect-clickable, #servers button[data-exitCountry]')
            ).filter(b => !b.disabled && !b.classList.contains('in-maintenance') && !b.classList.contains('gray-out'));

            if (!allButtons.length) {
                const qc = document.querySelector('button.quick-connect-button');
                if (qc) {
                    qc.setAttribute('data-pick', 'random');
                    qc.click();
                    return { logged_in: true, clicked: 'quick-connect-random', total_options: 1 };
                }
                return { logged_in: false, reason: 'No clickable VPN server buttons found in popup DOM' };
            }

            const describeBtn = (b) => {
                const country = b.getAttribute('data-exitCountry') || b.getAttribute('data-exitcountry') || '';
                const sub = b.getAttribute('data-subGroup') || b.getAttribute('data-subgroup') || '';
                const id = b.getAttribute('data-id') || '';
                const title = (b.getAttribute('title') || b.innerText || '').trim().replace(/\\s+/g, ' ');
                return `${country}:${sub}:${id}:${title}`;
            };

            let pool = allButtons.filter(b => {
                const c = (b.getAttribute('data-exitCountry') || b.getAttribute('data-exitcountry') || '').toUpperCase();
                return !preferCountry || c === preferCountry.toUpperCase();
            });
            if (pool.length < 2) {
                pool = allButtons;
            }
            if (pool.length > 1 && lastChoice) {
                const diff = pool.filter(b => describeBtn(b) !== lastChoice);
                if (diff.length > 0) pool = diff;
            }

            const chosen = pool[Math.floor(Math.random() * pool.length)];
            const desc = describeBtn(chosen);
            chosen.click();
            return { logged_in: true, clicked: desc, total_options: allButtons.length };
            """,
            prefer_country,
            last_choice or "",
        )

        if isinstance(pick_res, dict):
            if pick_res.get("logged_in") and pick_res.get("clicked"):
                chosen_srv = pick_res["clicked"]
                result["status"] = "connected"
                result["server"] = chosen_srv
                try:
                    LAST_VPN_SERVER_FILE.write_text(
                        json.dumps({"server": chosen_srv, "rotated_at": time.time()}, indent=2),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
                print(
                    f"🛡️ [proton-vpn] Rotated VSiN VPN server -> {chosen_srv} "
                    f"(from {pick_res.get('total_options', 1)} options, split-tunneling vsin.com=ON). "
                    f"Waiting {wait_seconds:.1f}s...",
                    flush=True,
                )
                time.sleep(wait_seconds)
            else:
                reason = pick_res.get("reason") or "Not logged in"
                result["status"] = "not_logged_in"
                result["reason"] = reason
                print(f"ℹ️ [proton-vpn] Extension loaded (split-tunneling vsin.com=ON), status: {reason}", flush=True)
    except Exception as exc:
        result["status"] = "error"
        result["error"] = str(exc)
        print(f"  ⚠️ [proton-vpn] Note during VPN rotation check: {exc}", flush=True)
    finally:
        if temp_handle:
            try:
                if temp_handle in driver.window_handles and len(driver.window_handles) > 1:
                    driver.switch_to.window(temp_handle)
                    driver.close()
            except Exception:
                pass
        if original_handle:
            try:
                if original_handle in driver.window_handles:
                    driver.switch_to.window(original_handle)
                elif driver.window_handles:
                    driver.switch_to.window(driver.window_handles[0])
            except Exception:
                pass

    return result


def load_saved_vsin_cookies() -> list[dict]:
    """Loads saved VSiN cookies from vsin_cookies.pkl, vsin_cookies.json, jdawg.pkl, or jdawg.json."""
    cookies = []
    pkl_candidates = [COOKIE_PKL_PATH, REPO_DIR / "jdawg.pkl"]
    json_candidates = [COOKIE_JSON_PATH, REPO_DIR / "jdawg.json"]

    for pkl_p in pkl_candidates:
        if pkl_p.is_file():
            try:
                with open(pkl_p, "rb") as f:
                    data = pickle.load(f)
                    if isinstance(data, list) and data:
                        cookies = data
                        break
            except Exception:
                pass

    if not cookies:
        for json_p in json_candidates:
            if json_p.is_file():
                try:
                    data = json.loads(json_p.read_text(encoding="utf-8"))
                    if isinstance(data, list) and data:
                        cookies = data
                        try:
                            with open(COOKIE_PKL_PATH, "wb") as pf:
                                pickle.dump(cookies, pf)
                        except Exception:
                            pass
                        break
                except Exception:
                    pass

    return cookies


def inject_vsin_cookies_into_driver(driver) -> int:
    """
    Loads VSiN cookies from vsin_cookies.pkl / vsin_cookies.json into the current browser session.
    """
    cookies = load_saved_vsin_cookies()
    if not cookies:
        print("⚠️ [vsin-cookies] No saved cookies found in vsin_cookies.pkl or vsin_cookies.json.", flush=True)
        return 0

    if hasattr(driver, "add_cookies"):
        try:
            added = driver.add_cookies(cookies)
            print(f"🍪 [vsin-cookies] Injected {added}/{len(cookies)} VSiN cookies into Playwright MCP browser context.", flush=True)
            return added
        except Exception as exc:
            print(f"⚠️ [vsin-cookies] Warning injecting bulk cookies via Playwright MCP: {exc}", flush=True)

    cur_url = ""
    try:
        cur_url = driver.current_url or ""
    except Exception:
        pass

    if "vsin.com" not in cur_url.lower():
        try:
            driver.get("https://data.vsin.com/robots.txt")
            time.sleep(1.5)
        except Exception:
            pass

    added = 0
    for c in cookies:
        if not isinstance(c, dict) or "name" not in c or "value" not in c:
            continue
        cookie_payload = {
            "name": str(c["name"]),
            "value": str(c["value"]),
            "domain": c.get("domain", ".vsin.com"),
            "path": c.get("path", "/"),
        }
        if "secure" in c:
            cookie_payload["secure"] = bool(c["secure"])
        if "httpOnly" in c:
            cookie_payload["httpOnly"] = bool(c["httpOnly"])
        try:
            driver.add_cookie(cookie_payload)
            added += 1
        except Exception:
            # Retry with .vsin.com domain fallback
            try:
                cookie_payload["domain"] = ".vsin.com"
                driver.add_cookie(cookie_payload)
                added += 1
            except Exception:
                pass

    print(f"🍪 [vsin-cookies] Injected {added}/{len(cookies)} VSiN cookies into browser session.", flush=True)
    return added


def main():
    parser = argparse.ArgumentParser(
        description="Launch a random (or chosen) Chrome flavor with WallSt profile + Proton VPN, inject VSiN cookies, and run bootstrap_dk_circa_tabs.py."
    )
    parser.add_argument(
        "--flavor",
        type=str,
        default="random",
        help="Chrome flavor to launch ('random', 'chrome-stable', 'cft-156', 'cft-157', 'cft-159-beta', 'cft-160-dev'). Default: random.",
    )
    parser.add_argument("--list-flavors", action="store_true", help="List all discovered Chrome flavors and matching chromedrivers, then exit.")
    parser.add_argument("--install-cft", type=str, default=None, help="Download a Chrome for Testing version via selenium-manager (e.g. '154', '156', 'stable', 'beta', 'dev').")
    parser.add_argument("--port", type=int, default=9222, help="Chrome remote debugging port (default: 9222).")
    parser.add_argument("--sync-profile", action="store_true", help="Force re-sync of WallSt ('Profile 3') from default Chrome directory.")
    parser.add_argument("--no-restart", action="store_true", help="Reuse existing Chrome on port 9222 if already running instead of launching a new flavor.")
    parser.add_argument("--no-vpn-rotate", action="store_true", help="Skip Proton VPN server rotation.")
    parser.add_argument("--vpn-country", type=str, default="US", help="Preferred Proton VPN exit country code (default: US).")
    parser.add_argument("--no-bootstrap", action="store_true", help="Only launch Chrome, rotate VPN, and inject VSiN cookies without running bootstrap_dk_circa_tabs.py.")
    parser.add_argument("--sleep-min", type=float, default=15.0, help="Minimum sleep seconds between VSiN page loads during bootstrap (default: 15.0).")
    parser.add_argument("--sleep-max", type=float, default=18.0, help="Maximum sleep seconds between VSiN page loads during bootstrap (default: 18.0).")
    parser.add_argument("--sections", type=str, default=None, help="Optional comma-separated sections for bootstrap_dk_circa_tabs.py.")
    parser.add_argument("--dry-run", action="store_true", help="Pass --dry-run to bootstrap_dk_circa_tabs.py.")
    args = parser.parse_args()

    if args.install_cft:
        sm = find_selenium_manager()
        if not sm:
            print("❌ selenium-manager not found.", file=sys.stderr)
            sys.exit(1)
        print(f"⬇️ Downloading Chrome for Testing ({args.install_cft}) + matching chromedriver via selenium-manager...", flush=True)
        subprocess.run(
            [sm, "--browser", "chrome", "--browser-version", args.install_cft, "--force-browser-download", "--skip-driver-in-path"],
            check=True,
        )

    if args.list_flavors:
        flavors = discover_chrome_flavors()
        print(f"🔎 Discovered {len(flavors)} Chrome flavor(s) on this machine:")
        for idx, f in enumerate(flavors, 1):
            drv = resolve_chromedriver_for_major(f["major"])
            print(f"  {idx}. [{f['name']}] {f['label']}")
            print(f"     Binary      : {f['binary']}")
            print(f"     ChromeDriver: {drv}")
        sys.exit(0)

    # 1. Launch chosen/random Chrome flavor with WallSt profile and Proton VPN extension
    launch_chrome_flavor(
        flavor_name=args.flavor,
        port=args.port,
        user_data_dir=WALLST_USER_DATA_DIR,
        sync_profile=args.sync_profile,
        restart_existing=not args.no_restart,
    )

    # 2. Connect with version-matched chromedriver, rotate Proton VPN IP, and inject VSiN cookies
    driver = connect_chrome_debugger(host="127.0.0.1", port=args.port)
    try:
        if not args.no_vpn_rotate:
            rotate_proton_vpn_server(driver, prefer_country=args.vpn_country)
        inject_vsin_cookies_into_driver(driver)
    finally:
        try:
            driver.quit()
        except Exception:
            pass

    if args.no_bootstrap:
        print("🏁 [vsin-chrome-manager] Browser ready with VSiN cookies and Proton VPN (--no-bootstrap specified).")
        sys.exit(0)

    # 3. Run bootstrap_dk_circa_tabs.py to set up the 2 main tabs and seed "other" games with 15s wait
    from bootstrap_dk_circa_tabs import bootstrap_tabs

    allowed_sections = (
        [s.strip().lower() for s in args.sections.split(",") if s.strip()]
        if args.sections
        else None
    )
    rc = bootstrap_tabs(
        host="127.0.0.1",
        port=args.port,
        sleep_min=max(15.0, args.sleep_min),
        sleep_max=max(15.0, args.sleep_max),
        dry_run=args.dry_run,
        force=True,
        allowed_sections=allowed_sections,
        rotate_vpn=False,  # Already rotated above before injecting cookies
    )
    sys.exit(rc)


if __name__ == "__main__":
    main()
