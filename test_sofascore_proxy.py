#!/usr/bin/env python3
"""
Utility script to test and configure SOFASCORE_PROXY.
Tests connection, Cloudflare challenge bypass, and response latency for SofaScore.
Usage:
    python test_sofascore_proxy.py --proxy "http://user:pass@host:port" [--save]
    python test_sofascore_proxy.py --test-current
"""

import os
import sys
import time
import argparse
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    if os.path.exists(".env"):
        with open(".env") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() not in os.environ:
                        os.environ[k.strip()] = v.strip().strip("'\"")

try:
    from curl_cffi import requests as cffi_requests
    HAS_CURL_CFFI = True
except ImportError:
    import requests as cffi_requests
    HAS_CURL_CFFI = False


def test_proxy(proxy_url, query="swiatek", timeout=10):
    print(f"Testing SofaScore connection via: {proxy_url or 'DIRECT (No Proxy)'}")
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.sofascore.com/",
        "Origin": "https://www.sofascore.com",
    }

    t0 = time.time()
    try:
        if HAS_CURL_CFFI:
            sess = cffi_requests.Session(impersonate='chrome120', proxies=proxies, headers=headers)
        else:
            sess = cffi_requests.Session()
            sess.headers.update(headers)
            if proxies:
                sess.proxies = proxies

        url = f"https://api.sofascore.com/api/v1/search/all?q={query}"
        resp = sess.get(url, timeout=timeout)
        duration = round(time.time() - t0, 2)

        if resp.status_code == 200:
            data = resp.json()
            results = data.get("results", [])
            print(f"✅ SUCCESS ({duration}s)! HTTP 200 OK - Received {len(results)} search results.")
            for r in results[:2]:
                ent = r.get("entity", {})
                name = ent.get("name") or ent.get("slug") or "Unknown"
                print(f"   Sample: [{r.get('type')}] {name}")
            return True
        elif resp.status_code == 403:
            print(f"❌ BLOCKED ({duration}s): HTTP 403 Forbidden (Cloudflare challenge). Proxy IP is flagged.")
            return False
        else:
            print(f"⚠️ UNEXPECTED ({duration}s): HTTP {resp.status_code} - {resp.text[:100]}")
            return False

    except Exception as exc:
        duration = round(time.time() - t0, 2)
        print(f"❌ FAILED ({duration}s): Connection error: {exc}")
        return False


def save_to_env(proxy_url, env_path=".env"):
    if not os.path.exists(env_path):
        with open(env_path, "w") as f:
            f.write(f"SOFASCORE_PROXY={proxy_url}\n")
        print(f"Created {env_path} and saved SOFASCORE_PROXY.")
        return

    with open(env_path, "r") as f:
        lines = f.readlines()

    found = False
    new_lines = []
    for line in lines:
        if line.strip().startswith("SOFASCORE_PROXY="):
            new_lines.append(f"SOFASCORE_PROXY={proxy_url}\n")
            found = True
        else:
            new_lines.append(line)

    if not found:
        new_lines.append(f"\nSOFASCORE_PROXY={proxy_url}\n")

    with open(env_path, "w") as f:
        f.writelines(new_lines)
    print(f"✅ Successfully updated SOFASCORE_PROXY in {env_path}")


def find_working_free_proxy(timeout=4, max_check=25):
    import requests
    print("🔎 Searching for a working free elite proxy via Proxyscrape...")
    try:
        r = requests.get('https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=3000&country=all&ssl=yes&anonymity=elite', timeout=5)
        proxies = [f'http://{p.strip()}' for p in r.text.splitlines() if p.strip()]
    except Exception as e:
        print(f"❌ Error fetching proxy list: {e}")
        return None

    print(f"Testing up to {min(len(proxies), max_check)} candidate proxies...")
    for p in proxies[:max_check]:
        if test_proxy(p, timeout=timeout):
            print(f"🎉 Found working free proxy: {p}")
            return p
    print("❌ No working free proxies found from candidate list.")
    return None


def main():
    parser = argparse.ArgumentParser(description="Test and configure SOFASCORE_PROXY for Betsy.")
    parser.add_argument("--proxy", type=str, help="Proxy URL to test (e.g. http://user:pass@host:port or socks5://host:port)")
    parser.add_argument("--test-current", action="store_true", help="Test current SOFASCORE_PROXY from environment")
    parser.add_argument("--find-free", action="store_true", help="Auto-scan free public proxies to find one that bypasses Cloudflare")
    parser.add_argument("--save", action="store_true", help="Save tested proxy to .env if successful")
    parser.add_argument("--direct", action="store_true", help="Test direct connection without proxy")
    parser.add_argument("--env-file", type=str, default=".env", help="Path to .env file (default: .env)")
    args = parser.parse_args()

    if args.direct:
        proxy_to_test = None
    elif args.find_free:
        proxy_to_test = find_working_free_proxy()
        if not proxy_to_test:
            sys.exit(1)
    else:
        proxy_to_test = args.proxy
        if args.test_current or not proxy_to_test:
            proxy_to_test = os.environ.get("SOFASCORE_PROXY")
            if not proxy_to_test and not args.proxy:
                print("No proxy specified and SOFASCORE_PROXY is not set in environment.")
                print("Usage: python test_sofascore_proxy.py --proxy 'http://...' [--save]")
                print("       python test_sofascore_proxy.py --find-free [--save]")
                print("       python test_sofascore_proxy.py --direct")
                sys.exit(1)

    if not args.find_free:
        success = test_proxy(proxy_to_test)
    else:
        success = bool(proxy_to_test)

    if success and args.save:
        save_to_env(proxy_to_test, env_path=args.env_file)
    elif not success:
        sys.exit(1)


if __name__ == "__main__":
    main()
