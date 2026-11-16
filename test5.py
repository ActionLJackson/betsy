#!/usr/bin/env python3
import gzip
import os
import pickle
import sys
import time
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service as ChromeService

REPO_DIR = os.path.dirname(os.path.abspath(__file__))


def save_output_files(content_bytes: bytes, output_path: str):
    """Writes content_bytes to output_path (and both .html and .html.gz when appropriate)."""
    out_dir = os.path.dirname(os.path.abspath(output_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    if output_path.endswith(".gz"):
        with gzip.open(output_path, "wb") as f:
            f.write(content_bytes)
        html_path = output_path[:-3] if output_path.endswith(".html.gz") else output_path + ".html"
        try:
            with open(html_path, "wb") as f:
                f.write(content_bytes)
        except Exception:
            pass
    elif output_path.endswith(".html"):
        with open(output_path, "wb") as f:
            f.write(content_bytes)
        try:
            with gzip.open(output_path + ".gz", "wb") as f:
                f.write(content_bytes)
        except Exception:
            pass
    else:
        with open(output_path, "wb") as f:
            f.write(content_bytes)
        try:
            with open(output_path + ".html", "wb") as f:
                f.write(content_bytes)
            with gzip.open(output_path + ".html.gz", "wb") as f:
                f.write(content_bytes)
        except Exception:
            pass


def connect_selenium_chrome(port: str = "9222"):
    chrome_options = Options()
    chrome_options.add_experimental_option("debuggerAddress", f"127.0.0.1:{port}")
    try:
        return webdriver.Chrome(options=chrome_options)
    except Exception:
        try:
            import json
            import urllib.request
            from vsin_chrome_manager import resolve_chromedriver_for_major

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=3) as resp:
                vinfo = json.loads(resp.read().decode("utf-8", errors="ignore"))
            browser_str = vinfo.get("Browser", "")
            major = browser_str.split("/")[-1].split(".")[0] if "/" in browser_str else ""
            drv_path = resolve_chromedriver_for_major(major)
            if drv_path:
                return webdriver.Chrome(service=ChromeService(executable_path=drv_path), options=chrome_options)
        except Exception:
            pass
        raise


def run_test5(target_url: str, output_file: str, port: str = "9222", sleep_time: float = 5.0) -> bool:
    driver = connect_selenium_chrome(port=port)
    original_window = driver.current_window_handle

    print(f"[test5] Opening a new tab on 127.0.0.1:{port} for isolation...")
    driver.switch_to.new_window("tab")

    try:
        print(f"[test5] Navigating to: {target_url}")
        driver.get(target_url)
        time.sleep(float(sleep_time))

        page_src = driver.page_source or ""
        if "sp-table-wrap" not in page_src and "vsinexpertid=" not in page_src.lower():
            # Try injecting saved cookies if logged out
            for c_name in ("vsin_cookies.pkl", "pickalerts_cookies.pkl", "julian_cookies.pkl"):
                c_path = os.path.join(REPO_DIR, c_name)
                if os.path.isfile(c_path):
                    try:
                        with open(c_path, "rb") as f:
                            cookies = pickle.load(f)
                        for c in cookies:
                            if isinstance(c, dict) and "name" in c and "value" in c:
                                try:
                                    driver.add_cookie({"name": c["name"], "value": c["value"], "domain": c.get("domain", ".vsin.com"), "path": c.get("path", "/")})
                                except Exception:
                                    pass
                        driver.refresh()
                        time.sleep(float(sleep_time))
                        page_src = driver.page_source or ""
                        if "sp-table-wrap" in page_src or "vsinexpertid=" in page_src.lower():
                            break
                    except Exception:
                        pass

        save_output_files(page_src.encode("utf-8"), output_file)
        is_valid = (
            ("sp-table-wrap" in page_src or "<table" in page_src.lower() or "vsinexpertid=" in page_src.lower() or "sp-league" in page_src.lower())
            and "attention required! | cloudflare" not in page_src.lower()
        )
        return is_valid
    finally:
        try:
            print("[test5] Closing isolation tab...")
            driver.close()
            if original_window in driver.window_handles:
                driver.switch_to.window(original_window)
        except Exception as e:
            print(f"[test5] Error during cleanup: {e}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python3 test5.py <URL> <OUTPUT_FILE> [PORT] [SLEEP_SECONDS]")
        sys.exit(1)

    t_url = sys.argv[1]
    out_file = sys.argv[2]
    t_port = sys.argv[3] if len(sys.argv) > 3 else "9222"
    t_sleep = float(sys.argv[4]) if len(sys.argv) > 4 else 5.0
    ok = run_test5(t_url, out_file, port=t_port, sleep_time=t_sleep)
    sys.exit(0 if ok else 1)
