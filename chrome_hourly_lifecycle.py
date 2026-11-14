#!/usr/bin/env python3
"""
chrome_hourly_lifecycle.py

Manages the hourly Chrome + Julian VSiN Cookies lifecycle on betsy:
1. Keeps VSiN scraping paused and Chrome completely shut down overnight until 7:00 AM EST,
   and between hourly runs (:15, :30, :45).
2. At the top of each hour starting at 7:00 AM EST (7am, 8am, 9am, 10am, 11am, ...):
   - Starts Chrome via `source open_chrome_linux.sh`.
   - Injects `julian_cookies.pkl` / `julian_cookies.json` into Chrome via CDP `Network.setCookies`
     and syncs `vsin_cookies.pkl` / `vsin_cookies.json`.
   - Marks the hourly Chrome window active so the 7:00 AM `run_all.py` morning load (or the
     8am/9am/10am/11am VSiN picks + `update_dk_circa_browser.py` + `sicscore_picks` + `run_all.py`
     cycle) executes normally.
3. Immediately after that top-of-the-hour cron cycle finishes:
   - Shuts down Chrome completely and keeps it off until the next hour.
"""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import pickle
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
REPO_DIR = Path(__file__).resolve().parent

CHROME_ACTIVE_FLAG_FILE = Path("/tmp/betsy_chrome_hourly_active.flag")
CHROME_LAST_HOUR_MARKER_FILE = Path("/tmp/betsy_chrome_hourly_last_slot.txt")
MAX_ACTIVE_WINDOW_SECONDS = 2700  # 45 minutes safety cap

JULIAN_COOKIES_PKL = REPO_DIR / "julian_cookies.pkl"
JULIAN_COOKIES_JSON = REPO_DIR / "julian_cookies.json"
VSIN_COOKIES_PKL = REPO_DIR / "vsin_cookies.pkl"
VSIN_COOKIES_JSON = REPO_DIR / "vsin_cookies.json"


def is_vsin_hourly_mode_enabled() -> bool:
    """Returns True when hourly Chrome lifecycle mode is active (default: enabled)."""
    val = os.environ.get("VSIN_HOURLY_CHROME_MODE", "1").strip().lower()
    return val not in ("0", "false", "no", "off")


def is_chrome_hourly_session_active() -> bool:
    """
    Returns True ONLY while an hourly Chrome session has been explicitly started
    and has not yet been shut down (with a 45-minute safety expiration).
    """
    if not CHROME_ACTIVE_FLAG_FILE.is_file():
        return False
    try:
        age = time.time() - CHROME_ACTIVE_FLAG_FILE.stat().st_mtime
        if age > MAX_ACTIVE_WINDOW_SECONDS:
            return False
        return True
    except Exception:
        return False


def is_vsin_paused_by_hourly_schedule() -> bool:
    """
    When hourly Chrome mode is enabled, VSiN is paused at all times EXCEPT
    during the active top-of-the-hour Chrome window (7am, 8am, 9am, 10am, 11am...).
    """
    if not is_vsin_hourly_mode_enabled():
        return False
    return not is_chrome_hourly_session_active()


def get_current_hour_slot_key(now_est: datetime | None = None) -> str:
    now_est = now_est or datetime.now(EASTERN)
    return now_est.strftime("%Y-%m-%d-%H")


def should_trigger_hourly_chrome_slot(now_est: datetime | None = None) -> bool:
    """
    Returns True if:
    1. Current time in US/Eastern is >= 7:00 AM (7am, 8am, 9am, 10am, 11am, ...)
       — strictly paused before 7:00 AM EST (hours 0..6).
    2. We are in the top-of-the-hour 15-minute slot (0 <= minute < 15).
    3. We have not already completed the hourly Chrome run for this YYYY-MM-DD-HH slot.
    """
    if not is_vsin_hourly_mode_enabled():
        return False

    now_est = now_est or datetime.now(EASTERN)
    # Pause completely until 7:00 AM EST (hours 0, 1, 2, 3, 4, 5, 6 are off)
    if now_est.hour < 7:
        return False

    if not (0 <= now_est.minute < 15):
        return False

    slot_key = get_current_hour_slot_key(now_est)
    if CHROME_LAST_HOUR_MARKER_FILE.is_file():
        try:
            last_slot = CHROME_LAST_HOUR_MARKER_FILE.read_text(encoding="utf-8").strip()
            if last_slot == slot_key:
                return False
        except Exception:
            pass

    return True


