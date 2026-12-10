#!/usr/bin/env python3
import argparse
import time
import sys
import os
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import subprocess

from vsin_captcha_guard import enforce_vsin_rate_limit

# --- CONFIGURATION ---
TARGET_URL = "https://vsin.com/horse-racing/"

def get_latest_blog_url(driver):
    """Finds the URL of the most recent horse racing picks/best bets blog post by Mike Somich."""
    enforce_vsin_rate_limit(min_interval=10.0, caller="monitor_somich.py (horse-racing)")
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
                if href.startswith("https://vsin.com/horse-racing/") and href not in ["https://vsin.com/horse-racing/", "https://vsin.com/horse-racing"]:
                    if "/page/" in href or "/category/" in href or "/tag/" in href:
                        continue
                    if any(exclude in href for exclude in ["vegas-odds", "betting-splits", "injury-report", "power-ratings", "games"]):
                        continue
                    
                    text_lower = elem.text.strip().lower()
                    title_lower = (elem.get_attribute("title") or "").strip().lower()
                    href_lower = href.lower()
                    
                    # Ensure the article is specifically related to Mike Somich
                    if "somich" in text_lower or "somich" in title_lower or "somich" in href_lower:
                        keywords = ["pick", "prediction", "best bet", "preview", "racing", "horse"]
                        if any(kw in text_lower for kw in keywords) or any(kw in title_lower for kw in keywords) or any(kw in href_lower for kw in keywords):
                            print(f"Matched Mike Somich horse racing article from H3 feed: href={href}, text={elem.text}")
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
                
                if href.startswith("https://vsin.com/horse-racing/") and href not in ["https://vsin.com/horse-racing/", "https://vsin.com/horse-racing"]:
                    if "/page/" in href or "/category/" in href or "/tag/" in href:
                        continue
                    if any(exclude in href for exclude in ["vegas-odds", "betting-splits", "injury-report", "power-ratings", "games"]):
                        continue
                        
                    text_lower = elem.text.strip().lower()
                    title_lower = (elem.get_attribute("title") or "").strip().lower()
                    href_lower = href.lower()
                    
                    # Ensure the article is specifically related to Mike Somich
                    if "somich" in text_lower or "somich" in title_lower or "somich" in href_lower:
                        keywords = ["pick", "prediction", "best bet", "preview", "racing", "horse"]
                        if any(kw in text_lower for kw in keywords) or any(kw in title_lower for kw in keywords) or any(kw in href_lower for kw in keywords):
                            print(f"Fallback matched Mike Somich link: href={href}, text={elem.text}")
                            return href
            except Exception:
                continue
                
        return None
    except Exception as e:
        print(f"Error finding latest Somich article: {e}")
        return None

def extract_picks(driver, include_commentary):
    """Navigates to the article and scrapes picks and optional commentary."""
    content_output = []
    
    # Wait for the article content to load
    WebDriverWait(driver, 30).until(EC.presence_of_element_located((By.CLASS_NAME, "td-post-sharing-bottom")))
    
    # Find all paragraph, list, and heading elements inside the post body
    try:
        post_content = driver.find_element(By.CLASS_NAME, "td-post-content")
        elements = post_content.find_elements(By.XPATH, ".//p | .//li | .//h3")
    except Exception:
        # Fallback to general tags if container is not found
        elements = driver.find_elements(By.XPATH, "//p | //li | //h3")
    
    for elem in elements:
        text = elem.text.strip()
        if not text:
            continue
            
        lower_text = text.lower()
        # VSiN highlights picks after this specific phrase (check case-insensitively and for variations)
        if any(phrase in lower_text for phrase in ["predictions and best bets", "predictions & best bets", "expert picks", "best bets", "somich's picks", "mike's picks"]):
            content_output.append(f"*PICKS:* {text}")
        elif include_commentary:
            # Include text blocks that aren't navigation/ads/social widgets
            if len(text) > 50 and not text.startswith("VSiN") and not text.startswith("Follow "):
                content_output.append(f"_Commentary:_ {text}")
                
    return "\n\n".join(content_output)

