#!/usr/bin/env python3
"""
chrome_hourly_lifecycle.py

Manages the VSiN Chrome session (`/tmp/chrome-profile`), VSiN cookie accounts
(`julian` <-> `pickalerts`), and the **8PROXY** extension (`hodjlgogbombnpogfcadogikpnmegopk`):

1. Keeps VSiN scraping paused and Chrome shut down during the overnight break (2:00 AM - 7:00 AM EST).
2. During active hours (7:00 AM - 2:00 AM EST):
   - **Business as normal**: When Chrome is already up on port 9222 and no VSiN block/issue is detected,
     keeps the existing Chrome browser, active 8PROXY connection, and active account untouched, while
     quietly ensuring `__utp` + `vsin_auth=premium` remain present in Chrome's cookie jar via CDP
     `Storage.setCookies` (since Piano's client-side JS can clear `__utp` after page load).
   - **Failover on issue**: Whenever a VSiN CAPTCHA/block or issue occurs, automatically:
       * Switches to the other VSiN cookie account (`julian_cookies.pkl` <-> `pickalerts_cookies.pkl`)
       * Uses the **8PROXY** Chrome extension (`hodjlgogbombnpogfcadogikpnmegopk`) to switch/rotate
         to the next live proxy in the list
       * Clears stale Cloudflare challenge state and tripwire so scraping resumes cleanly.
"""

import argparse
import base64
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
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
REPO_DIR = Path(__file__).resolve().parent

CHROME_ACTIVE_FLAG_FILE = Path("/tmp/betsy_chrome_hourly_active.flag")
CHROME_LAST_HOUR_MARKER_FILE = Path("/tmp/betsy_chrome_hourly_last_slot.txt")
ACCOUNT_ROTATION_STATE_FILE = Path("/tmp/betsy_vsin_account_rotation.json")
LAST_FAILOVER_STATE_FILE = Path("/tmp/betsy_vsin_last_failover.json")
MAX_ACTIVE_WINDOW_SECONDS = 2700  # 45 minutes safety cap
FAILOVER_COOLDOWN_SECONDS = 45    # Prevent duplicate failovers within the same cycle

EIGHT_PROXY_EXTENSION_ID = "hodjlgogbombnpogfcadogikpnmegopk"
EIGHT_PROXY_POPUP_URL = f"chrome-extension://{EIGHT_PROXY_EXTENSION_ID}/popup.html"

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

CRITICAL_AUTH_COOKIE_NAMES = ("__utp", "vsin_auth", "N1owYIiApu__ut", "_pctx", "_pcid")


def is_vsin_hourly_mode_enabled() -> bool:
    """Returns True when managed Chrome/proxy/account lifecycle mode is active (default: enabled)."""
    val = os.environ.get("VSIN_HOURLY_CHROME_MODE", "1").strip().lower()
    return val not in ("0", "false", "no", "off")


def is_active_vsin_window(now_est: datetime | None = None) -> bool:
    """Active from 7:00 AM EST through 1:59 AM EST (paused 2:00 AM - 6:59 AM EST)."""
    now_est = now_est or datetime.now(EASTERN)
    return not (2 <= now_est.hour < 7)


