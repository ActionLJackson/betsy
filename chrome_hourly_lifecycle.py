#!/usr/bin/env python3
"""
chrome_hourly_lifecycle.py

Manages the 15-minute VSiN Account Rotation (`julian` <-> `pickalerts`) + Proton VPN Random IP
lifecycle in the `wallstsports@gmail.com` Chrome profile (`/tmp/chrome-profile`):

1. Keeps VSiN scraping paused and Chrome shut down during the overnight break (2:00 AM - 7:00 AM EST).
2. On every 15-minute slot during active hours (7:00 AM - 2:00 AM EST):
   - Starts Chrome via `source open_chrome_linux.sh` (using `/tmp/chrome-profile`, which is logged into
     `wallstsports@gmail.com` and has the Proton VPN extension `jplgfhpmjnbigmhklmmbgecoobifkmpa`).
   - Switches Proton VPN to a **Random** server (`data-pick="random"`) and ensures split-tunneling
     does NOT exclude `vsin.com` so all VSiN traffic exits through a fresh random VPN IP.
   - Alternates VSiN accounts every cycle between:
       * `julian` (`julian_cookies.pkl` / `julian_cookies.json`)
       * `pickalerts` (`pickalerts_cookies.pkl` / `pickalerts_cookies.json`)
   - Clears old `.vsin.com` cookies in Chrome, injects the selected account's cookies via CDP
     `Network.setCookies`, and syncs `vsin_cookies.pkl` / `vsin_cookies.json`.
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
ACCOUNT_ROTATION_STATE_FILE = Path("/tmp/betsy_vsin_account_rotation.json")
MAX_ACTIVE_WINDOW_SECONDS = 2700  # 45 minutes safety cap

PROTON_VPN_EXTENSION_ID = "jplgfhpmjnbigmhklmmbgecoobifkmpa"
PROTON_VPN_POPUP_URL = f"chrome-extension://{PROTON_VPN_EXTENSION_ID}/popup.html"

JULIAN_COOKIES_PKL = REPO_DIR / "julian_cookies.pkl"
JULIAN_COOKIES_JSON = REPO_DIR / "julian_cookies.json"
PICKALERTS_COOKIES_PKL = REPO_DIR / "pickalerts_cookies.pkl"
PICKALERTS_COOKIES_JSON = REPO_DIR / "pickalerts_cookies.json"
VSIN_COOKIES_PKL = REPO_DIR / "vsin_cookies.pkl"
VSIN_COOKIES_JSON = REPO_DIR / "vsin_cookies.json"

ACCOUNT_FILES = {
    "julian": (JULIAN_COOKIES_PKL, JULIAN_COOKIES_JSON),
    "pickalerts": (PICKALERTS_COOKIES_PKL, PICKALERTS_COOKIES_JSON),
}


def is_vsin_hourly_mode_enabled() -> bool:
    """Returns True when managed Chrome/VPN/account rotation lifecycle mode is active (default: enabled)."""
    val = os.environ.get("VSIN_HOURLY_CHROME_MODE", "1").strip().lower()
    return val not in ("0", "false", "no", "off")


def is_active_vsin_window(now_est: datetime | None = None) -> bool:
    """Active from 7:00 AM EST through 1:59 AM EST (paused 2:00 AM - 6:59 AM EST)."""
    now_est = now_est or datetime.now(EASTERN)
    return not (2 <= now_est.hour < 7)


def is_chrome_hourly_session_active() -> bool:
    """
    Returns True while a 15-minute Chrome session is active (with a 45-minute safety cap).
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
    Returns True during the 2:00 AM - 7:00 AM EST overnight break.
    During active hours (7:00 AM - 2:00 AM EST), the existing Chrome browser stays open.
    """
    if not is_vsin_hourly_mode_enabled():
        return False
    if not is_active_vsin_window():
        return True
    if os.environ.get("VSIN_SHUTDOWN_BETWEEN_SLOTS", "0").strip().lower() in ("1", "true", "yes"):
        return not is_chrome_hourly_session_active()
    return False


def get_current_slot_key(now_est: datetime | None = None) -> str:
    """Returns the current 15-minute slot key YYYY-MM-DD-HH-MM (where MM is 00, 15, 30, 45)."""
    now_est = now_est or datetime.now(EASTERN)
    q_min = (now_est.minute // 15) * 15
    return f"{now_est.strftime('%Y-%m-%d-%H')}-{q_min:02d}"


# Keep backward-compatible alias
get_current_hour_slot_key = get_current_slot_key


def should_trigger_hourly_chrome_slot(now_est: datetime | None = None) -> bool:
    """
    Returns True on every 15-minute cycle during active hours (7:00 AM - 2:00 AM EST)
    so we hit DK, Circa, and ProPicks every 15 minutes while alternating accounts and randomizing VPN IPs.
    """
    if not is_vsin_hourly_mode_enabled():
        return False

    now_est = now_est or datetime.now(EASTERN)
    if not is_active_vsin_window(now_est):
        return False

    return True


def is_chrome_debugger_up(port: int = 9222, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def choose_next_vsin_account(forced_account: str | None = None) -> str:
    """
    Uses 'julian' (julian_cookies.pkl) by default since pickalerts cookies are dead.
    Can re-enable alternation if VSIN_ALTERNATE_ACCOUNTS=1 is set and pickalerts cookies are refreshed.
    """
    if forced_account and forced_account.lower() in ACCOUNT_FILES:
        chosen = forced_account.lower()
    elif os.environ.get("VSIN_ALTERNATE_ACCOUNTS", "0").strip().lower() in ("1", "true", "yes"):
        last_account = None
        if ACCOUNT_ROTATION_STATE_FILE.is_file():
            try:
                state = json.loads(ACCOUNT_ROTATION_STATE_FILE.read_text(encoding="utf-8"))
                last_account = state.get("account")
            except Exception:
                pass
        chosen = "pickalerts" if last_account == "julian" else "julian"
    else:
        chosen = "julian"

    # Verify chosen account cookie file exists; fallback if needed
    pkl_path, json_path = ACCOUNT_FILES[chosen]
    if not pkl_path.is_file() and not json_path.is_file():
        other = "julian" if chosen == "pickalerts" else "pickalerts"
        o_pkl, o_json = ACCOUNT_FILES[other]
        if o_pkl.is_file() or o_json.is_file():
            chosen = other

    try:
        ACCOUNT_ROTATION_STATE_FILE.write_text(
            json.dumps(
                {
                    "account": chosen,
                    "updated_at": datetime.now(EASTERN).isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass
    return chosen


def _load_account_cookie_list(account: str = "julian") -> list[dict]:
    pkl_path, json_path = ACCOUNT_FILES.get(account, (JULIAN_COOKIES_PKL, JULIAN_COOKIES_JSON))
    if pkl_path.is_file():
        try:
            with open(pkl_path, "rb") as f:
                data = pickle.load(f)
            if isinstance(data, list) and data:
                return data
        except Exception as exc:
            print(f"[chrome-lifecycle] Warning reading {pkl_path}: {exc}", flush=True)

    if json_path.is_file():
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data
        except Exception as exc:
            print(f"[chrome-lifecycle] Warning reading {json_path}: {exc}", flush=True)

    if VSIN_COOKIES_PKL.is_file():
        try:
            with open(VSIN_COOKIES_PKL, "rb") as f:
                data = pickle.load(f)
            if isinstance(data, list) and data:
                return data
        except Exception:
            pass
    return []


def sync_account_cookies_to_vsin_files(account: str = "julian") -> int:
    """Ensures vsin_cookies.pkl and vsin_cookies.json match the active rotated account."""
    pkl_path, json_path = ACCOUNT_FILES.get(account, (JULIAN_COOKIES_PKL, JULIAN_COOKIES_JSON))
    try:
        if pkl_path.is_file():
            shutil.copy2(pkl_path, VSIN_COOKIES_PKL)
        if json_path.is_file():
            shutil.copy2(json_path, VSIN_COOKIES_JSON)
    except Exception as exc:
        print(f"[chrome-lifecycle] Warning syncing {account}_cookies -> vsin_cookies: {exc}", flush=True)
    cookies = _load_account_cookie_list(account)
    return len(cookies)


# Backward-compatible helper
def sync_julian_cookies_to_vsin_files() -> int:
    return sync_account_cookies_to_vsin_files("julian")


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


def rotate_proton_vpn_to_random(driver) -> dict:
    """
    Opens the Proton VPN extension popup in the `wallstsports@gmail.com` Chrome profile,
    disables any split-tunneling exclusion of `vsin.com`, and triggers a connection to
    a RANDOM VPN server (`data-pick="random"`).
    """
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    info = {"rotated": False, "server_summary": ""}
    orig_handles = list(driver.window_handles)
    orig_handle = orig_handles[0] if orig_handles else None
    vpn_tab = None

    try:
        driver.switch_to.new_window("tab")
        vpn_tab = driver.current_window_handle
        driver.get(PROTON_VPN_POPUP_URL)

        # Wait up to 8s for popup buttons to render
        try:
            WebDriverWait(driver, 8).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, "button.connect-option"))
            )
        except Exception:
            time.sleep(2.5)

        # 1. Ensure Split Tunneling does NOT exclude vsin.com, and Secure Core is off for speed/randomness
        driver.execute_async_script(
            """
            const cb = arguments[arguments.length - 1];
            try {
                chrome.storage.local.set({
                    "bex-split-tunneling": {
                        "enabled": false,
                        "mode": "exclude",
                        "time": Date.now(),
                        "value": []
                    },
                    "bex-secure-core": {
                        "value": false
                    }
                }, () => cb(true));
            } catch (e) {
                cb(false);
            }
            """
        )

        # 2. Click a connect-option button configured with data-pick="random"
        clicked = driver.execute_script(
            """
            const btn = document.querySelector("button.connect-option");
            if (!btn) return false;
            btn.setAttribute("data-pick", "random");
            btn.removeAttribute("data-exitCountry");
            btn.removeAttribute("data-entryCountry");
            btn.removeAttribute("data-subGroup");
            btn.removeAttribute("data-id");
            btn.click();
            return true;
            """
        )
        if clicked:
            time.sleep(3.5)
            body_text = (driver.find_element(By.TAG_NAME, "body").text or "").strip()
            lines = [ln.strip() for ln in body_text.splitlines() if ln.strip()]
            summary = " / ".join(lines[:4]) if lines else "Connected (random)"
            info["rotated"] = True
            info["server_summary"] = summary
            print(f"🌍 [proton-vpn] Switched Proton VPN to RANDOM server: {summary}", flush=True)
        else:
            print("⚠️ [proton-vpn] Could not find button.connect-option in Proton VPN popup.", flush=True)
    except Exception as exc:
        print(f"⚠️ [proton-vpn] Warning rotating Proton VPN to random server: {exc}", flush=True)
    finally:
        if vpn_tab:
            try:
                if len(driver.window_handles) > 1 and vpn_tab in driver.window_handles:
                    driver.switch_to.window(vpn_tab)
                    driver.close()
                if orig_handle and orig_handle in driver.window_handles:
                    driver.switch_to.window(orig_handle)
                elif driver.window_handles:
                    driver.switch_to.window(driver.window_handles[0])
            except Exception:
                pass
    return info


def inject_account_cookies_into_chrome(
    account: str = "julian",
    port: int = 9222,
    rotate_vpn: bool = True,
    ensure_main_tabs: bool = False,
) -> bool:
    """
    Connects to Chrome on 127.0.0.1:port:
    1. Rotates Proton VPN to a Random server (if rotate_vpn=True).
    2. Clears existing VSiN cookies in Chrome so the two accounts never mix.
    3. Injects all cookies for `account` ('julian' or 'pickalerts') via CDP Network.setCookies.
    """
    cookies = _load_account_cookie_list(account)
    if not cookies:
        print(f"[chrome-lifecycle] Warning: No cookies found for account '{account}'!", flush=True)
        return False

    sync_account_cookies_to_vsin_files(account)
    cdp_cookies = [sc for sc in (_sanitize_cookie_for_cdp(c) for c in cookies) if sc is not None]

    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    opts = Options()
    opts.add_experimental_option("debuggerAddress", f"127.0.0.1:{port}")
    driver = None
    try:
        driver = webdriver.Chrome(options=opts)

        if rotate_vpn:
            rotate_proton_vpn_to_random(driver)

        # Clear dead Piano/VSiN auth cookies from pickalerts while preserving any live Cloudflare clearance
        live_cf_names = set()
        try:
            existing = driver.execute_cdp_cmd("Network.getAllCookies", {}).get("cookies", [])
            for c in existing:
                dom = str(c.get("domain") or "")
                cname = str(c.get("name") or "")
                if cname in ("cf_clearance", "__cf_bm", "_cfuvid"):
                    live_cf_names.add(cname)
                    continue
                if "vsin" in dom.lower() or "piano.io" in dom.lower():
                    try:
                        driver.execute_cdp_cmd(
                            "Network.deleteCookies",
                            {
                                "name": cname,
                                "domain": dom,
                                "path": c.get("path") or "/",
                            },
                        )
                    except Exception:
                        pass
        except Exception:
            pass

        if live_cf_names:
            cdp_cookies = [c for c in cdp_cookies if c.get("name") not in live_cf_names]

        driver.execute_cdp_cmd("Network.setCookies", {"cookies": cdp_cookies})
        print(
            f"🍪 [chrome-lifecycle] Injected {len(cdp_cookies)} cookies for account '{account}' "
            f"({account}_cookies.pkl) into Chrome (port {port}).",
            flush=True,
        )

        # Clean up any leftover tab from a previous IP/account session that had a stale challenge page
        # or leftover propicks tab so the new rotated VPN IP + account starts with clean tabs.
        try:
            for h in list(driver.window_handles):
                try:
                    driver.switch_to.window(h)
                    u = (driver.current_url or "").lower()
                    t = (driver.title or "").lower()
                    is_stale_challenge = any(m in t for m in ("just a moment", "attention required", "access denied"))
                    is_ephemeral_vsin = "vsin.com" in u and (
                        "propicks" in u or "view=all" in u or "splits_history" in u
                    )
                    if is_stale_challenge or is_ephemeral_vsin:
                        if len(driver.window_handles) > 1:
                            driver.close()
                        else:
                            driver.get("about:blank")
                except Exception:
                    continue
        except Exception:
            pass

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
                print("  🆕 [chrome-lifecycle] Opened permanent DK main tab in Chrome.", flush=True)

            if not has_circa:
                enforce_vsin_rate_limit(10.0, caller="chrome_hourly_lifecycle (open CIRCA main tab)")
                driver.switch_to.new_window("tab")
                driver.get("https://data.vsin.com/betting-splits/?source=CIRCA")
                time.sleep(3)
                print("  🆕 [chrome-lifecycle] Opened permanent CIRCA main tab in Chrome.", flush=True)

        return True
    except Exception as exc:
        print(f"⚠️ [chrome-lifecycle] Error injecting {account}_cookies into Chrome: {exc}", flush=True)
        return False
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


# Backward-compatible alias
def inject_julian_cookies_into_chrome(port: int = 9222, ensure_main_tabs: bool = False) -> bool:
    account = choose_next_vsin_account()
    return inject_account_cookies_into_chrome(
        account=account,
        port=port,
        rotate_vpn=True,
        ensure_main_tabs=ensure_main_tabs,
    )


def start_chrome_and_load_julian_cookies(
    caller: str = "hourly_cron",
    port: int = 9222,
    ensure_main_tabs: bool = False,
    account: str | None = None,
    rotate_vpn: bool = True,
) -> bool:
    """
    1. Clears any stale CAPTCHA tripwire from a prior IP/account session so the newly rotated
       VPN IP + rotated VSiN account ('julian' <-> 'pickalerts') can run cleanly.
    2. Marks the Chrome session active (/tmp/betsy_chrome_hourly_active.flag).
    3. Starts Chrome via `source open_chrome_linux.sh` (using `/tmp/chrome-profile` with
       `wallstsports@gmail.com` and Proton VPN).
    4. Switches Proton VPN to a Random server and injects the rotated account's cookies.
    """
    from vsin_captcha_guard import clear_vsin_captcha_guard, is_vsin_captcha_tripped

    chosen_account = choose_next_vsin_account(forced_account=account)

    if is_vsin_captcha_tripped(probe_chrome=False):
        print(
            f"🔄 [chrome-lifecycle] Clearing previous VSiN tripwire before starting fresh rotated session "
            f"(account={chosen_account}, random Proton VPN IP)...",
            flush=True,
        )
        clear_vsin_captcha_guard(
            reason=f"Cleared automatically on rotation to account={chosen_account} + new random Proton VPN IP",
            notify_slack=False,
        )

    now_est = datetime.now(EASTERN)
    slot_key = get_current_slot_key(now_est)
    try:
        CHROME_ACTIVE_FLAG_FILE.write_text(
            json.dumps(
                {
                    "active": True,
                    "caller": caller,
                    "account": chosen_account,
                    "slot": slot_key,
                    "started_at": now_est.isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[chrome-lifecycle] Warning writing {CHROME_ACTIVE_FLAG_FILE}: {exc}", flush=True)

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

        print(
            f"🚀 [chrome-lifecycle] Starting Chrome (`wallstsports` profile) via `source {script_path.name}` "
            f"(caller={caller}, account={chosen_account}, slot={slot_key})...",
            flush=True,
        )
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
            print(f"❌ [chrome-lifecycle] Failed launching {script_path}: {exc}", flush=True)
            return False

        for _ in range(30):
            time.sleep(0.5)
            if is_chrome_debugger_up(port=port):
                break

    if not is_chrome_debugger_up(port=port):
        print(f"❌ [chrome-lifecycle] Chrome did not respond on port {port} within 15s.", flush=True)
        return False

    print(
        f"✅ [chrome-lifecycle] Chrome is up on port {port}. Rotating Proton VPN to RANDOM & loading {chosen_account}_cookies.pkl...",
        flush=True,
    )
    inject_account_cookies_into_chrome(
        account=chosen_account,
        port=port,
        rotate_vpn=rotate_vpn,
        ensure_main_tabs=ensure_main_tabs,
    )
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
        print(f"[chrome-lifecycle] Warning terminating Chrome processes: {exc}", flush=True)
    return terminated


def shutdown_chrome_after_hourly_run(caller: str = "hourly_cron", mark_hour_done: bool = True) -> None:
    """
    Marks the current 15-minute slot completed. Keeps the existing Chrome browser open during
    active hours (7:00 AM - 2:00 AM EST) unless VSIN_SHUTDOWN_BETWEEN_SLOTS=1 is set.
    """
    now_est = datetime.now(EASTERN)
    slot_key = get_current_slot_key(now_est)
    if mark_hour_done:
        try:
            CHROME_LAST_HOUR_MARKER_FILE.write_text(slot_key, encoding="utf-8")
        except Exception as exc:
            print(f"[chrome-lifecycle] Warning writing {CHROME_LAST_HOUR_MARKER_FILE}: {exc}", flush=True)

    if os.environ.get("VSIN_SHUTDOWN_BETWEEN_SLOTS", "0").strip().lower() in ("1", "true", "yes") or not is_active_vsin_window(now_est):
        if CHROME_ACTIVE_FLAG_FILE.is_file():
            try:
                CHROME_ACTIVE_FLAG_FILE.unlink()
            except Exception:
                pass
        killed = shutdown_chrome_processes()
        print(
            f"🛑 [chrome-lifecycle] Completed VSiN cycle ({caller}, slot={slot_key}). "
            f"Shut down Chrome ({killed} process(es) stopped).",
            flush=True,
        )
    else:
        print(
            f"✅ [chrome-lifecycle] Completed VSiN cycle ({caller}, slot={slot_key}). "
            f"Keeping existing Chrome browser open with julian_cookies.pkl.",
            flush=True,
        )


def ensure_chrome_shutdown_when_inactive() -> bool:
    """
    During the 2:00 AM - 7:00 AM EST overnight break (or if VSIN_SHUTDOWN_BETWEEN_SLOTS=1),
    ensures Chrome is shut down. During active hours, keeps the existing Chrome browser open.
    """
    if not is_vsin_hourly_mode_enabled():
        return False
    if is_active_vsin_window() and os.environ.get("VSIN_SHUTDOWN_BETWEEN_SLOTS", "0").strip().lower() not in ("1", "true", "yes"):
        return False
    if is_chrome_hourly_session_active():
        return False
    if is_chrome_debugger_up(port=9222, timeout=1.0):
        print("🔒 [chrome-lifecycle] Chrome was running during overnight break; shutting it down now.", flush=True)
        shutdown_chrome_processes()
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage 15-minute Chrome + Account Rotation + Proton VPN Random lifecycle.")
    parser.add_argument("--start", action="store_true", help="Start Chrome, rotate Proton VPN to Random, and inject rotated account cookies.")
    parser.add_argument("--account", choices=["julian", "pickalerts"], default=None, help="Force a specific VSiN cookie account instead of alternating.")
    parser.add_argument("--no-vpn-rotate", action="store_true", help="Skip rotating Proton VPN server on start.")
    parser.add_argument("--ensure-main-tabs", action="store_true", help="Ensure DK & CIRCA main tabs are open when starting.")
    parser.add_argument("--stop", "--shutdown", dest="stop", action="store_true", help="Shut down Chrome and clear active flag.")
    parser.add_argument("--no-mark-slot", action="store_true", help="When stopping, do not mark the current slot as already run.")
    parser.add_argument("--status", action="store_true", help="Print current lifecycle status.")
    args = parser.parse_args()

    if args.start:
        ok = start_chrome_and_load_julian_cookies(
            caller="cli",
            ensure_main_tabs=args.ensure_main_tabs,
            account=args.account,
            rotate_vpn=not args.no_vpn_rotate,
        )
        return 0 if ok else 1

    if args.stop:
        shutdown_chrome_after_hourly_run(caller="cli", mark_hour_done=not args.no_mark_slot)
        return 0

    now_est = datetime.now(EASTERN)
    last_acct = None
    if ACCOUNT_ROTATION_STATE_FILE.is_file():
        try:
            last_acct = json.loads(ACCOUNT_ROTATION_STATE_FILE.read_text(encoding="utf-8")).get("account")
        except Exception:
            pass
    print(f"Current Eastern Time: {now_est.strftime('%Y-%m-%d %I:%M:%S %p %Z')}")
    print(f"Lifecycle Enabled:    {is_vsin_hourly_mode_enabled()}")
    print(f"Session Active Now:   {is_chrome_hourly_session_active()}")
    print(f"VSiN Paused Now:      {is_vsin_paused_by_hourly_schedule()}")
    print(f"Last Rotated Account: {last_acct}")
    print(f"Chrome Port 9222 Up:  {is_chrome_debugger_up()}")
    if CHROME_LAST_HOUR_MARKER_FILE.is_file():
        print(f"Last Completed Slot:  {CHROME_LAST_HOUR_MARKER_FILE.read_text(encoding='utf-8').strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