def post_to_slack(message, channel="horse-racing"):
    from venv_python import resolve_venv_python
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    py_bin = resolve_venv_python(repo_dir)
    post_slack_py = os.path.join(repo_dir, "post_slack.py")
    res = subprocess.run([py_bin, post_slack_py, message, channel], cwd=repo_dir)
    if res.returncode != 0:
        print(f"Failed to post to channel {channel}. Falling back to ai-service-plays...", file=sys.stderr)
        subprocess.run([py_bin, post_slack_py, message, "ai-service-plays"], cwd=repo_dir)
    return True

def main():
    parser = argparse.ArgumentParser(description="VSiN Mike Somich Horse Racing Picks Scraper")
    parser.add_argument("--commentary", action="store_true", default=True, help="Include commentary in the Slack post")
    parser.add_argument("--last_blog", type=str, default="last_somich_link.html", 
                        help="Filename to store/read the last processed URL")
    args = parser.parse_args()

    # --- PERSISTENCE LOGIC: READ LAST URL ---
    last_url = None
    if os.path.exists(args.last_blog):
        with open(args.last_blog, "r") as f:
            last_url = f.read().strip()
            print(f"Resuming... Last processed URL loaded: {last_url}")
            
    print(f"Monitoring {TARGET_URL} for Mike Somich posts...")

    try:
        from playwright_mcp_driver import connect_headless_playwright_mcp
        driver = connect_headless_playwright_mcp(role="somich")
        print(f"✅ Successfully connected to Headless Playwright MCP pool ({driver.mcp_url}).")
    except Exception as e:
        print("❌ FATAL: Could not initialize Headless Playwright MCP pool driver.")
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
            from venv_python import ensure_venv_env, resolve_venv_python
            repo_dir = os.path.dirname(os.path.realpath(__file__))
            py_bin = resolve_venv_python(repo_dir)
            venv_env = ensure_venv_env(os.environ, repo_dir=repo_dir)

            # Write picks to gemini/ so mdconvert can find them
            somich_picks_path = os.path.join(repo_dir, "gemini", "somich_picks.html")
            with open(somich_picks_path, "w", encoding="utf-8") as f:
                f.write(picks_data)
            subprocess.call([py_bin, os.path.join(repo_dir, "mdconvert.py"), somich_picks_path], cwd=repo_dir, env=venv_env)

            post_to_slack(picks_data, "horse-racing")
            
            print("Running AI analysis for Somich picks.")
            message_id = None
            candidate_files = [
                f'slack-msg-ts-horse-racing.txt',
                f'../slack-msg-ts-horse-racing.txt',
                'slack-msg-ts.txt',
                '../slack-msg-ts.txt',
            ]
            for id_file in candidate_files:
                if os.path.isfile(id_file):
                    with open(id_file) as f:
                        parts = f.read().strip().split(':')
                        if len(parts) == 2:
                            message_id = parts[1]
                    break

            somich_md_path = os.path.join(repo_dir, "gemini", "somich_picks.md")
            msg_id_arg = str(message_id) if message_id else ""
            subprocess.run(["bash", "openai-somich.sh", somich_md_path, msg_id_arg], cwd=os.path.join(repo_dir, "openai"), env=venv_env)
            subprocess.run([py_bin, "gemini-somich-deep-research.py", somich_picks_path, msg_id_arg], cwd=os.path.join(repo_dir, "gemini"), env=venv_env)

            last_url = current_url
            with open(args.last_blog, 'wb') as f:
                f.write(last_url.encode('utf-8'))
            sys.exit(0)
        else:
            err_msg = "Found new blog but could not extract picks yet. Retrying later..."
            print(err_msg)
            post_to_slack(err_msg)
    else:   
        print(f"Found the same post at the top. Running next cycle")

    sys.exit(0)

if __name__ == "__main__":
    main()
