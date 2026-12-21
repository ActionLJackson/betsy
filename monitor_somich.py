#!/usr/bin/env python3
import argparse
import os
import pickle
import subprocess
import sys
import time
from pathlib import Path

from vsin_captcha_guard import enforce_vsin_rate_limit

# --- CONFIGURATION ---
TARGET_URL = "https://vsin.com/horse-racing/"
REPO_DIR = Path(__file__).resolve().parent


def _matches_somich_link(href: str, text: str, title: str) -> bool:
    href = (href or "").strip()
    if not href.startswith("https://vsin.com/horse-racing/") or href in (
        "https://vsin.com/horse-racing/",
        "https://vsin.com/horse-racing",
    ):
        return False
    if "/page/" in href or "/category/" in href or "/tag/" in href:
        return False
    if any(exclude in href for exclude in ("vegas-odds", "betting-splits", "injury-report", "power-ratings", "games")):
        return False
    text_lower = (text or "").strip().lower()
    title_lower = (title or "").strip().lower()
    href_lower = href.lower()
    if "somich" in text_lower or "somich" in title_lower or "somich" in href_lower:
        keywords = ("pick", "prediction", "best bet", "preview", "racing", "horse")
        if any(kw in text_lower for kw in keywords) or any(kw in title_lower for kw in keywords) or any(kw in href_lower for kw in keywords):
            return True
    return False


def _extract_picks_from_html(html: str, include_commentary: bool) -> str:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    post_content = soup.select_one(".td-post-content") or soup
    elements = post_content.find_all(["p", "li", "h3"])
    content_output = []
    for elem in elements:
        text = elem.get_text(" ", strip=True)
        if not text:
            continue
        lower_text = text.lower()
        if any(
            phrase in lower_text
            for phrase in (
                "predictions and best bets",
                "predictions & best bets",
                "expert picks",
                "best bets",
                "somich's picks",
                "mike's picks",
            )
        ):
            content_output.append(f"*PICKS:* {text}")
        elif include_commentary:
            if len(text) > 50 and not text.startswith("VSiN") and not text.startswith("Follow "):
                content_output.append(f"_Commentary:_ {text}")
    return "\n\n".join(content_output)


def fetch_latest_somich_article_http(include_commentary: bool = True, last_url: str | None = None):
    """
    Cookie-aware HTTP fetcher for https://vsin.com/horse-racing/.
    Returns (handled: bool, current_url: str | None, picks_data: str | None).
      - handled=True means HTTP succeeded (even if no new Somich article was found).
      - handled=False means plain HTTP was challenged/unavailable so caller may fall back to browser.
    """
    import requests
    from bs4 import BeautifulSoup
    from vsin_captcha_guard import is_vsin_captcha_tripped

    if is_vsin_captcha_tripped(probe_chrome=False, caller="monitor_somich.py"):
        print("🛑 [monitor_somich] VSiN CAPTCHA tripwire is active; skipping HTTP fetch.")
        return True, None, None

    sess = requests.Session()
    sess.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    })
    loaded_via_pool = False
    try:
        from vsin_cookie_pool import apply_vsin_cookies_to_session

        loaded_via_pool = bool(
            apply_vsin_cookies_to_session(sess, REPO_DIR, rotate=True, caller="monitor_somich")
        )
    except Exception:
        loaded_via_pool = False

    if not loaded_via_pool:
        cookie_pkl = REPO_DIR / "vsin_cookies.pkl"
        if cookie_pkl.is_file():
            try:
                for c in pickle.loads(cookie_pkl.read_bytes()):
                    if isinstance(c, dict) and c.get("name") and c.get("value"):
                        sess.cookies.set(c["name"], c["value"], domain=c.get("domain", ".vsin.com"))
            except Exception as exc:
                print(f"[monitor_somich] Cookie load note: {exc}")

    try:
        enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_somich.py (http-list)")
        r_idx = sess.get(TARGET_URL, timeout=20)
        if r_idx.status_code != 200 or "td-main-content-wrap" not in r_idx.text:
            print(f"[monitor_somich] HTTP index fetch status={r_idx.status_code}, len={len(r_idx.text)}")
            return False, None, None
        soup_idx = BeautifulSoup(r_idx.text, "html.parser")
        current_url = None
        for a_el in soup_idx.select("h3.entry-title a, h3.td-module-title a"):
            href = (a_el.get("href") or "").strip()
            text = a_el.get_text(" ", strip=True)
            title = a_el.get("title") or ""
            if _matches_somich_link(href, text, title):
                print(f"Matched Mike Somich horse racing article from H3 feed (HTTP): href={href}, text={text}")
                current_url = href
                break
        if not current_url:
            for a_el in soup_idx.find_all("a"):
                href = (a_el.get("href") or "").strip()
                text = a_el.get_text(" ", strip=True)
                title = a_el.get("title") or ""
                if _matches_somich_link(href, text, title):
                    print(f"Fallback matched Mike Somich link (HTTP): href={href}, text={text}")
                    current_url = href
                    break
        if not current_url:
            print("[monitor_somich] No Mike Somich article currently listed on https://vsin.com/horse-racing/.")
            return True, None, None
        if current_url == last_url:
            return True, current_url, None

        enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_somich.py (http-article)")
        r_art = sess.get(current_url, timeout=20)
        if r_art.status_code != 200 or "td-post-content" not in r_art.text:
            print(f"[monitor_somich] HTTP article fetch status={r_art.status_code} for {current_url}")
            return False, current_url, None
        picks_data = _extract_picks_from_html(r_art.text, include_commentary=include_commentary)
        return True, current_url, picks_data or None
    except Exception as exc:
        print(f"[monitor_somich] HTTP fetch warning: {exc}")
        return False, None, None


