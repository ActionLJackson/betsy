#!/usr/bin/env python3
"""
test_dk_gz_cookie.py

Fast VSiN page fetcher with full fallback chain:
1. Fast path: Attempts pure HTTP request using saved cookies from vsin_cookies.pkl / vsin_cookies.json.
2. Playwright MCP path: Tries port 8932 first, then port 8931.
3. Selenium / test5.py fallback path: If 8932 and 8931 are unavailable, falls back to test5.py (Chrome port 9222).
"""

import gzip
import json
import os
import pickle
import sys
import time
import requests

from vsin_captcha_guard import enforce_vsin_rate_limit

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
COOKIE_PATH = os.path.join(REPO_DIR, "vsin_cookies.pkl")
COOKIE_JSON_PATH = os.path.join(REPO_DIR, "vsin_cookies.json")


def save_output_content(content_bytes: bytes, output_path: str):
    """Writes content to .html.gz and .html paths."""
    if output_path.endswith(".gz"):
        gzip_file = output_path
        html_file = output_path[:-3] if output_path.endswith(".html.gz") else output_path + ".html"
    elif output_path.endswith(".html"):
        html_file = output_path
        gzip_file = output_path + ".gz"
    else:
        gzip_file = output_path + ".html.gz"
        html_file = output_path + ".html"

    os.makedirs(os.path.dirname(os.path.abspath(gzip_file)) or ".", exist_ok=True)
    with gzip.open(gzip_file, "wb") as f:
        f.write(content_bytes)

    try:
        with open(html_file, "wb") as f:
            f.write(content_bytes)
    except Exception:
        pass


def get_chrome_headers() -> dict:
    """Returns modern desktop Chrome browser headers."""
    return {
        "Host": "data.vsin.com",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-User": "?1",
        "Sec-Fetch-Dest": "document",
        "sec-ch-ua": '"Google Chrome";v="157", "Chromium";v="157", "Not?A_Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"macOS"',
        "Referer": "https://data.vsin.com/",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "max-age=0",
        "Priority": "u=0, i",
    }


def load_vsin_cookies() -> dict:
    """Loads sanitized VSiN cookies from vsin_cookies.pkl or falls back to jdawg.json / vsin_cookies.json."""
    from playwright_mcp_driver import sanitize_vsin_cookies

    for pkl_name in ("vsin_cookies.pkl", "jdawg.pkl", "pickalerts_cookies.pkl", "julian_cookies.pkl"):
        p_path = os.path.join(REPO_DIR, pkl_name)
        if os.path.exists(p_path):
            try:
                with open(p_path, "rb") as f:
                    c_list = sanitize_vsin_cookies(pickle.load(f))
                    c_dict = {c["name"]: c["value"] for c in c_list if isinstance(c, dict) and "name" in c and "value" in c}
                    if c_dict:
                        return c_dict
            except Exception:
                pass
    for json_name in ("jdawg.json", "vsin_cookies.json", "pickalerts_cookies.json", "julian_cookies.json"):
        j_path = os.path.join(REPO_DIR, json_name)
        if os.path.exists(j_path):
            try:
                with open(j_path, "r", encoding="utf-8") as f:
                    c_list = sanitize_vsin_cookies(json.load(f))
                    c_dict = {c["name"]: c["value"] for c in c_list if isinstance(c, dict) and "name" in c and "value" in c}
                    if c_dict:
                        return c_dict
            except Exception:
                pass
    return {}


def is_valid_vsin_html(text: str, url: str = "") -> bool:
    if not text or len(text) <= 100:
        return False
    text_lower = text.lower()
    if (
        "attention required! | cloudflare" in text_lower
        or "just a moment..." in text_lower
        or "bad request - request too long" in text_lower
        or "http error 400" in text_lower
    ):
        return False
    return (
        "sp-table-wrap" in text
        or "<table" in text_lower
        or "sp-league" in text_lower
        or "vsinexpertid=" in text_lower
        or "view=all" in url.lower()
    )


