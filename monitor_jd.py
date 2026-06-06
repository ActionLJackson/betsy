#!/usr/bin/env python3
import argparse
import time
import sys
import os
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager
from datetime import timedelta, date
import subprocess

# --- CONFIGURATION ---
# SLACK_TOKEN = "xoxb-624891322981-10905874634738-fnf6yNN1XlC4ImKwnz6pQYXJ" # Replace with your Bot User OAuth Token
# SLACK_CHANNEL = "#nhl"
TARGET_URL = "https://vsin.com/nhl"

def get_latest_blog_url(driver):
    """Finds the URL of the most recent NHL Predictions/Picks blog post."""
    driver.get(TARGET_URL)
    try:
        # Wait for the main content wrap to load
        WebDriverWait(driver, 30).until(
            EC.presence_of_element_located((By.CLASS_NAME, "td-main-content-wrap"))
        )
        
        # We target links inside H3 elements with standard entry/module title classes.
        # These are used for article headers in WordPress themes, and are ordered chronologically.
        # This guarantees we look at the main feed before any sidebar or footer links.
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

def post_to_slack(message, channel="nhl"):
    subprocess.run(["./post_slack.py", message, channel])
    return True

def main():
    parser = argparse.ArgumentParser(description="VSiN NHL Picks Scraper")
    parser.add_argument("--commentary", action="store_true", default=True, help="Include game commentary in the Slack post")
    parser.add_argument("--last_blog", type=str, default="last_jd_link.html", 
                        help="Filename to store/read the last processed URL")
    args = parser.parse_args()

    # --- PERSISTENCE LOGIC: READ LAST URL ---
    last_url = None
    if os.path.exists(args.last_blog):
        with open(args.last_blog, "r") as f:
            last_url = f.read().strip()
            print(f"Resuming... Last processed URL loaded: {last_url}")
    # Connect to existing Chrome instance
    chrome_options = Options()
    chrome_options.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
    
    print(f"Monitoring {TARGET_URL} for new posts...")

    while True:
        try:
            # ChromeDriverManager handles the download/path automatically
            #service = Service(ChromeDriverManager().install())
            driver = webdriver.Chrome(options=chrome_options)
            print("✅ Successfully connected to Chrome using ChromeDriverManager.")
        except Exception as e:
            print("❌ FATAL: Could not initialize WebDriver.")
            post_to_slack("JD script is broken, something with chromedriver maybe")
            print(e)
            return
        current_url = get_latest_blog_url(driver)
        if current_url and current_url != last_url:
            print(f"New blog detected: {current_url}")
            driver.get(current_url)
            
            picks_data = extract_picks(driver, args.commentary)
            
            if picks_data:
                # Write picks to gemini/ so mdconvert can find them
                jd_picks_path = os.path.join("gemini", "jd_picks.html")
                with open(jd_picks_path, "w", encoding="utf-8") as f:
                    f.write(picks_data)
                subprocess.call(["./mdconvert.py", jd_picks_path])

                post_to_slack(picks_data, "nhl")

                # # If jd_approval.md already exists and was written today, skip the
                # # Gemini API call and just repost the cached analysis.
                # approval_path = os.path.join("gemini", "jd_approval.md")
                # if os.path.isfile(approval_path) and \
                #         date.fromtimestamp(os.path.getmtime(approval_path)) == date.today():
                #     print("jd_approval.md is from today — skipping Gemini, reposting cached analysis.")
                #     with open(approval_path, "r", encoding="utf-8") as f:
                #         cached = f.read().strip()
                #     if cached:
                #         subprocess.call(["./post_slack.py", cached, "nhl"])
        
                print("Running Gemini for JD picks.")
                message_id = None
                candidate_files = [
                    f'slack-msg-ts-nhl.txt',
                    f'../slack-msg-ts-nhl.txt',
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

                subprocess.run(["bash", "openai-jd.sh", "jd_picks.md", message_id], cwd="gemini/")
                subprocess.run(["python3", "gemini-deep-research.py", jd_picks_path, message_id], cwd="gemini/")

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
