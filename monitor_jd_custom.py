#!/usr/bin/env python3
import argparse
import time
import sys
import os
from pathlib import Path
import subprocess
from datetime import timedelta, date, datetime, time as dt_time
from zoneinfo import ZoneInfo

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

from vsin_captcha_guard import enforce_vsin_rate_limit

REPO_DIR = Path(__file__).resolve().parent
TARGET_URL = "https://vsin.com/nhl"


def is_jd_active_hours(now_dt=None):
    """
    Returns True if current time is within 11:00 AM to 8:00 PM EST/EDT (11:00 - 20:00).
    Returns False otherwise.
    """
    now_est = now_dt or datetime.now(ZoneInfo("America/New_York"))
    return dt_time(11, 0) <= now_est.time() <= dt_time(20, 0)


def get_or_open_jd_tab(driver):
    """
    Finds an existing tab for vsin.com/nhl, or a non-betting-splits tab,
    or creates a new tab so we never overwrite DraftKings or Circa tabs.
    Returns the window handle for the NHL tab.
    """
    try:
        handles = driver.window_handles
    except Exception as exc:
        print(f"Error querying window handles: {exc}")
        return None

    # 1. Prefer existing vsin.com/nhl tab
    for handle in handles:
        try:
            driver.switch_to.window(handle)
            if "vsin.com/nhl" in (driver.current_url or ""):
                return handle
        except Exception:
            continue

    # 2. Look for any generic or blank non-splits tab
    for handle in handles:
        try:
            driver.switch_to.window(handle)
            url = driver.current_url or ""
            if "betting-splits" not in url and not url.startswith("chrome://"):
                return handle
        except Exception:
            continue

    # 3. Otherwise create a new window tab
    try:
        driver.switch_to.new_window("tab")
        return driver.current_window_handle
    except Exception:
        return driver.current_window_handle


def close_jd_tab(driver, jd_handle=None):
    """
    Closes the NHL tab opened or used by this monitor run, ensuring focus
    switches back to a remaining tab (e.g. DK or Circa betting splits)
    so tabs do not accumulate in Chrome.
    """
    if not driver:
        return
    try:
        handles = driver.window_handles
        # If there's only one tab in Chrome, do not close it to keep Chrome alive
        if len(handles) <= 1:
            print("Only one tab open in Chrome; skipping tab close to keep Chrome alive.")
            return

        # 1. Close the tracked JD tab handle if present
        if jd_handle and jd_handle in driver.window_handles:
            try:
                driver.switch_to.window(jd_handle)
                driver.close()
                print("Closed NHL tab.")
            except Exception as exc:
                print(f"Error closing tracked JD tab ({jd_handle}): {exc}")

        # 2. Check for any leftover vsin.com/nhl or non-splits vsin tabs
        for handle in list(driver.window_handles):
            if len(driver.window_handles) <= 1:
                break
            try:
                driver.switch_to.window(handle)
                url = driver.current_url or ""
                if ("vsin.com/nhl" in url or ("vsin.com" in url and "betting-splits" not in url)) and not url.startswith("chrome://"):
                    driver.close()
                    print(f"Closed leftover NHL/VSiN tab: {url}")
            except Exception:
                continue

        # 3. Switch back to a remaining valid tab (e.g. DK or Circa)
        remaining = driver.window_handles
        if remaining:
            driver.switch_to.window(remaining[0])
    except Exception as e:
        print(f"Error during JD tab cleanup: {e}")


def get_latest_blog_url(driver):
    """Finds the URL of the most recent NHL Predictions/Picks blog post."""
    current_url = getattr(driver, "current_url", "") or ""
    if "betting-splits" in current_url:
        get_or_open_jd_tab(driver)
    enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_jd_custom.py (vsin.com/nhl)")
    driver.get(TARGET_URL)
    try:
        # Wait for the main content wrap to load
        WebDriverWait(driver, 30).until(
            EC.presence_of_element_located((By.CLASS_NAME, "td-main-content-wrap"))
        )

        # We target links inside H3 elements with standard entry/module title classes.
        h3_elements = driver.find_elements(By.XPATH, "//h3[contains(@class, 'entry-title') or contains(@class, 'td-module-title')]/a")

        for elem in h3_elements:
            try:
                href = elem.get_attribute("href")
                if not href:
                    continue
                href = href.strip()

                # We want a blog post URL (starts with category base, but is not the base itself)
                if href.startswith("https://vsin.com/nhl/") and href not in ["https://vsin.com/nhl/", "https://vsin.com/nhl"]:
                    # Exclude non-article links
                    if "/page/" in href or "/category/" in href or "/tag/" in href:
                        continue
                    if any(exclude in href for exclude in ["vegas-odds", "betting-splits", "injury-report", "power-ratings", "games"]):
                        continue

                    text = elem.text.strip().lower()
                    title = elem.get_attribute("title")
                    title = title.strip().lower() if title else ""

                    # Ensure the article is actually a picks/predictions/bets post
                    keywords = ["pick", "prediction", "best bet", "preview"]
                    if any(kw in text for kw in keywords) or any(kw in title for kw in keywords) or any(kw in href.lower() for kw in keywords):
                        print(f"Matched latest article from H3 feed: href={href}, text={elem.text}")
                        return href
            except Exception:
                continue

        # Fallback: scan all anchors on the page chronologically
        elements = driver.find_elements(By.TAG_NAME, "a")
        for elem in elements:
            try:
                href = elem.get_attribute("href")
                if not href:
                    continue
                href = href.strip()

                if href.startswith("https://vsin.com/nhl/") and href not in ["https://vsin.com/nhl/", "https://vsin.com/nhl"]:
                    if "/page/" in href or "/category/" in href or "/tag/" in href:
                        continue
                    if any(exclude in href for exclude in ["vegas-odds", "betting-splits", "injury-report", "power-ratings", "games"]):
                        continue

                    text = elem.text.strip().lower()
                    title = elem.get_attribute("title")
                    title = title.strip().lower() if title else ""

                    keywords = ["pick", "prediction", "best bet", "preview"]
                    if any(kw in text for kw in keywords) or any(kw in title for kw in keywords) or any(kw in href.lower() for kw in keywords):
                        print(f"Fallback matched latest link: href={href}, text={elem.text}")
                        return href
            except Exception:
                continue

        return None
    except Exception as e:
        print(f"Error finding latest blog: {e}")
        return None