def try_requests_fast_path(url: str, output_path: str, allow_propicks: bool = False) -> bool:
    """Attempts to fetch URL using curl_cffi / requests and saved cookies."""
    if not allow_propicks and ("propicks" in url or "picks" in url):
        return False

    cookies = load_vsin_cookies()
    if not cookies:
        return False

    headers = get_chrome_headers()

    try:
        enforce_vsin_rate_limit(min_interval=10.0, caller="test_dk_gz_cookie (requests)")
        try:
            from curl_cffi import requests as creq
            resp = creq.get(url, cookies=cookies, headers=headers, impersonate="chrome", timeout=15)
        except Exception:
            resp = requests.get(url, cookies=cookies, headers=headers, timeout=15)

        if resp.status_code == 200 and is_valid_vsin_html(resp.text, url):
            save_output_content(resp.content, output_path)
            print(f"[vsin-cookie] Fetched {url} via saved cookies (fast path, {len(resp.content):,} bytes).")
            return True
    except Exception as exc:
        print(f"[vsin-cookie] Fast path exception: {exc}")

    return False


def is_logged_in(d) -> bool:
    try:
        cookie = d.get_cookie("vsin_auth")
        if cookie and str(cookie.get("value", "")).lower() in ("premium", "pro"):
            return True
    except Exception:
        pass

    try:
        is_valid = d.execute_script(
            "return (typeof tp !== 'undefined' && tp.pianoId && typeof tp.pianoId.isUserValid === 'function' && tp.pianoId.isUserValid());"
        )
        if is_valid:
            return True
    except Exception:
        pass
    return False


def fetch_via_driver(driver, target_url: str, output_file: str, label: str = "playwright-mcp") -> bool:
    original_window = driver.current_window_handle
    print(f"[vsin-cookie] Opening a new tab via {label} for isolation...")
    driver.switch_to.new_window("tab")

    try:
        enforce_vsin_rate_limit(min_interval=10.0, caller=f"test_dk_gz_cookie ({label})")
        print(f"[vsin-cookie] Navigating to: {target_url}")
        driver.get(target_url)
        time.sleep(4)

        if not is_logged_in(driver):
            print("[vsin-cookie] Detected logged out state. Attempting to load cookies from vsin_cookies.pkl...")
            if os.path.exists(COOKIE_PATH):
                try:
                    from playwright_mcp_driver import sanitize_vsin_cookies

                    with open(COOKIE_PATH, "rb") as f:
                        cookies = sanitize_vsin_cookies(pickle.load(f))
                    if hasattr(driver, "add_cookies"):
                        driver.add_cookies(cookies)
                    else:
                        for cookie in cookies:
                            try:
                                driver.add_cookie(cookie)
                            except Exception:
                                pass
                    enforce_vsin_rate_limit(min_interval=10.0, caller=f"test_dk_gz_cookie ({label} cookie refresh)")
                    print("[vsin-cookie] Cookies loaded and injected. Refreshing page...")
                    driver.refresh()
                    time.sleep(4)
                except Exception as e:
                    print(f"[vsin-cookie] Error injecting cookies: {e}")

        if is_logged_in(driver):
            print("[vsin-cookie] Successfully logged in! Saving/updating cookies to vsin_cookies.pkl...")
            try:
                if hasattr(driver, "save_vsin_cookies"):
                    driver.save_vsin_cookies()
                else:
                    from playwright_mcp_driver import sanitize_vsin_cookies

                    with open(COOKIE_PATH, "wb") as f:
                        pickle.dump(sanitize_vsin_cookies(driver.get_cookies()), f)
            except Exception as e:
                print(f"[vsin-cookie] Error saving cookies: {e}")

        page_text = driver.page_source or ""
        save_output_content(page_text.encode("utf-8"), output_file)
        return is_valid_vsin_html(page_text, target_url)
    finally:
        try:
            print("[vsin-cookie] Closing isolation tab...")
            driver.close()
            if original_window in driver.window_handles:
                driver.switch_to.window(original_window)
        except Exception as e:
            print(f"[vsin-cookie] Error during cleanup: {e}")