def get_latest_blog_url(driver):
    """Finds the URL of the most recent horse racing picks/best bets blog post by Mike Somich."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_somich.py (horse-racing)")
    driver.get(TARGET_URL)
    try:
        WebDriverWait(driver, 30).until(
            EC.presence_of_element_located((By.CLASS_NAME, "td-main-content-wrap"))
        )
        h3_elements = driver.find_elements(By.XPATH, "//h3[contains(@class, 'entry-title') or contains(@class, 'td-module-title')]/a")
        for elem in h3_elements:
            try:
                href = elem.get_attribute("href")
                if _matches_somich_link(href, elem.text, elem.get_attribute("title")):
                    print(f"Matched Mike Somich horse racing article from H3 feed: href={href}, text={elem.text}")
                    return href.strip()
            except Exception:
                continue

        elements = driver.find_elements(By.TAG_NAME, "a")
        for elem in elements:
            try:
                href = elem.get_attribute("href")
                if _matches_somich_link(href, elem.text, elem.get_attribute("title")):
                    print(f"Fallback matched Mike Somich link: href={href}, text={elem.text}")
                    return href.strip()
            except Exception:
                continue

        return None
    except Exception as e:
        print(f"Error finding latest Somich article: {e}")
        return None


def extract_picks(driver, include_commentary):
    """Navigates to the article and scrapes picks and optional commentary."""
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    content_output = []
    WebDriverWait(driver, 30).until(EC.presence_of_element_located((By.CLASS_NAME, "td-post-sharing-bottom")))
    try:
        post_content = driver.find_element(By.CLASS_NAME, "td-post-content")
        elements = post_content.find_elements(By.XPATH, ".//p | .//li | .//h3")
    except Exception:
        elements = driver.find_elements(By.XPATH, "//p | .//li | //h3")

    for elem in elements:
        text = elem.text.strip()
        if not text:
            continue
        lower_text = text.lower()
        if any(phrase in lower_text for phrase in ["predictions and best bets", "predictions & best bets", "expert picks", "best bets", "somich's picks", "mike's picks"]):
            content_output.append(f"*PICKS:* {text}")
        elif include_commentary:
            if len(text) > 50 and not text.startswith("VSiN") and not text.startswith("Follow "):
                content_output.append(f"_Commentary:_ {text}")

    return "\n\n".join(content_output)


def post_to_slack(message, channel="horse-racing"):
    if not (os.environ.get("SLACK_BOT_TOKEN") or os.environ.get("PICKALERTS_SLACK_TOKEN")):
        print(f"⚠️ [monitor_somich] SLACK_BOT_TOKEN not set; skipping Slack post to #{channel}.")
        return False
    from venv_python import resolve_venv_python
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    py_bin = resolve_venv_python(repo_dir)
    post_slack_py = os.path.join(repo_dir, "post_slack.py")
    res = subprocess.run([py_bin, post_slack_py, message, channel], cwd=repo_dir)
    if res.returncode != 0:
        print(f"Failed to post to channel {channel}. Falling back to ai-service-plays...", file=sys.stderr)
        subprocess.run([py_bin, post_slack_py, message, "ai-service-plays"], cwd=repo_dir)
    return True


def _process_somich_article(current_url: str, picks_data: str, last_blog_path: str, dry_run: bool = False) -> None:
    if dry_run:
        print(f"[monitor_somich] [DRY-RUN] Found Mike Somich article: {current_url} ({len(picks_data)} chars of picks/commentary).")
        print(picks_data[:500])
        return

    from venv_python import ensure_venv_env, resolve_venv_python
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    py_bin = resolve_venv_python(repo_dir)
    venv_env = ensure_venv_env(os.environ, repo_dir=repo_dir)

    somich_picks_path = os.path.join(repo_dir, "gemini", "somich_picks.html")
    os.makedirs(os.path.dirname(somich_picks_path), exist_ok=True)
    with open(somich_picks_path, "w", encoding="utf-8") as f:
        f.write(picks_data)
    subprocess.call([py_bin, os.path.join(repo_dir, "mdconvert.py"), somich_picks_path], cwd=repo_dir, env=venv_env)

    post_to_slack(picks_data, "horse-racing")

    message_id = None
    for id_file in (
        "slack-msg-ts-horse-racing.txt",
        "../slack-msg-ts-horse-racing.txt",
        "slack-msg-ts.txt",
        "../slack-msg-ts.txt",
    ):
        if os.path.isfile(id_file):
            with open(id_file) as f:
                parts = f.read().strip().split(":")
                if len(parts) == 2:
                    message_id = parts[1]
            break

    somich_md_path = os.path.join(repo_dir, "gemini", "somich_picks.md")
    msg_id_arg = str(message_id) if message_id else ""
    if os.environ.get("OPENAI_API_KEY"):
        print("Running OpenAI analysis for Somich picks.")
        subprocess.run(["bash", "openai-somich.sh", somich_md_path, msg_id_arg], cwd=os.path.join(repo_dir, "openai"), env=venv_env)
    else:
        print("⚠️ [monitor_somich] OPENAI_API_KEY not set; skipping openai-somich.sh.")
    if os.environ.get("GEMINI_API_KEY"):
        print("Running Gemini analysis for Somich picks.")
        subprocess.run([py_bin, "gemini-somich-deep-research.py", somich_picks_path, msg_id_arg], cwd=os.path.join(repo_dir, "gemini"), env=venv_env)
    else:
        print("⚠️ [monitor_somich] GEMINI_API_KEY not set; skipping gemini-somich-deep-research.py.")

    with open(last_blog_path, "wb") as f:
        f.write(current_url.encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description="VSiN Mike Somich Horse Racing Picks Scraper")
    parser.add_argument("--commentary", action="store_true", default=True, help="Include commentary in the Slack post")
    parser.add_argument("--last_blog", type=str, default="last_somich_link.html",
                        help="Filename to store/read the last processed URL")
    parser.add_argument("--dry-run", action="store_true", help="Preview without posting to Slack or saving last_blog")
    args = parser.parse_args()

    last_url = None
    if os.path.exists(args.last_blog):
        with open(args.last_blog, "r") as f:
            last_url = f.read().strip()
            print(f"Resuming... Last processed URL loaded: {last_url}")

    print(f"Monitoring {TARGET_URL} for Mike Somich posts...")

    # 1. Primary cookie-aware HTTP path (works cleanly on Modal without Selenium/Playwright MCP)
    http_handled, current_url, picks_data = fetch_latest_somich_article_http(
        include_commentary=args.commentary,
        last_url=last_url,
    )
    if http_handled:
        if current_url and current_url != last_url:
            if picks_data:
                print(f"New blog detected (HTTP): {current_url}")
                _process_somich_article(current_url, picks_data, args.last_blog, dry_run=args.dry_run)
            else:
                err_msg = "Found new blog (HTTP) but could not extract picks yet. Retrying later..."
                print(err_msg)
                if not args.dry_run:
                    post_to_slack(err_msg)
        else:
            print("Found the same post at the top (or no new Somich article yet). Running next cycle.")
        sys.exit(0)

    # 2. Browser fallback (local Playwright MCP pool when plain HTTP is challenged)
    try:
        from playwright_mcp_driver import connect_headless_playwright_mcp
        driver = connect_headless_playwright_mcp(role="somich")
        print(f"✅ Successfully connected to Headless Playwright MCP pool ({driver.mcp_url}).")
    except Exception as e:
        print("⚠️ Could not initialize Headless Playwright MCP pool driver (skipping fallback).")
        if not args.dry_run:
            post_to_slack("Somich script is broken, headless Playwright MCP pool (8937/8931/8936) unavailable")
        print(e)
        return

    current_url = get_latest_blog_url(driver)
    if current_url and current_url != last_url:
        enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_somich.py (article)")
        print(f"New blog detected: {current_url}")
        driver.get(current_url)
        picks_data = extract_picks(driver, args.commentary)
        if picks_data:
            _process_somich_article(current_url, picks_data, args.last_blog, dry_run=args.dry_run)
        else:
            err_msg = "Found new blog but could not extract picks yet. Retrying later..."
            print(err_msg)
            if not args.dry_run:
                post_to_slack(err_msg)
    else:
        print("Found the same post at the top. Running next cycle")

    sys.exit(0)


if __name__ == "__main__":
    main()