def extract_picks(driver, include_commentary):
    """Navigates to the article and scrapes picks and optional commentary."""
    content_output = []

    # Wait for the article content to load
    WebDriverWait(driver, 30).until(EC.presence_of_element_located((By.CLASS_NAME, "td-post-sharing-bottom")))

    paragraphs = driver.find_elements(By.TAG_NAME, "p")
    for p in paragraphs:
        text = p.text.strip()
        if not text:
            continue

        # VSiN highlights picks after this specific phrase (check case-insensitively and for variations)
        lower_text = text.lower()
        if "predictions and best bets" in lower_text or "predictions & best bets" in lower_text or "expert picks" in lower_text:
            content_output.append(f"*PICKS:* {text}")
        elif include_commentary:
            # Basic heuristic: include descriptive text blocks that aren't navigation/ads
            if len(text) > 50 and not text.startswith("VSiN"):
                content_output.append(f"_Commentary:_ {text}")

    return "\n\n".join(content_output)


DEFAULT_CHANNEL = "player-props"


def post_to_slack(message, channel=DEFAULT_CHANNEL):
    script = REPO_DIR / "post_slack.py"
    subprocess.run([sys.executable, str(script), message, channel], cwd=str(REPO_DIR))
    return True


def main():
    parser = argparse.ArgumentParser(description="VSiN NHL Picks Scraper")
    parser.add_argument("--channel", type=str, default=DEFAULT_CHANNEL, help="Slack channel to post picks to")
    parser.add_argument("--openai-model", type=str, default="gpt-6-astra", help="OpenAI model to use (default: gpt-6-astra)")
    parser.add_argument("--skip-pikkit", action="store_true", help="Skip refreshing Pikkit NHL data before analysis")
    parser.add_argument("--commentary", action="store_true", default=True, help="Include game commentary in the Slack post")
    parser.add_argument("--force", action="store_true", help="Bypass the 11am-8pm EST runtime boundary.")
    parser.add_argument("--last_blog", type=str, default=str(REPO_DIR / "last_jd_link.html"),
                        help="Filename to store/read the last processed URL")
    args = parser.parse_args()

    now_est = datetime.now(ZoneInfo("America/New_York"))
    if not args.force and not is_jd_active_hours(now_est):
        print(f"⏰ [monitor-jd] Current time {now_est.strftime('%I:%M %p %Z')} is outside active window (11:00 AM - 8:00 PM EST). Skipping cleanly.")
        sys.exit(0)

    # --- PERSISTENCE LOGIC: READ LAST URL ---
    last_url = None
    if os.path.exists(args.last_blog):
        with open(args.last_blog, "r", encoding="utf-8") as f:
            last_url = f.read().strip()
            print(f"Resuming... Last processed URL loaded: {last_url}")

    # Connect to Playwright MCP (8932 -> 8931), falling back to Chrome debugger on 127.0.0.1:9222
    print(f"Monitoring {TARGET_URL} for new posts...")

    driver = None
    try:
        from playwright_mcp_driver import connect_playwright_mcp
        driver = connect_playwright_mcp()
        print(f"✅ Successfully connected to Playwright MCP ({driver.mcp_url}).")
    except Exception as e:
        print(f"⚠️ [monitor-jd-custom] Could not connect to Playwright MCP on 8932/8931 ({e}); trying Chrome 127.0.0.1:9222 fallback...")
        try:
            from test5 import connect_selenium_chrome
            driver = connect_selenium_chrome("9222")
            print("✅ Successfully connected to Chrome using debuggerAddress 127.0.0.1:9222.")
        except Exception as e2:
            print(f"⚠️ [monitor-jd-custom] Could not connect to Chrome on 127.0.0.1:9222: {e2}")
            return

    jd_handle = None
    try:
        jd_handle = get_or_open_jd_tab(driver)
        current_url = get_latest_blog_url(driver)
        if current_url and current_url != last_url:
            enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_jd_custom.py (article)")
            print(f"New blog detected: {current_url}")
            driver.get(current_url)

            picks_data = extract_picks(driver, args.commentary)

            if picks_data:
                # Write picks to gemini/ and todays_splits/ so mdconvert / agy can find them
                jd_picks_path = REPO_DIR / "gemini" / "jd_picks.html"
                jd_picks_path.parent.mkdir(parents=True, exist_ok=True)
                with open(jd_picks_path, "w", encoding="utf-8") as f:
                    f.write(picks_data)
                mdconvert_script = REPO_DIR / "mdconvert.py"
                subprocess.call([sys.executable, str(mdconvert_script), str(jd_picks_path)], cwd=str(REPO_DIR))

                todays_jd_path = REPO_DIR / "todays_splits" / "jd_picks.md"
                todays_jd_path.parent.mkdir(parents=True, exist_ok=True)
                with open(todays_jd_path, "w", encoding="utf-8") as f:
                    f.write(picks_data)

                post_to_slack(picks_data, "ai-service-plays")   
                post_to_slack(picks_data, args.channel)
                
                # Refresh latest Pikkit NHL splits and enrich DB right before running AI analysis
                if not args.skip_pikkit:
                    print("Refreshing Pikkit NHL data (pikkit_get_league.py --sport nhl --refresh-events --force)...")
                    try:
                        subprocess.run(
                            [
                                sys.executable,
                                str(REPO_DIR / "pikkit_get_league.py"),
                                "--sport", "nhl",
                                "--refresh-events",
                                "--force",
                            ],
                            cwd=str(REPO_DIR),
                            check=False,
                        )
                    except Exception as exc:
                        print(f"Warning: Failed to refresh Pikkit NHL splits before analysis: {exc}")

                print("Running AI analysis for JD picks...")
                message_id = None
                candidate_files = [
                    REPO_DIR / f"slack-msg-ts-{args.channel}.txt",
                    REPO_DIR / "slack-msg-ts-player-props.txt",
                    REPO_DIR / "slack-msg-ts-hockey.txt",
                    REPO_DIR / "slack-msg-ts-nhl.txt",
                    REPO_DIR / "slack-msg-ts.txt",
                ]
                for id_file in candidate_files:
                    if id_file.is_file():
                        with open(id_file, "r", encoding="utf-8") as f:
                            parts = f.read().strip().split(':')
                            if len(parts) == 2:
                                message_id = parts[1]
                        break

                env = os.environ.copy()
                env["PYTHON_BIN"] = sys.executable
                env["OPENAI_MODEL"] = args.openai_model

                # Generate NHL-only splits + Pikkit NHL per-slip prop breakdown
                try:
                    import psycopg2
                    from splits_helper import generate_nhl_only_jd_splits_and_props_markdown
                    dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
                    conn = psycopg2.connect(dsn)
                    conn.autocommit = True
                    nhl_ctx_path = REPO_DIR / "todays_splits" / "nhl_jd_splits_and_props.md"
                    generate_nhl_only_jd_splits_and_props_markdown(conn.cursor(), output_path=str(nhl_ctx_path))
                    conn.close()
                    print(f"Generated NHL-only splits + Pikkit prop context at {nhl_ctx_path}")
                except Exception as ctx_exc:
                    print(f"Warning generating nhl_jd_splits_and_props.md: {ctx_exc}")

                print(f"Running OpenAI analysis ({args.openai_model}) for JD picks...")
                try:
                    subprocess.run(["bash", "openai-jd.sh", "jd_picks.md", message_id or "", args.channel], cwd=str(REPO_DIR / "openai"), env=env)
                except Exception as e:
                    print(f"Error running openai-jd.sh: {e}")

                print("Running Gemini analysis for JD picks...")
                try:
                    subprocess.run(["bash", "gemini3_jd.sh", "jd_picks.md", message_id or "", args.channel], cwd=str(REPO_DIR / "gemini"), env=env)
                except Exception as e:
                    print(f"Error running gemini3_jd.sh: {e}")

                last_url = current_url
                with open(args.last_blog, "w", encoding="utf-8") as f:
                    f.write(last_url)
                print(f"Updated last processed URL: {last_url}")
            else:
                err_msg = "Found new blog but could not extract picks yet. Retrying later..."
                print(err_msg)
                post_to_slack(err_msg, args.channel)
        else:
            print("Found the same post at the top. Running next cycle")
    finally:
        close_jd_tab(driver, jd_handle)
        if driver and hasattr(driver, "quit"):
            try:
                driver.quit()
            except Exception:
                pass

    sys.exit(0)


if __name__ == "__main__":
    main()