def fetch_vsin_with_fallback(target_url: str, output_file: str, port: str = "8933") -> bool:
    """
    Full fallback chain for fetching a VSiN URL:
    1. Cookie HTTP fast path (vsin_cookies.pkl / vsin_cookies.json).
    2. Playwright MCP on configured port (8933 / 8932 / 8931).
    3. test5.py (Selenium Chrome debugger on port 9222) and cookie retry.
    """
    # 1. Try fast path first
    if try_requests_fast_path(target_url, output_file):
        return True

    # 2. Try Playwright MCP (configured port -> 8933 -> 8932 -> 8931)
    from playwright_mcp_driver import connect_playwright_mcp, get_configured_playwright_port

    cfg_port = get_configured_playwright_port(8933)
    mcp_ports = []
    for cand_p in ([int(port)] if str(port).isdigit() and int(port) in (8931, 8932, 8933, 8934) else []) + [cfg_port, 8933, 8932, 8931]:
        if cand_p not in mcp_ports:
            mcp_ports.append(cand_p)

    for mcp_p in mcp_ports:
        driver = None
        try:
            print(f"[vsin-cookie] Trying Playwright MCP on port {mcp_p} ({target_url})...")
            driver = connect_playwright_mcp(mcp_url=f"http://127.0.0.1:{mcp_p}/mcp")
            if fetch_via_driver(driver, target_url, output_file, label=f"playwright-mcp:{mcp_p}"):
                return True
        except Exception as exc:
            print(f"[vsin-cookie] Playwright MCP port {mcp_p} unavailable: {exc}")
        finally:
            if driver:
                try:
                    driver.quit()
                except Exception:
                    pass

    # 3. Fallback to test5.py (Chrome debugger on port 9222) or cookie fast path (including propicks)
    print(f"[vsin-cookie] Ports {mcp_ports} unavailable. Falling back to test5.py (Chrome 9222) and cookie fast path...")
    if try_requests_fast_path(target_url, output_file, allow_propicks=True):
        return True

    try:
        from test5 import run_test5

        sel_port = port if (str(port).isdigit() and int(port) not in (8931, 8932, 8933, 8934)) else "9222"
        if run_test5(target_url, output_file, port=str(sel_port), sleep_time=5.0):
            print(f"[vsin-cookie] Fetched {target_url} via test5.py fallback (port {sel_port}).")
            return True
    except Exception as test5_exc:
        print(f"[vsin-cookie] test5.py fallback failed: {test5_exc}")

    return False


if __name__ == "__main__":
    use_stealth = "--stealth" in sys.argv
    if use_stealth:
        sys.argv.remove("--stealth")

    random_sleep = "--random-sleep" in sys.argv
    if random_sleep:
        sys.argv.remove("--random-sleep")

    # Strip any legacy --user args
    for arg in list(sys.argv[1:]):
        if arg.startswith("--user="):
            sys.argv.remove(arg)

    if len(sys.argv) < 3:
        print("Usage: python test_dk_gz_cookie.py <url> <output_gz_file> [port] [--random-sleep] [--stealth]")
        sys.exit(1)

    cli_url = sys.argv[1]
    cli_out = sys.argv[2]
    cli_port = sys.argv[3] if len(sys.argv) > 3 else "8932"

    if os.path.dirname(cli_out):
        os.makedirs(os.path.dirname(cli_out), exist_ok=True)

    if random_sleep or os.environ.get("VSIN_RANDOM_SLEEP") in ("1", "true", "yes"):
        import random
        sleep_secs = random.randint(60, 300)
        print(f"[vsin-cookie] Random sleep before request: waiting {sleep_secs}s ({sleep_secs / 60:.1f}m)...")
        time.sleep(sleep_secs)

    ok = fetch_vsin_with_fallback(cli_url, cli_out, port=cli_port)
    sys.exit(0 if ok else 1)