def is_chrome_debugger_up(port: int = 9222, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _load_julian_cookie_list() -> list[dict]:
    if JULIAN_COOKIES_PKL.is_file():
        try:
            with open(JULIAN_COOKIES_PKL, "rb") as f:
                data = pickle.load(f)
            if isinstance(data, list) and data:
                return data
        except Exception as exc:
            print(f"[chrome-hourly] Warning reading {JULIAN_COOKIES_PKL}: {exc}", flush=True)

    if JULIAN_COOKIES_JSON.is_file():
        try:
            data = json.loads(JULIAN_COOKIES_JSON.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data
        except Exception as exc:
            print(f"[chrome-hourly] Warning reading {JULIAN_COOKIES_JSON}: {exc}", flush=True)

    if VSIN_COOKIES_PKL.is_file():
        try:
            with open(VSIN_COOKIES_PKL, "rb") as f:
                data = pickle.load(f)
            if isinstance(data, list) and data:
                return data
        except Exception:
            pass
    return []


def sync_julian_cookies_to_vsin_files() -> int:
    """Ensures vsin_cookies.pkl and vsin_cookies.json match julian_cookies."""
    try:
        if JULIAN_COOKIES_PKL.is_file():
            shutil.copy2(JULIAN_COOKIES_PKL, VSIN_COOKIES_PKL)
        if JULIAN_COOKIES_JSON.is_file():
            shutil.copy2(JULIAN_COOKIES_JSON, VSIN_COOKIES_JSON)
    except Exception as exc:
        print(f"[chrome-hourly] Warning syncing julian_cookies -> vsin_cookies: {exc}", flush=True)
    cookies = _load_julian_cookie_list()
    return len(cookies)


def _sanitize_cookie_for_cdp(c: dict) -> dict | None:
    if not isinstance(c, dict):
        return None
    name = c.get("name")
    value = c.get("value")
    domain = c.get("domain")
    if not name or value is None or not domain:
        return None
    entry = {
        "name": str(name),
        "value": str(value),
        "domain": str(domain),
        "path": str(c.get("path") or "/"),
        "secure": bool(c.get("secure", False)),
        "httpOnly": bool(c.get("httpOnly", False)),
    }
    same_site = c.get("sameSite")
    if same_site in ("Strict", "Lax", "None"):
        entry["sameSite"] = same_site
    expires = c.get("expires", c.get("expiry"))
    if isinstance(expires, (int, float)) and expires > 0:
        entry["expires"] = float(expires)
    return entry


def inject_julian_cookies_into_chrome(port: int = 9222, ensure_main_tabs: bool = False) -> bool:
    """
    Connects to Chrome on 127.0.0.1:port, injects all cookies from julian_cookies.pkl
    via CDP Network.setCookies, and optionally ensures the DK & CIRCA main tabs are open.
    """
    cookies = _load_julian_cookie_list()
    if not cookies:
        print("[chrome-hourly] Warning: No cookies found in julian_cookies.pkl / julian_cookies.json!", flush=True)
        return False

    sync_julian_cookies_to_vsin_files()
    cdp_cookies = [sc for sc in (_sanitize_cookie_for_cdp(c) for c in cookies) if sc is not None]

    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    opts = Options()
    opts.add_experimental_option("debuggerAddress", f"127.0.0.1:{port}")
    driver = None
    try:
        driver = webdriver.Chrome(options=opts)
        driver.execute_cdp_cmd("Network.setCookies", {"cookies": cdp_cookies})
        print(
            f"🍪 [chrome-hourly] Injected {len(cdp_cookies)} cookies from julian_cookies.pkl into Chrome (port {port}).",
            flush=True,
        )

        if ensure_main_tabs:
            from vsin_captcha_guard import enforce_vsin_rate_limit
            handles = list(driver.window_handles)
            has_dk = False
            has_circa = False
            for h in handles:
                try:
                    driver.switch_to.window(h)
                    u = (driver.current_url or "").lower()
                    if "betting-splits" in u:
                        if "source=circa" in u:
                            has_circa = True
                        else:
                            has_dk = True
                except Exception:
                    continue

            if not has_dk:
                enforce_vsin_rate_limit(10.0, caller="chrome_hourly_lifecycle (open DK main tab)")
                driver.switch_to.new_window("tab")
                driver.get("https://data.vsin.com/betting-splits/?source=DK")
                time.sleep(3)
                print("  🆕 [chrome-hourly] Opened permanent DK main tab in Chrome.", flush=True)

            if not has_circa:
                enforce_vsin_rate_limit(10.0, caller="chrome_hourly_lifecycle (open CIRCA main tab)")
                driver.switch_to.new_window("tab")
                driver.get("https://data.vsin.com/betting-splits/?source=CIRCA")
                time.sleep(3)
                print("  🆕 [chrome-hourly] Opened permanent CIRCA main tab in Chrome.", flush=True)

        return True
    except Exception as exc:
        print(f"⚠️ [chrome-hourly] Error injecting julian_cookies into Chrome: {exc}", flush=True)
        return False
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


def start_chrome_and_load_julian_cookies(
    caller: str = "hourly_cron",
    port: int = 9222,
    ensure_main_tabs: bool = False,
) -> bool:
    """
    1. Marks the hourly Chrome window active (/tmp/betsy_chrome_hourly_active.flag).
    2. Starts Chrome by running `source open_chrome_linux.sh` if not already up.
    3. Waits for Chrome remote debugging port 9222.
    4. Loads `julian_cookies.pkl` into Chrome via CDP `Network.setCookies`.
    """
    from vsin_captcha_guard import is_vsin_captcha_tripped

    if is_vsin_captcha_tripped(probe_chrome=False):
        print("🛑 [chrome-hourly] VSiN CAPTCHA tripwire is active; refusing to start Chrome for VSiN.", flush=True)
        return False

    now_est = datetime.now(EASTERN)
    slot_key = get_current_hour_slot_key(now_est)
    try:
        CHROME_ACTIVE_FLAG_FILE.write_text(
            json.dumps(
                {
                    "active": True,
                    "caller": caller,
                    "slot": slot_key,
                    "started_at": now_est.isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[chrome-hourly] Warning writing {CHROME_ACTIVE_FLAG_FILE}: {exc}", flush=True)

    if not is_chrome_debugger_up(port=port):
        script_name = "open_chrome.sh" if sys.platform == "darwin" else "open_chrome_linux.sh"
        script_path = REPO_DIR / script_name
        if not script_path.is_file():
            script_path = REPO_DIR / "open_chrome_linux.sh"

        env = os.environ.copy()
        if not env.get("DISPLAY"):
            env["DISPLAY"] = ":1" if os.path.exists("/tmp/.X11-unix/X1") else ":0"
        if not env.get("XAUTHORITY"):
            xauth = Path.home() / ".Xauthority"
            if xauth.is_file():
                env["XAUTHORITY"] = str(xauth)

        print(f"🚀 [chrome-hourly] Starting Chrome via `source {script_path.name}` (caller={caller}, slot={slot_key})...", flush=True)
        try:
            with open("/tmp/chrome_launch.log", "a", encoding="utf-8") as log_f:
                subprocess.Popen(
                    ["bash", "-c", f"source '{script_path}'"],
                    cwd=str(REPO_DIR),
                    env=env,
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except Exception as exc:
            print(f"❌ [chrome-hourly] Failed launching {script_path}: {exc}", flush=True)
            return False

        for _ in range(30):
            time.sleep(0.5)
            if is_chrome_debugger_up(port=port):
                break

    if not is_chrome_debugger_up(port=port):
        print(f"❌ [chrome-hourly] Chrome did not respond on port {port} within 15s.", flush=True)
        return False

    print(f"✅ [chrome-hourly] Chrome is up on port {port}. Loading julian_cookies.pkl...", flush=True)
    inject_julian_cookies_into_chrome(port=port, ensure_main_tabs=ensure_main_tabs)
    return True


def shutdown_chrome_processes() -> int:
    """Terminates all running Google Chrome and chromedriver processes cleanly."""
    terminated = 0
    try:
        res = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True, timeout=5)
        pids = []
        for line in res.stdout.splitlines():
            low = line.lower()
            if "chrome_hourly_lifecycle" in low or "betsy_watchdog" in low:
                continue
            if "/opt/google/chrome/chrome" in line or "google-chrome" in low or "chromedriver" in low:
                parts = line.strip().split(None, 1)
                if parts and parts[0].isdigit():
                    pid = int(parts[0])
                    if pid != os.getpid():
                        pids.append(pid)

        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
                terminated += 1
            except Exception:
                pass

        if pids:
            time.sleep(2.0)
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except Exception:
                    pass
    except Exception as exc:
        print(f"[chrome-hourly] Warning terminating Chrome processes: {exc}", flush=True)
    return terminated


def shutdown_chrome_after_hourly_run(caller: str = "hourly_cron", mark_hour_done: bool = True) -> None:
    """
    Marks the current hour slot completed, clears the active flag, and shuts down Chrome
    until the next top-of-the-hour slot.
    """
    now_est = datetime.now(EASTERN)
    slot_key = get_current_hour_slot_key(now_est)
    if mark_hour_done:
        try:
            CHROME_LAST_HOUR_MARKER_FILE.write_text(slot_key, encoding="utf-8")
        except Exception as exc:
            print(f"[chrome-hourly] Warning writing {CHROME_LAST_HOUR_MARKER_FILE}: {exc}", flush=True)

    if CHROME_ACTIVE_FLAG_FILE.is_file():
        try:
            CHROME_ACTIVE_FLAG_FILE.unlink()
        except Exception:
            pass

    killed = shutdown_chrome_processes()
    next_hour = (now_est.hour + 1) % 24
    print(
        f"🛑 [chrome-hourly] Completed hourly Chrome run ({caller}, slot={slot_key}). "
        f"Shut down Chrome ({killed} process(es) stopped) until {next_hour:02d}:00 EST.",
        flush=True,
    )


def ensure_chrome_shutdown_when_inactive() -> bool:
    """
    If hourly mode is enabled and no hourly Chrome session is currently active,
    ensures Chrome is shut down.
    """
    if not is_vsin_hourly_mode_enabled():
        return False
    if is_chrome_hourly_session_active():
        return False
    if is_chrome_debugger_up(port=9222, timeout=1.0):
        print("🔒 [chrome-hourly] Chrome was running outside active hourly slot; shutting it down now.", flush=True)
        shutdown_chrome_processes()
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage hourly Chrome + Julian cookies lifecycle.")
    parser.add_argument("--start", action="store_true", help="Start Chrome via open_chrome_linux.sh and load julian_cookies.pkl.")
    parser.add_argument("--ensure-main-tabs", action="store_true", help="Ensure DK & CIRCA main tabs are open when starting.")
    parser.add_argument("--stop", "--shutdown", dest="stop", action="store_true", help="Shut down Chrome and clear active flag.")
    parser.add_argument("--no-mark-slot", action="store_true", help="When stopping, do not mark the current hour slot as already run.")
    parser.add_argument("--status", action="store_true", help="Print current hourly lifecycle status.")
    args = parser.parse_args()

    if args.start:
        ok = start_chrome_and_load_julian_cookies(caller="cli", ensure_main_tabs=args.ensure_main_tabs)
        return 0 if ok else 1

    if args.stop:
        shutdown_chrome_after_hourly_run(caller="cli", mark_hour_done=not args.no_mark_slot)
        return 0

    now_est = datetime.now(EASTERN)
    print(f"Current Eastern Time: {now_est.strftime('%Y-%m-%d %I:%M:%S %p %Z')}")
    print(f"Hourly Mode Enabled:  {is_vsin_hourly_mode_enabled()}")
    print(f"Session Active Now:   {is_chrome_hourly_session_active()}")
    print(f"VSiN Paused Now:      {is_vsin_paused_by_hourly_schedule()}")
    print(f"Should Trigger Slot:  {should_trigger_hourly_chrome_slot(now_est)}")
    print(f"Chrome Port 9222 Up:  {is_chrome_debugger_up()}")
    if CHROME_LAST_HOUR_MARKER_FILE.is_file():
        print(f"Last Completed Slot:  {CHROME_LAST_HOUR_MARKER_FILE.read_text(encoding='utf-8').strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