def is_chrome_hourly_session_active() -> bool:
    """Returns True while a 15-minute Chrome session is active (with a 45-minute safety cap)."""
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
    Returns True on every 15-minute cycle during active hours (7:00 AM - 2:00 AM EST).
    """
    if not is_vsin_hourly_mode_enabled():
        return False
    now_est = now_est or datetime.now(EASTERN)
    return is_active_vsin_window(now_est)


def is_chrome_debugger_up(port: int = 9222, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def get_current_vsin_account(default: str = "julian") -> str:
    """Returns the currently recorded VSiN cookie account ('julian' or 'pickalerts')."""
    if ACCOUNT_ROTATION_STATE_FILE.is_file():
        try:
            state = json.loads(ACCOUNT_ROTATION_STATE_FILE.read_text(encoding="utf-8"))
            acct = str(state.get("account") or "").lower()
            if acct in ACCOUNT_FILES:
                return acct
        except Exception:
            pass
    return default


def set_current_vsin_account(account: str, reason: str = "") -> str:
    chosen = account.lower() if account and account.lower() in ACCOUNT_FILES else "julian"
    try:
        ACCOUNT_ROTATION_STATE_FILE.write_text(
            json.dumps(
                {
                    "account": chosen,
                    "reason": reason,
                    "updated_at": datetime.now(EASTERN).isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass
    return chosen


def choose_next_vsin_account(forced_account: str | None = None, switch_to_other: bool = False) -> str:
    """
    Returns the active VSiN cookie account ('julian' by default).
    When `switch_to_other=True` (e.g. on issue/failover) or `VSIN_ALTERNATE_ACCOUNTS=1`,
    switches to the alternate account ('julian' <-> 'pickalerts').
    """
    current = get_current_vsin_account(default="julian")
    if forced_account and forced_account.lower() in ACCOUNT_FILES:
        chosen = forced_account.lower()
    elif switch_to_other or os.environ.get("VSIN_ALTERNATE_ACCOUNTS", "0").strip().lower() in ("1", "true", "yes"):
        chosen = "pickalerts" if current == "julian" else "julian"
    else:
        chosen = current

    pkl_path, json_path = ACCOUNT_FILES[chosen]
    if not pkl_path.is_file() and not json_path.is_file():
        other = "julian" if chosen == "pickalerts" else "pickalerts"
        o_pkl, o_json = ACCOUNT_FILES[other]
        if o_pkl.is_file() or o_json.is_file():
            chosen = other

    return set_current_vsin_account(chosen, reason="switch_to_other" if switch_to_other else "normal")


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
    """Ensures vsin_cookies.pkl and vsin_cookies.json match the active account."""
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


def _decode_piano_jwt_payload(cookie_val: str) -> dict:
    """Decodes the JSON payload of a Piano JWT (__utp or N1owYIiApu__ut) if valid."""
    val = urllib.parse.unquote(str(cookie_val or ""))
    for part in val.split("."):
        if len(part) > 20:
            try:
                pad = part + "=" * ((4 - len(part) % 4) % 4)
                dec = base64.urlsafe_b64decode(pad).decode("utf-8", errors="ignore")
                if dec.startswith("{") and "iss" in dec:
                    return json.loads(dec)
            except Exception:
                continue
    return {}


def _cdp_browser_call(method: str, params: dict | None = None, port: int = 9222, timeout: float = 5.0) -> dict:
    """Executes a single CDP command against the browser-level WebSocket without touching any tabs."""
    import websocket

    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as resp:
        ver = json.loads(resp.read())
    ws_url = ver["webSocketDebuggerUrl"]
    ws = websocket.create_connection(ws_url, timeout=timeout)
    try:
        ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") == 1:
                return msg.get("result") or {}
    finally:
        ws.close()


def ensure_vsin_auth_cookies_via_cdp(account: str | None = None, port: int = 9222) -> bool:
    """
    Non-intrusively ensures the active VSiN account's critical auth cookies
    (`__utp`, `vsin_auth`, `N1owYIiApu__ut`, `_pctx`, `_pcid`) are present in Chrome's
    cookie jar via browser-level CDP `Storage.getCookies` / `Storage.setCookies`.

    - Never opens or switches tabs.
    - If the user is actively on `vsin.com/login` or `vsin.com/my-account` and has logged in
      with a newer token (`iat`), saves those fresh cookies to the corresponding account file!
    - If Piano's client-side JS cleared `__utp` after a previous page load, re-asserts `__utp`
      and `vsin_auth=premium` so `data.vsin.com` PHP renders all games instead of the 1-game teaser.
    """
    if not is_chrome_debugger_up(port=port):
        return False

    target_account = account or get_current_vsin_account(default="julian")
    try:
        res = _cdp_browser_call("Storage.getCookies", {}, port=port)
        live_cookies = res.get("cookies", [])
    except Exception as exc:
        print(f"[chrome-lifecycle] Warning reading cookies via CDP: {exc}", flush=True)
        return False

    # Check if a live __utp or N1owYIiApu__ut is already present in Chrome
    live_by_name = {c.get("name"): c for c in live_cookies if isinstance(c, dict)}
    live_utp = live_by_name.get("__utp") or live_by_name.get("N1owYIiApu__ut")
    if live_utp:
        payload = _decode_piano_jwt_payload(live_utp.get("value", ""))
        email = str(payload.get("email") or payload.get("sub") or "").lower()
        live_iat = int(payload.get("iat") or 0)
        detected_acct = None
        if "julian" in email:
            detected_acct = "julian"
        elif "pickalerts" in email or "7ce065d3" in email:
            detected_acct = "pickalerts"

        if detected_acct:
            saved_list = _load_account_cookie_list(detected_acct)
            saved_iat = 0
            for sc in saved_list:
                if sc.get("name") in ("__utp", "N1owYIiApu__ut"):
                    sp = _decode_piano_jwt_payload(sc.get("value", ""))
                    saved_iat = max(saved_iat, int(sp.get("iat") or 0))
            if live_iat > saved_iat:
                # User logged in fresh in the browser! Save to that account's files.
                pkl_path, json_path = ACCOUNT_FILES[detected_acct]
                try:
                    with open(pkl_path, "wb") as f:
                        pickle.dump(live_cookies, f)
                    json_path.write_text(json.dumps(live_cookies, indent=2), encoding="utf-8")
                    sync_account_cookies_to_vsin_files(detected_acct)
                    set_current_vsin_account(detected_acct, reason="saved_fresh_browser_login")
                    print(
                        f"💾 [chrome-lifecycle] Saved fresh browser login cookies for '{detected_acct}' "
                        f"(iat={live_iat}) to {pkl_path.name}.",
                        flush=True,
                    )
                except Exception as save_exc:
                    print(f"[chrome-lifecycle] Warning saving fresh browser login: {save_exc}", flush=True)

    # Check if `__utp` and `vsin_auth=premium` are both present right now
    has_utp = "__utp" in live_by_name and bool(live_by_name["__utp"].get("value"))
    has_vsin_auth = (
        "vsin_auth" in live_by_name
        and str(live_by_name["vsin_auth"].get("value") or "").lower() in ("premium", "pro")
    )
    if has_utp and has_vsin_auth and account is None:
        return True

    # Load saved cookies for target_account and re-assert the critical VSiN/Piano auth cookies
    saved_cookies = _load_account_cookie_list(target_account)
    if not saved_cookies:
        return False

    to_set = []
    for c in saved_cookies:
        if not isinstance(c, dict):
            continue
        cname = str(c.get("name") or "")
        dom = str(c.get("domain") or "").lower()
        if cname == "cf_clearance":
            # Never overwrite live cf_clearance during normal auth cookie re-assertion
            continue
        if cname in CRITICAL_AUTH_COOKIE_NAMES or "vsin" in dom or "piano.io" in dom:
            sc = _sanitize_cookie_for_cdp(c)
            if sc is not None:
                to_set.append(sc)

    if not to_set:
        return False

    try:
        _cdp_browser_call("Storage.setCookies", {"cookies": to_set}, port=port)
        return True
    except Exception as exc:
        print(f"[chrome-lifecycle] Warning re-asserting VSiN auth cookies via CDP: {exc}", flush=True)
        return False


def rotate_8proxy_in_chrome(port: int = 9222, driver=None) -> dict:
    """
    Uses the **8PROXY · Free Mobile Proxy & IP Rotation** extension
    (`hodjlgogbombnpogfcadogikpnmegopk`) in Chrome to rotate/change the active proxy:
    1. Connects directly to the 8PROXY service worker via CDP WebSocket (or opens `popup.html`
       briefly if the service worker is asleep).
    2. Reads `getStateSnapshot()`.
    3. If the active proxy supports IP rotation (`type == "mobile"` or `url_ip_rotation`),
       triggers `rotateActiveProxy()`.
    4. Otherwise, cycles through the `proxies` list in 8PROXY after `session.activeProxyId`
       and calls `connectProxy(nextProxy.id)` until a live proxy connects cleanly.
    """
    import websocket

    info = {
        "rotated": False,
        "extension": "8proxy",
        "proxy_id": None,
        "port": None,
        "country": None,
        "external_ip": None,
        "server_summary": "",
    }

    def _find_8proxy_sw_ws() -> str | None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=3.0) as resp:
                targets = json.loads(resp.read())
            for t in targets:
                u = str(t.get("url") or "")
                if EIGHT_PROXY_EXTENSION_ID in u and t.get("type") == "service_worker":
                    return t.get("webSocketDebuggerUrl")
            for t in targets:
                u = str(t.get("url") or "")
                if EIGHT_PROXY_EXTENSION_ID in u and t.get("webSocketDebuggerUrl"):
                    return t.get("webSocketDebuggerUrl")
        except Exception:
            pass
        return None

    ws_url = _find_8proxy_sw_ws()
    temp_target_id = None

    # If the service worker was asleep, wake it by opening popup.html as a background target via CDP
    if not ws_url:
        try:
            res = _cdp_browser_call(
                "Target.createTarget",
                {"url": EIGHT_PROXY_POPUP_URL, "background": True},
                port=port,
            )
            temp_target_id = res.get("targetId")
            time.sleep(1.5)
            ws_url = _find_8proxy_sw_ws()
        except Exception:
            pass

    if not ws_url:
        print("⚠️ [8proxy] Could not find 8PROXY extension target in Chrome.", flush=True)
        if temp_target_id:
            try:
                _cdp_browser_call("Target.closeTarget", {"targetId": temp_target_id}, port=port)
            except Exception:
                pass
        return info

    ws = None
    try:
        ws = websocket.create_connection(ws_url, timeout=30)
        req_counter = 0

        def _eval_sw(expr: str) -> dict:
            nonlocal req_counter
            req_counter += 1
            rid = req_counter
            ws.send(
                json.dumps(
                    {
                        "id": rid,
                        "method": "Runtime.evaluate",
                        "params": {
                            "expression": expr,
                            "awaitPromise": True,
                            "returnByValue": True,
                        },
                    }
                )
            )
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == rid:
                    return (msg.get("result") or {}).get("result", {}).get("value") or {}

        state_res = _eval_sw(
            "typeof getStateSnapshot === 'function' "
            "? getStateSnapshot().then(s => ({ok: true, state: s})) "
            ": new Promise(r => chrome.runtime.sendMessage({type: 'getState'}, r))"
        )
        state = state_res.get("state") if isinstance(state_res, dict) and "state" in state_res else state_res
        if not isinstance(state, dict):
            state = {}
        proxies = state.get("proxies") or []
        session = state.get("session") or {}
        active_id = session.get("activeProxyId") or session.get("lastSelectedProxyId")
        old_ip = session.get("externalIp") or ""

        if not proxies:
            print("⚠️ [8proxy] No proxies configured in 8PROXY extension.", flush=True)
            return info

        # Check if active proxy supports in-place IP rotation URL
        active_proxy = next((p for p in proxies if p.get("id") == active_id), None)
        if active_proxy and (active_proxy.get("type") == "mobile" or active_proxy.get("url_ip_rotation")):
            rot_res = _eval_sw(
                "typeof rotateActiveProxy === 'function' "
                "? rotateActiveProxy('auto_failover') "
                ": new Promise(r => chrome.runtime.sendMessage({type: 'rotateProxy'}, r))"
            )
            if rot_res.get("ok"):
                new_sess = (rot_res.get("state") or {}).get("session") or {}
                new_ip = new_sess.get("externalIp") or ""
                info.update(
                    {
                        "rotated": True,
                        "proxy_id": active_proxy.get("id"),
                        "port": active_proxy.get("port"),
                        "country": active_proxy.get("countryCode"),
                        "external_ip": new_ip,
                        "server_summary": f"{active_proxy.get('host')}:{active_proxy.get('port')} ({active_proxy.get('countryCode')}) IP={new_ip}",
                    }
                )
                print(
                    f"🌍 [8proxy] Rotated active mobile proxy IP: {old_ip} -> {new_ip} "
                    f"({info['server_summary']})",
                    flush=True,
                )
                return info

        # Cycle through the proxies list starting after active_id
        start_idx = next((i for i, p in enumerate(proxies) if p.get("id") == active_id), -1)
        n_proxies = len(proxies)
        for offset in range(1, n_proxies + 1):
            cand = proxies[(start_idx + offset) % n_proxies]
            cid = cand.get("id")
            if not cid:
                continue
            print(
                f"🔄 [8proxy] Switching proxy from {active_id} ({old_ip}) -> "
                f"{cid} ({cand.get('host')}:{cand.get('port')}, country={cand.get('countryCode')})...",
                flush=True,
            )
            cid_json = json.dumps(cid)
            conn_res = _eval_sw(
                f"typeof connectProxy === 'function' "
                f"? connectProxy({cid_json}) "
                f": new Promise(r => chrome.runtime.sendMessage({{type: 'connectProxy', proxyId: {cid_json}}}, r))"
            )
            if conn_res.get("ok"):
                new_sess = (conn_res.get("state") or {}).get("session") or {}
                new_ip = new_sess.get("externalIp") or cand.get("lastExternalIp") or ""
                summary = f"{cand.get('host')}:{cand.get('port')} ({cand.get('countryCode') or '?'}) IP={new_ip}"
                info.update(
                    {
                        "rotated": True,
                        "proxy_id": cid,
                        "port": cand.get("port"),
                        "country": cand.get("countryCode"),
                        "external_ip": new_ip,
                        "server_summary": summary,
                    }
                )
                print(f"🌍 [8proxy] Connected to new proxy in 8PROXY: {summary}", flush=True)
                return info
            else:
                err = conn_res.get("error") or "connect failed"
                print(f"⚠️ [8proxy] Proxy {cid} (port {cand.get('port')}) failed ({err}); trying next...", flush=True)

    except Exception as exc:
        print(f"⚠️ [8proxy] Warning switching proxy via 8PROXY extension: {exc}", flush=True)
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        if temp_target_id:
            try:
                _cdp_browser_call("Target.closeTarget", {"targetId": temp_target_id}, port=port)
            except Exception:
                pass

    return info


# Keep backward-compatible alias so any caller referencing rotate_proton_vpn_to_random uses 8PROXY
def rotate_proton_vpn_to_random(driver=None, port: int = 9222) -> dict:
    return rotate_8proxy_in_chrome(port=port, driver=driver)


def inject_account_cookies_into_chrome(
    account: str = "julian",
    port: int = 9222,
    rotate_vpn: bool = False,
    ensure_main_tabs: bool = False,
    clear_cf_clearance: bool = False,
) -> bool:
    """
    Injects `account` ('julian' or 'pickalerts') cookies into Chrome on 127.0.0.1:port:
    1. Optionally rotates/switches the proxy in 8PROXY (when `rotate_vpn=True`).
    2. Clears old VSiN/Piano cookies (and `cf_clearance` if switching proxy IP on failover).
    3. Sets all cookies for `account` via browser-level CDP `Storage.setCookies`.
    """
    cookies = _load_account_cookie_list(account)
    if not cookies:
        print(f"[chrome-lifecycle] Warning: No cookies found for account '{account}'!", flush=True)
        return False

    sync_account_cookies_to_vsin_files(account)
    set_current_vsin_account(account, reason="inject_account_cookies")

    if rotate_vpn:
        rotate_8proxy_in_chrome(port=port)
        clear_cf_clearance = True

    cdp_cookies = [sc for sc in (_sanitize_cookie_for_cdp(c) for c in cookies) if sc is not None]

    try:
        existing = _cdp_browser_call("Storage.getCookies", {}, port=port).get("cookies", [])
        keep_non_vsin = []
        live_cf_cookies = []
        for c in existing:
            if not isinstance(c, dict):
                continue
            dom = str(c.get("domain") or "").lower()
            cname = str(c.get("name") or "")
            is_vsin_related = any(k in dom for k in ("vsin", "piano.io", "tinypass"))
            if cname in ("cf_clearance", "__cf_bm", "_cfuvid") and "vsin" in dom:
                if not clear_cf_clearance:
                    sc = _sanitize_cookie_for_cdp(c)
                    if sc:
                        live_cf_cookies.append(sc)
                continue
            if not is_vsin_related:
                sc = _sanitize_cookie_for_cdp(c)
                if sc:
                    keep_non_vsin.append(sc)

        # Strip stale cf_clearance from saved pickle so it never conflicts with a new proxy IP
        filtered_account_cookies = [
            c for c in cdp_cookies if c.get("name") not in ("cf_clearance", "__cf_bm", "_cfuvid")
        ]

        _cdp_browser_call("Storage.clearCookies", {}, port=port)
        merged = keep_non_vsin + filtered_account_cookies + live_cf_cookies
        _cdp_browser_call("Storage.setCookies", {"cookies": merged}, port=port)
        print(
            f"🍪 [chrome-lifecycle] Injected {len(filtered_account_cookies)} VSiN/Piano cookies for account '{account}' "
            f"({account}_cookies.pkl) via CDP Storage.setCookies (port {port}).",
            flush=True,
        )
    except Exception as exc:
        print(f"⚠️ [chrome-lifecycle] Error injecting {account}_cookies via CDP: {exc}", flush=True)
        return False

    if ensure_main_tabs:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=3.0) as resp:
                targets = json.loads(resp.read())
            has_dk = any(
                t.get("type") == "page"
                and "betting-splits" in str(t.get("url") or "").lower()
                and "source=circa" not in str(t.get("url") or "").lower()
                for t in targets
            )
            has_circa = any(
                t.get("type") == "page"
                and "betting-splits" in str(t.get("url") or "").lower()
                and "source=circa" in str(t.get("url") or "").lower()
                for t in targets
            )
            if not has_dk:
                _cdp_browser_call(
                    "Target.createTarget",
                    {"url": "https://data.vsin.com/betting-splits/?source=DK"},
                    port=port,
                )
                print("  🆕 [chrome-lifecycle] Opened permanent DK main tab in Chrome.", flush=True)
                time.sleep(2.0)
            if not has_circa:
                _cdp_browser_call(
                    "Target.createTarget",
                    {"url": "https://data.vsin.com/betting-splits/?source=CIRCA"},
                    port=port,
                )
                print("  🆕 [chrome-lifecycle] Opened permanent CIRCA main tab in Chrome.", flush=True)
                time.sleep(2.0)
        except Exception as tab_exc:
            print(f"[chrome-lifecycle] Warning ensuring main tabs: {tab_exc}", flush=True)

    return True


def failover_vsin_cookie_and_8proxy(
    port: int = 9222,
    reason: str = "VSiN issue/block detected",
    forced_account: str | None = None,
    ensure_main_tabs: bool = False,
) -> dict:
    """
    Failover handler when a VSiN issue (Cloudflare challenge/block or dead session) is detected:
    1. Respects a short cooldown so multiple callers in the same cycle don't double-rotate.
    2. Switches to the OTHER cookie set (`julian` <-> `pickalerts`).
    3. Rotates/changes the proxy in the **8PROXY** extension (`hodjlgogbombnpogfcadogikpnmegopk`).
    4. Injects the new account's cookies and clears stale `cf_clearance` from the old IP.
    5. Clears any open tab stuck on a Cloudflare block page (`Attention Required!`, `Just a moment...`)
       and clears the VSiN CAPTCHA tripwire so scraping can continue.
    """
    from vsin_captcha_guard import clear_vsin_captcha_guard

    now_ts = time.time()
    if LAST_FAILOVER_STATE_FILE.is_file() and forced_account is None:
        try:
            prev = json.loads(LAST_FAILOVER_STATE_FILE.read_text(encoding="utf-8"))
            elapsed = now_ts - float(prev.get("timestamp") or 0)
            if elapsed < FAILOVER_COOLDOWN_SECONDS:
                print(
                    f"⏳ [chrome-lifecycle] Failover already ran {elapsed:.1f}s ago "
                    f"(account={prev.get('account')}, proxy={prev.get('proxy_summary')}); skipping duplicate.",
                    flush=True,
                )
                return prev
        except Exception:
            pass

    prev_account = get_current_vsin_account(default="julian")
    next_account = choose_next_vsin_account(forced_account=forced_account, switch_to_other=(forced_account is None))

    print(
        f"🚨 [chrome-lifecycle] VSiN issue detected ({reason}). "
        f"Switching cookie '{prev_account}' -> '{next_account}' and rotating proxy via 8PROXY...",
        flush=True,
    )

    proxy_info = rotate_8proxy_in_chrome(port=port)
    inject_account_cookies_into_chrome(
        account=next_account,
        port=port,
        rotate_vpn=False,
        ensure_main_tabs=ensure_main_tabs,
        clear_cf_clearance=True,
    )

    # Reset any open page tab stuck on a Cloudflare block/challenge title
    try:
        import websocket

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=3.0) as resp:
            targets = json.loads(resp.read())
        for t in targets:
            if t.get("type") != "page":
                continue
            title_low = str(t.get("title") or "").lower()
            url_str = str(t.get("url") or "")
            if any(m in title_low for m in ("attention required", "just a moment", "access denied", "cloudflare")):
                ws_u = t.get("webSocketDebuggerUrl")
                if ws_u and "betting-splits" in url_str:
                    ws = websocket.create_connection(ws_u, timeout=10)
                    # Clear the stale challenge title immediately via about:blank before reloading on the new proxy
                    ws.send(json.dumps({"id": 1, "method": "Page.navigate", "params": {"url": "about:blank"}}))
                    time.sleep(0.4)
                    ws.send(json.dumps({"id": 2, "method": "Page.navigate", "params": {"url": url_str}}))
                    ws.close()
                    print(f"  🔄 [chrome-lifecycle] Reloaded blocked main tab on new proxy: {url_str}", flush=True)
                    time.sleep(3.5)
                elif t.get("id"):
                    _cdp_browser_call("Target.closeTarget", {"targetId": t["id"]}, port=port)
    except Exception:
        pass

    clear_vsin_captcha_guard(
        reason=f"Auto-failover to cookie='{next_account}' + 8PROXY={proxy_info.get('server_summary') or 'rotated'} ({reason})",
        notify_slack=False,
    )

    result = {
        "failed_over": True,
        "previous_account": prev_account,
        "account": next_account,
        "proxy_summary": proxy_info.get("server_summary") or "",
        "proxy_info": proxy_info,
        "reason": reason,
        "timestamp": now_ts,
        "updated_at": datetime.now(EASTERN).isoformat(),
    }
    try:
        LAST_FAILOVER_STATE_FILE.write_text(json.dumps(result, indent=2), encoding="utf-8")
    except Exception:
        pass
    return result


# Backward-compatible alias
def inject_julian_cookies_into_chrome(port: int = 9222, ensure_main_tabs: bool = False) -> bool:
    account = get_current_vsin_account(default="julian")
    return inject_account_cookies_into_chrome(
        account=account,
        port=port,
        rotate_vpn=False,
        ensure_main_tabs=ensure_main_tabs,
    )


def start_chrome_and_load_julian_cookies(
    caller: str = "hourly_cron",
    port: int = 9222,
    ensure_main_tabs: bool = False,
    account: str | None = None,
    rotate_vpn: bool = False,
) -> bool:
    """
    1. Marks the Chrome session active (/tmp/betsy_chrome_hourly_active.flag).
    2. If Chrome is NOT running on `port`, starts Chrome via `source open_chrome_linux.sh`
       and injects the active account's cookies.
    3. If Chrome IS already running on `port`:
       - **If a VSiN issue/CAPTCHA tripwire is active** (or `rotate_vpn=True` / `account` forced):
         triggers `failover_vsin_cookie_and_8proxy()` to switch to the other cookie (`julian` <-> `pickalerts`)
         and change the proxy using the **8PROXY** extension.
       - **Otherwise ("business as normal")**: leaves the active proxy, active cookie account, and
         open tabs undisturbed, and quietly ensures `__utp` + `vsin_auth=premium` are present in
         Chrome's cookie jar via CDP `Storage.setCookies`.
    """
    from vsin_captcha_guard import is_vsin_captcha_tripped

    now_est = datetime.now(EASTERN)
    slot_key = get_current_slot_key(now_est)
    current_account = account or get_current_vsin_account(default="julian")

    try:
        CHROME_ACTIVE_FLAG_FILE.write_text(
            json.dumps(
                {
                    "active": True,
                    "caller": caller,
                    "account": current_account,
                    "slot": slot_key,
                    "started_at": now_est.isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[chrome-lifecycle] Warning writing {CHROME_ACTIVE_FLAG_FILE}: {exc}", flush=True)

    chrome_was_running = is_chrome_debugger_up(port=port)
    if not chrome_was_running:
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
            f"(caller={caller}, account={current_account}, slot={slot_key})...",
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

    # Check if a tripwire/issue occurred that requires switching cookie + rotating 8PROXY
    if is_vsin_captcha_tripped(probe_chrome=True) or rotate_vpn:
        failover_vsin_cookie_and_8proxy(
            port=port,
            reason=f"tripwire/rotate triggered on {caller}",
            forced_account=account,
            ensure_main_tabs=ensure_main_tabs,
        )
        return True

    if not chrome_was_running or account is not None:
        inject_account_cookies_into_chrome(
            account=current_account,
            port=port,
            rotate_vpn=False,
            ensure_main_tabs=ensure_main_tabs,
        )
        return True

    # Healthy normal cycle ("business as normal"): keep proxy & account as-is, just ensure __utp is intact
    ensure_vsin_auth_cookies_via_cdp(account=current_account, port=port)
    print(
        f"✅ [chrome-lifecycle] Business as normal ({caller}, slot={slot_key}): "
        f"Chrome is healthy on port {port} with account='{current_account}' and active 8PROXY tunnel.",
        flush=True,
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
        acct = get_current_vsin_account(default="julian")
        print(
            f"✅ [chrome-lifecycle] Completed VSiN cycle ({caller}, slot={slot_key}). "
            f"Keeping existing Chrome browser open (active account='{acct}').",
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
    parser = argparse.ArgumentParser(description="Manage Chrome + VSiN Account Failover + 8PROXY rotation.")
    parser.add_argument("--start", action="store_true", help="Ensure Chrome is running and cookies are loaded.")
    parser.add_argument("--failover", action="store_true", help="Switch to the other VSiN cookie account and rotate proxy via 8PROXY.")
    parser.add_argument("--rotate-proxy", action="store_true", help="Rotate/switch proxy in 8PROXY extension.")
    parser.add_argument("--account", choices=["julian", "pickalerts"], default=None, help="Force a specific VSiN cookie account.")
    parser.add_argument("--no-vpn-rotate", action="store_true", help="Do not rotate proxy on --start.")
    parser.add_argument("--ensure-main-tabs", action="store_true", help="Ensure DK & CIRCA main tabs are open.")
    parser.add_argument("--stop", "--shutdown", dest="stop", action="store_true", help="Shut down Chrome and clear active flag.")
    parser.add_argument("--no-mark-slot", action="store_true", help="When stopping, do not mark the current slot as already run.")
    parser.add_argument("--status", action="store_true", help="Print current lifecycle status.")
    args = parser.parse_args()

    if args.failover:
        res = failover_vsin_cookie_and_8proxy(
            reason="manual CLI --failover",
            forced_account=args.account,
            ensure_main_tabs=args.ensure_main_tabs,
        )
        return 0 if res.get("failed_over") else 1

    if args.rotate_proxy:
        res = rotate_8proxy_in_chrome()
        return 0 if res.get("rotated") else 1

    if args.start:
        ok = start_chrome_and_load_julian_cookies(
            caller="cli",
            ensure_main_tabs=args.ensure_main_tabs,
            account=args.account,
            rotate_vpn=args.rotate_proxy,
        )
        return 0 if ok else 1

    if args.stop:
        shutdown_chrome_after_hourly_run(caller="cli", mark_hour_done=not args.no_mark_slot)
        return 0

    now_est = datetime.now(EASTERN)
    last_acct = get_current_vsin_account()
    print(f"Current Eastern Time: {now_est.strftime('%Y-%m-%d %I:%M:%S %p %Z')}")
    print(f"Lifecycle Enabled:    {is_vsin_hourly_mode_enabled()}")
    print(f"Session Active Now:   {is_chrome_hourly_session_active()}")
    print(f"VSiN Paused Now:      {is_vsin_paused_by_hourly_schedule()}")
    print(f"Active VSiN Account:  {last_acct}")
    print(f"Chrome Port 9222 Up:  {is_chrome_debugger_up()}")
    if CHROME_LAST_HOUR_MARKER_FILE.is_file():
        print(f"Last Completed Slot:  {CHROME_LAST_HOUR_MARKER_FILE.read_text(encoding='utf-8').strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
