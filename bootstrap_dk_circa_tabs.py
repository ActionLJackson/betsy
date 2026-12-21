#!/usr/bin/env python3
"""
bootstrap_dk_circa_tabs.py

Daily 7:00 AM Chrome (port 9222) tab manager and "Other Leagues" / "Soccer" / "Tennis"
seeding script that works hand-in-hand with update_dk_circa_browser.py:

1. Protects the two permanent main overview tabs (DK & CIRCA view=updated)
   and any non-VSiN tabs (e.g. TheRx), refreshing the two main tabs to seed main sports.
2. Audits any existing open VSiN league/sport tabs in Chrome 9222:
   - Refreshes and imports/updates their splits in sports.data.
   - Closes any league tab that does not meet today's scheduled game threshold
     (DK: >= 5 games scheduled for today; CIRCA: > 5 games scheduled for today).
3. Visits https://data.vsin.com/betting-splits/?source=DK&view=all and checks each
   link under "Other Leagues", "Soccer", and "Tennis" (like monitor_dk_other.py):
   - Opens the link in a Chrome 9222 tab and imports all games into sports.data.
   - If it has >= 5 games scheduled specifically for today, leaves the tab open
     for update_dk_circa_browser.py to scrape every 15 minutes.
   - If it has < 5 games scheduled for today, closes the tab after importing.
4. Visits https://data.vsin.com/betting-splits/?source=CIRCA&view=all and checks each
   link under "Other Leagues", "Soccer", and "Tennis":
   - Opens the link in a Chrome 9222 tab and updates Circa splits in sports.data.
   - If it has > 5 games scheduled specifically for today, leaves the tab open
     for update_dk_circa_browser.py to scrape every 15 minutes; otherwise closes it.
"""

import argparse
import datetime as dt
import fcntl
import gzip
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import psycopg2

REPO_DIR = Path(__file__).resolve().parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

from dk_splits_db import ensure_dk_line_columns
from update_dk_circa_browser import (
    DB_DSN,
    is_dk_circa_active_hours,
    is_vsin_paused,
    parse_tab_splits,
    vsin_pause_reason,
)
from vsin_captcha_guard import (
    VsinCaptchaDetectedError,
    check_driver_for_vsin_captcha,
    enforce_vsin_rate_limit,
    inspect_open_vsin_tabs_passively,
    is_vsin_captcha_tripped,
)

EASTERN_TZ = ZoneInfo("America/New_York")
MARKER_FILE_DEFAULT = "/tmp/betsy_dk_circa_tabs_bootstrap_last_date.txt"
BOOTSTRAP_LOCK_FILE = "/tmp/betsy_bootstrap_tabs_running.lock"
OTHER_SECTION_LABELS = {"main sports", "other leagues", "other", "soccer", "tennis"}
EXCLUDED_SPORTS = {"BOX", "BOXING", "CBASE", "NAS", "NASCAR", "F1", "GOLF", "PGA", "LIV"}
DEFAULT_MAX_LEAGUE_TABS = max(0, int(os.environ.get("BOOTSTRAP_MAX_LEAGUE_TABS", "2")))


def classify_tab_url(url: str):
    """
    Classifies a browser tab URL:
      - ("non_vsin", None, None, None): Non-VSiN tab (never touch or close)
      - ("main", source, None, None): Main permanent DK or CIRCA overview tab (never close)
      - ("picker", source, None, None): ?view=all league picker page without sport/league
      - ("league", source, sport, league): Sport/league specific tab
    """
    if not url or not url.startswith("http") or "betting-splits" not in url:
        return ("non_vsin", None, None, None)

    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    url_lower = url.lower()

    source_param = qs.get("source", [""])[0].upper()
    if "CIRCA" in source_param or "source=circa" in url_lower:
        source = "CIRCA"
    else:
        source = "DK"

    sport = qs.get("sport", [""])[0].strip().upper()
    league = qs.get("league", [""])[0].strip()
    view = qs.get("view", [""])[0].strip().lower()

    if not sport and not league:
        if view == "all":
            return ("main", source, None, None)
        return ("main", source, None, None)

    return ("league", source, sport, league)


def extract_other_leagues_from_picker(soup: BeautifulSoup, default_source: str = "DK", allowed_sections=None):
    """
    Extracts league links under 'Main Sports', 'Other Leagues', 'Soccer', and 'Tennis'
    from VSiN's view=all page.
    Matches monitor_dk_other.py / monitor_circa_other.py behavior.
    """
    section_filter = {s.strip().lower() for s in allowed_sections} if allowed_sections else OTHER_SECTION_LABELS
    leagues = []
    seen_keys = set()
    labels = soup.find_all(class_="sp-league-section-label")
    for label_tag in labels:
        label_text = label_tag.get_text(strip=True)
        if label_text.lower() not in section_filter:
            continue

        picker_div = label_tag.find_next_sibling(class_="sp-league-picker")
        if not picker_div:
            continue

        for card in picker_div.find_all("a", class_="sp-league-card"):
            href = (card.get("href") or "").strip()
            if not href:
                continue

            sport_match = re.search(r"sport=([^&]+)", href)
            league_match = re.search(r"league=([^&]+)", href)
            if not sport_match:
                continue

            sport_code = sport_match.group(1).strip().upper()
            league_id = league_match.group(1).strip() if league_match else ""

            if sport_code in EXCLUDED_SPORTS or league_id.upper() in EXCLUDED_SPORTS:
                continue

            count_div = card.find(class_="sp-league-count")
            games = 0
            if count_div:
                try:
                    games = int(re.sub(r"[^\d+]", "", count_div.get_text(strip=True)))
                except Exception:
                    games = 0

            if games <= 0:
                continue

            if href.startswith("http"):
                full_url = href
            else:
                full_url = "https://data.vsin.com/betting-splits/" + href

            key = (default_source.upper(), sport_code, league_id)
            if key in seen_keys:
                continue
            seen_keys.add(key)

            leagues.append({
                "section": label_text,
                "source": default_source.upper(),
                "sport": sport_code,
                "league": league_id,
                "url": full_url,
                "games": games,
            })

    leagues.sort(key=lambda x: x["games"], reverse=True)
    return leagues


def pace_sleep(sleep_min: float, sleep_max: float, label: str = ""):
    eff_min = max(15.0, float(sleep_min or 15.0))
    eff_max = max(eff_min, float(sleep_max or 18.0))
    jitter = round(random.uniform(eff_min, eff_max), 2) if sleep_max > 0 else 15.0
    enforce_vsin_rate_limit(min_interval=jitter, caller=label or "bootstrap_dk_circa_tabs")


def wait_for_vsin_dom(driver, timeout: int = 15):
    selector = ".sp-league-picker, .sp-league-section-label, div.sp-table-wrap, table.sp-table"
    try:
        if hasattr(driver, "wait_for_selector"):
            driver.wait_for_selector(selector, timeout=timeout)
        else:
            from selenium.webdriver.common.by import By
            from selenium.webdriver.support.ui import WebDriverWait
            from selenium.webdriver.support import expected_conditions as EC

            WebDriverWait(driver, timeout).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, selector))
            )
    except Exception:
        pass
    time.sleep(1.5)
    if check_driver_for_vsin_captcha(driver, caller="bootstrap_dk_circa_tabs.py"):
        raise VsinCaptchaDetectedError("VSiN CAPTCHA challenge detected during tab bootstrap")


def save_html_snapshots(html: str, gz_path: str, html_path: str = None, todays_path: Path = None, dry_run: bool = False):
    if dry_run or not html:
        return
    html_bytes = html.encode("utf-8")
    os.makedirs(os.path.dirname(gz_path) or ".", exist_ok=True)
    with gzip.open(gz_path, "wb") as f_gz:
        f_gz.write(html_bytes)
    if html_path:
        with open(html_path, "wb") as f_html:
            f_html.write(html_bytes)
    if todays_path:
        try:
            todays_path.parent.mkdir(parents=True, exist_ok=True)
            todays_path.write_text(html, encoding="utf-8")
        except Exception:
            pass


def safe_close_current_tab(driver, fallback_handles: list):
    """Closes the currently active tab and switches to a valid remaining window handle."""
    try:
        driver.close()
    except Exception as exc:
        print(f"  ⚠️ Warning closing tab: {exc}", flush=True)

    try:
        remaining = driver.window_handles
        for h in fallback_handles:
            if h in remaining:
                driver.switch_to.window(h)
                return
        if remaining:
            driver.switch_to.window(remaining[0])
    except Exception as exc:
        print(f"  ⚠️ Warning switching to fallback tab after close: {exc}", flush=True)


SOCCER_TENNIS_SPORTS = {"SOC", "SOCCER", "EPL", "UCL", "MLS", "TEN", "TENNIS"}


def should_keep_league_tab_open(
    source: str,
    today_games: int,
    sport: str = "",
    section: str = "",
    dk_min_games: int = 6,
    circa_min_games: int = 6,
) -> bool:
    """
    Keeps ANY league/sport view tab open when it has strictly > 5 games
    scheduled today (default threshold = 6). Any view with <= 5 games active
    today is closed after seeding dk_id / circa_id so update_dk_circa_browser.py
    updates its individual games by dk_id / circa_id right before game time via
    splits_history.php.
    """
    threshold = int(dk_min_games if (source or "").upper() == "DK" else circa_min_games)
    return int(today_games) >= threshold


def bootstrap_tabs(
    host: str = "127.0.0.1",
    port: int = 8932,
    mcp_url: str | None = None,
    output_dir: str = "selenium",
    sleep_min: float = 15.0,
    sleep_max: float = 18.0,
    dk_min_games: int = 6,
    circa_min_games: int = 6,
    max_league_tabs: int = DEFAULT_MAX_LEAGUE_TABS,
    dry_run: bool = False,
    quiet: bool = False,
    force: bool = False,
    check_marker: bool = False,
    marker_file: str = MARKER_FILE_DEFAULT,
    allowed_sections=None,
    rotate_vpn: bool = False,
):
    pause_reason = vsin_pause_reason("bootstrap_dk_circa_tabs.py")
    if pause_reason:
        print(f"⏸️ [VSiN Pause] bootstrap_dk_circa_tabs.py is PAUSED ({pause_reason}). Exiting cleanly.")
        return 0

    lock_fd = open(BOOTSTRAP_LOCK_FILE, "w")
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_fd.write(str(os.getpid()))
        lock_fd.flush()
    except BlockingIOError:
        print("⏭️ [tab-bootstrap] Another bootstrap_dk_circa_tabs.py instance is already running. Exiting cleanly.")
        lock_fd.close()
        return 0

    now_ny = dt.datetime.now(EASTERN_TZ)
    today_str = now_ny.strftime("%Y-%m-%d")
    timestamp_str = now_ny.strftime("%Y-%m-%d_%H%M%S")

    if not force and not is_dk_circa_active_hours(now_ny):
        print(
            f"⏰ [tab-bootstrap] Overnight break window (2:00 AM - 7:00 AM EST). "
            f"Current time {now_ny.strftime('%I:%M %p %Z')} is on break. Exiting cleanly."
        )
        return 0

    if check_marker and not force and os.path.isfile(marker_file):
        try:
            last_date = Path(marker_file).read_text(encoding="utf-8").strip()
            if last_date == today_str:
                print(f"✅ [tab-bootstrap] Daily tab bootstrap already completed for {today_str} ({marker_file}). Skipping.")
                return 0
        except Exception:
            pass

    from playwright_mcp_driver import connect_playwright_mcp, resolve_mcp_url
    from vsin_chrome_manager import (
        inject_vsin_cookies_into_driver,
        load_saved_vsin_cookies,
        rotate_proton_vpn_server,
        select_wallst_profile_if_picker_shown,
    )

    eff_mcp_url = resolve_mcp_url(host=host, port=port, mcp_url=mcp_url)
    print(f"🌐 [tab-bootstrap] Connecting to Playwright MCP server at {eff_mcp_url} (with 8931 fallback) for {today_str}...", flush=True)
    try:
        driver = connect_playwright_mcp(host=host, port=port, mcp_url=mcp_url)
    except Exception as exc:
        print(f"⚠️ [tab-bootstrap] Unable to connect to Playwright MCP server on 8932 or 8931: {exc}")
        from update_dk_circa_browser import poll_splits_via_cookie_or_test5_fallback
        return poll_splits_via_cookie_or_test5_fallback(output_dir=output_dir, dry_run=dry_run, quiet=quiet)

    try:
        select_wallst_profile_if_picker_shown(driver=driver, host=host, port=port)
    except Exception as picker_exc:
        print(f"  ⚠️ [tab-bootstrap] Profile picker check note: {picker_exc}", flush=True)

    if rotate_vpn and not dry_run:
        try:
            rotate_proton_vpn_server(driver)
        except Exception as vpn_exc:
            print(f"  ⚠️ [tab-bootstrap] Proton VPN rotation note: {vpn_exc}", flush=True)

    conn = None
    cur = None
    if not dry_run:
        try:
            conn = psycopg2.connect(DB_DSN)
            conn.autocommit = True
            cur = conn.cursor()
            ensure_dk_line_columns(cur)
        except Exception as exc:
            print(f"❌ [tab-bootstrap] Database connection error: {exc}", file=sys.stderr)
            try:
                driver.quit()
            except Exception:
                pass
            return 1

    if not os.path.isabs(output_dir):
        output_dir = str(REPO_DIR / output_dir)
    os.makedirs(output_dir, exist_ok=True)
    todays_splits_dir = REPO_DIR / "todays_splits"
    todays_splits_dir.mkdir(parents=True, exist_ok=True)

    protected_handles = []
    main_tabs_by_source = {}  # source -> handle
    existing_league_tabs = []  # list of (handle, url, source, sport, league)
    picker_tabs = []  # list of (handle, url, source)

    try:
        initial_handles = list(driver.window_handles)
    except Exception as exc:
        print(f"⚠️ [tab-bootstrap] Error querying window handles: {exc}")
        try:
            driver.quit()
        except Exception:
            pass
        return 0

    print(f"🔍 [tab-bootstrap] Inspecting {len(initial_handles)} currently open Chrome tab(s)...", flush=True)

    if inspect_open_vsin_tabs_passively(driver, caller="bootstrap_dk_circa_tabs.py"):
        print("🛑 [tab-bootstrap] Open VSiN tab has active CAPTCHA challenge. Aborting immediately before visiting any VSiN pages.")
        try:
            driver.quit()
        except Exception:
            pass
        if cur:
            cur.close()
        if conn:
            conn.close()
        return 0

    if hasattr(driver, "prune_blank_tabs"):
        pruned_n = driver.prune_blank_tabs()
        if pruned_n:
            print(f"🧹 [tab-bootstrap] Pruned {pruned_n} stray about:blank tab(s).", flush=True)

    if hasattr(driver, "list_tabs_metadata"):
        tabs_meta = driver.list_tabs_metadata()
        tab_pairs = [(t.get("handle"), t.get("url") or "") for t in tabs_meta if t.get("handle")]
    else:
        tab_pairs = []
        for idx, handle in enumerate(initial_handles):
            try:
                driver.switch_to.window(handle)
                tab_pairs.append((handle, driver.current_url or ""))
            except Exception as exc:
                print(f"  [Tab {idx+1}] Warning reading tab URL: {exc}")

    for idx, (handle, url) in enumerate(tab_pairs):
        if not url or url.strip().lower() in ("about:blank", "chrome://newtab/", "chrome://newtab"):
            continue
        kind, source, sport, league = classify_tab_url(url)
        if kind == "non_vsin":
            protected_handles.append(handle)
            print(f"  🛡️ [Tab {idx+1}] Protected non-VSiN tab: {url}")
        elif kind == "main":
            protected_handles.append(handle)
            main_tabs_by_source[source] = handle
            print(f"  🛡️ [Tab {idx+1}] Protected permanent {source} main tab: {url}")
        elif kind == "picker":
            picker_tabs.append((handle, url, source))
        elif kind == "league":
            existing_league_tabs.append((handle, url, source, sport, league))

    # If a picker tab (view=all without sport/league) is the ONLY main tab for DK or CIRCA, protect it!
    for handle, url, source in picker_tabs:
        if source not in main_tabs_by_source:
            protected_handles.append(handle)
            main_tabs_by_source[source] = handle
            print(f"  🛡️ Protecting {source} view=all tab as permanent main tab: {url}")
        else:
            # Close stray duplicate picker tab
            print(f"  🧹 Closing leftover duplicate {source} view=all picker tab: {url}")
            if not dry_run:
                try:
                    driver.switch_to.window(handle)
                    safe_close_current_tab(driver, protected_handles)
                except Exception:
                    pass

    total_inserted_dk = 0
    total_updated_dk = 0
    total_updated_circa = 0
    tabs_kept_open = []
    tabs_closed = []
    processed_leagues = set()  # (source, sport, league)
    main_tab_sport_counts = {"DK": {}, "CIRCA": {}}
    request_count = 0

    # -------------------------------------------------------------------------
    # Step 1: Refresh the two permanent main tabs (DK first, then CIRCA) so main
    # sports are seeded before Circa updates and before checking other leagues.
    # If either permanent main tab is missing (e.g. after a reboot or Chrome restart),
    # automatically open it and restore VSiN cookies if needed.
    # Always keep the two main tabs open regardless of game count!
    # -------------------------------------------------------------------------
    for source in ("DK", "CIRCA"):
        if is_vsin_captcha_tripped():
            print("🛑 [tab-bootstrap] VSiN CAPTCHA tripwire tripped; stopping Step 1 immediately.")
            break
        handle = main_tabs_by_source.get(source)
        default_main_url = f"https://data.vsin.com/betting-splits/?source={source}&view=updated"
        try:
            if not handle:
                if dry_run:
                    print(f"\n[DRY-RUN] Permanent {source} main tab is missing; would open {default_main_url}", flush=True)
                    continue
                pace_sleep(sleep_min, sleep_max, f"opening missing permanent {source} main tab")
                print(f"\n🆕 [Step 1] Opening missing permanent {source} main tab: {default_main_url}", flush=True)
                driver.switch_to.new_window("tab")
                handle = driver.current_window_handle
                driver.get(default_main_url)
                wait_for_vsin_dom(driver)
                request_count += 1
                # Ensure VSiN Pro cookies are present in Chrome session (supports vsin_cookies.pkl & vsin_cookies.json)
                try:
                    auth_c = driver.get_cookie("vsin_auth")
                    saved_cookies = load_saved_vsin_cookies()
                    if (not auth_c or str(auth_c.get("value", "")).lower() not in ("premium", "pro")) and saved_cookies:
                        inject_vsin_cookies_into_driver(driver)
                        pace_sleep(sleep_min, sleep_max, f"reloading permanent {source} main tab after cookie injection")
                        driver.get(default_main_url)
                        wait_for_vsin_dom(driver)
                except Exception as c_exc:
                    print(f"   ⚠️ Warning checking/restoring VSiN cookies: {c_exc}", flush=True)
                main_tabs_by_source[source] = handle
                protected_handles.append(handle)
                url = driver.current_url or default_main_url
            else:
                driver.switch_to.window(handle)
                url = driver.current_url or default_main_url
                pace_sleep(sleep_min, sleep_max, f"refreshing permanent {source} main tab")
                print(f"\n🔄 [Step 1] Refreshing permanent {source} main tab (always kept open): {url}", flush=True)
                driver.refresh()
                wait_for_vsin_dom(driver)
                request_count += 1

            html = driver.page_source or ""
            if "sp-table-wrap" in html or "<table" in html.lower():
                src_prefix = source.lower()
                archive_path = os.path.join(output_dir, f"{src_prefix}-{timestamp_str}.all.html.gz")
                daily_path = os.path.join(output_dir, f"{src_prefix}-{today_str}.all.html.gz")
                save_html_snapshots(
                    html,
                    gz_path=archive_path,
                    todays_path=todays_splits_dir / f"{src_prefix}.all.html",
                    dry_run=dry_run,
                )
                if not dry_run:
                    with gzip.open(daily_path, "wb") as f_gz:
                        f_gz.write(html.encode("utf-8"))

                soup = BeautifulSoup(html, "html.parser")
                stats = parse_tab_splits(soup, source, cur, dry_run=dry_run, quiet=quiet)
                total_inserted_dk += stats["inserted_dk"]
                total_updated_dk += stats["updated_dk"]
                total_updated_circa += stats["updated_circa"]
                main_tab_sport_counts[source] = stats.get("games_by_sport", {})
                today_cnt = stats.get("games_by_date", {}).get(today_str, 0)
                print(
                    f"   ✅ Permanent {source} main tab refreshed (today's games={today_cnt}, "
                    f"dates={stats.get('games_by_date', {})}, sports={main_tab_sport_counts[source]}) — keeping tab open."
                )
        except Exception as exc:
            print(f"   ⚠️ Warning refreshing permanent {source} main tab: {exc}", flush=True)

    # -------------------------------------------------------------------------
    # Step 2: Close any leftover open sport/league tabs in Chrome 9222 immediately.
    # Only the 2 permanent main tabs (DK & CIRCA) stay open; "Other" games are
    # seeded at 7:00 AM and later polled per-game by dk_id / circa_id (~1h before start).
    # -------------------------------------------------------------------------
    if existing_league_tabs:
        print(f"\n🧹 [Step 2] Closing {len(existing_league_tabs)} leftover open league/sport tab(s)...", flush=True)

    # -------------------------------------------------------------------------
    # Step 2: Audit any existing open sport/league tabs on port 8932:
    # - Refresh & parse their splits into sports.data.
    # - Keep Soccer/Tennis tabs with > 5 games today open; close all others so
    #   they are polled directly via splits_history.php line-history pages.
    # -------------------------------------------------------------------------
    if existing_league_tabs:
        print(f"\n🧹 [Step 2] Auditing {len(existing_league_tabs)} existing open league/sport tab(s)...", flush=True)

    for handle, url, source, sport, league in existing_league_tabs:
        try:
            if handle not in driver.window_handles or is_vsin_captcha_tripped():
                continue
            driver.switch_to.window(handle)
            pace_sleep(sleep_min, sleep_max, f"auditing existing {source} {sport}.{league} tab")
            driver.refresh()
            wait_for_vsin_dom(driver)
            request_count += 1
            tab_html = driver.page_source or ""

            today_games = 0
            if tab_html and ("sp-table-wrap" in tab_html or "<table" in tab_html.lower()):
                src_prefix = source.lower()
                league_suffix = f"{sport}.{league}" if league else sport
                league_base = os.path.join(output_dir, f"{src_prefix}-{today_str}.{league_suffix}")
                sport_tag = "ufc" if sport in ("UFC", "MMA") else (
                    f"{sport.lower()}.{league}" if league else sport.lower()
                )
                save_html_snapshots(
                    tab_html,
                    gz_path=league_base + ".html.gz",
                    html_path=league_base + ".html",
                    todays_path=todays_splits_dir / f"{src_prefix}.{sport_tag}.html",
                    dry_run=dry_run,
                )
                league_soup = BeautifulSoup(tab_html, "html.parser")
                stats = parse_tab_splits(league_soup, source, cur, dry_run=dry_run, quiet=quiet)
                total_inserted_dk += stats["inserted_dk"]
                total_updated_dk += stats["updated_dk"]
                total_updated_circa += stats["updated_circa"]
                today_games = stats.get("games_by_date", {}).get(today_str, 0)

            processed_leagues.add((source, sport, league))
            wants_open = should_keep_league_tab_open(
                source=source,
                today_games=today_games,
                sport=sport,
                dk_min_games=dk_min_games,
                circa_min_games=circa_min_games,
            )
            if wants_open and len(tabs_kept_open) < max_league_tabs:
                protected_handles.append(handle)
                tabs_kept_open.append(url)
                print(
                    f"  📌 [Keep Open {len(tabs_kept_open)}/{max_league_tabs}] {source} {sport} "
                    f"(league={league}): {today_games} games today (>5) -> {url}",
                    flush=True,
                )
            else:
                reason = (
                    f"tab cap {max_league_tabs} reached"
                    if wants_open
                    else f"{today_games} games today"
                )
                print(f"  🔒 [Close -> Line History] {source} {sport} (league={league}): {reason} -> {url}", flush=True)
                if not dry_run:
                    safe_close_current_tab(driver, protected_handles)
                tabs_closed.append(url)
        except VsinCaptchaDetectedError:
            print("  🛑 CAPTCHA detected during Step 2 tab audit; halting immediately!", flush=True)
            break
        except Exception:
            continue

    # -------------------------------------------------------------------------
    # Step 3 & Step 4: Check view=all ("Other Leagues", "Soccer", "Tennis") for DK & CIRCA:
    # - Seeds dk_id / circa_id into sports.data for all leagues.
    # - Keeps Soccer & Tennis tabs with > 5 games today open for 15m polling.
    # - Closes all <= 5 and Other League tabs so update_dk_circa_browser.py fetches
    #   their games directly via splits_history.php line-history pages.
    # -------------------------------------------------------------------------
    for source in ("DK", "CIRCA"):
        picker_url = f"https://data.vsin.com/betting-splits/?source={source}&view=all"
        src_prefix = source.lower()
        picker_base = os.path.join(output_dir, f"{src_prefix}-{today_str}.other")

        if is_vsin_captcha_tripped():
            print(f"🛑 [tab-bootstrap] VSiN CAPTCHA tripwire tripped; skipping {source} other leagues.")
            break

        pace_sleep(sleep_min, sleep_max, f"fetching {source} view=all picker")
        print(f"\n🔎 [Step 3 - {source}] Opening worker tab for view=all picker & leagues: {picker_url}", flush=True)

        picker_html = ""
        worker_handle = None
        try:
            driver.switch_to.new_window("tab")
            worker_handle = driver.current_window_handle
            driver.get(picker_url)
            wait_for_vsin_dom(driver)
            request_count += 1
            picker_html = driver.page_source or ""

            if not picker_html:
                print(f"  ⚠️ Empty DOM from {picker_url}, skipping {source} other leagues.")
                continue

            save_html_snapshots(
                picker_html,
                gz_path=picker_base + ".html.gz",
                html_path=picker_base + ".html",
                dry_run=dry_run,
            )

            picker_soup = BeautifulSoup(picker_html, "html.parser")
            leagues = extract_other_leagues_from_picker(
                picker_soup, default_source=source, allowed_sections=allowed_sections
            )
            print(
                f"📋 [{source} view=all] Found {len(leagues)} active league link(s) across "
                f"'Main Sports', 'Other Leagues', 'Soccer', and 'Tennis' to seed dk_id / circa_id.",
                flush=True,
            )

            for idx, lg in enumerate(leagues, 1):
                if is_vsin_captcha_tripped():
                    print("    🛑 [tab-bootstrap] VSiN CAPTCHA tripwire active; halting league seeding loop immediately.")
                    break
                sport_code = lg["sport"]
                league_id = lg["league"]
                target_url = lg["url"]
                card_games = lg["games"]
                section_name = lg["section"]
                league_key = (source, sport_code, league_id)

                if league_key in processed_leagues:
                    continue

                if section_name.lower() == "main sports":
                    already_on_main = main_tab_sport_counts.get(source, {}).get(sport_code.upper(), 0)
                    if card_games <= already_on_main:
                        print(
                            f"\n  ⏭️ [{idx}/{len(leagues)}] Skipping {source} [Main Sports] {sport_code}: "
                            f"all {card_games} game(s) already covered on permanent main tab ({already_on_main}).",
                            flush=True,
                        )
                        processed_leagues.add(league_key)
                        continue

                league_label = f"{sport_code}.{league_id}" if league_id else sport_code
                league_suffix = f"{sport_code}.{league_id}" if league_id else sport_code
                league_base = os.path.join(output_dir, f"{src_prefix}-{today_str}.{league_suffix}")
                league_gz_path = league_base + ".html.gz"
                if (
                    os.environ.get("BOOTSTRAP_OVERWRITE_LEAGUES", "0") not in ("1", "true", "yes")
                    and os.path.isfile(league_gz_path)
                    and os.path.getsize(league_gz_path) > 100
                ):
                    # Check cached snapshot to see if this is a >5 games today view that needs its tab open
                    reopen_needed = False
                    try:
                        cached_html = gzip.open(league_gz_path, "rt", encoding="utf-8", errors="ignore").read()
                        c_stats = parse_tab_splits(BeautifulSoup(cached_html, "html.parser"), source, cur, dry_run=True, quiet=True)
                        c_today = c_stats.get("games_by_date", {}).get(today_str, 0)
                        if len(tabs_kept_open) < max_league_tabs and should_keep_league_tab_open(
                            source=source,
                            today_games=c_today,
                            sport=sport_code,
                            section=section_name,
                            dk_min_games=dk_min_games,
                            circa_min_games=circa_min_games,
                        ):
                            reopen_needed = True
                    except Exception:
                        pass
                    if not reopen_needed:
                        print(
                            f"\n  ⏭️ [{idx}/{len(leagues)}] Skipping {source} [{section_name}] {sport_code} "
                            f"(league={league_id or 'all'}): already seeded today ({os.path.basename(league_gz_path)}).",
                            flush=True,
                        )
                        processed_leagues.add(league_key)
                        continue

                if not worker_handle or worker_handle not in driver.window_handles:
                    driver.switch_to.new_window("tab")
                    worker_handle = driver.current_window_handle
                else:
                    driver.switch_to.window(worker_handle)

                pace_sleep(sleep_min, sleep_max, f"{source} {league_label} [{idx}/{len(leagues)}]")
                print(
                    f"\n  [{idx}/{len(leagues)}] Seeding {source} [{section_name}] {sport_code} "
                    f"(league={league_id or 'all'}, card_total={card_games}): {target_url}",
                    flush=True,
                )

                tab_html = ""
                try:
                    driver.get(target_url)
                    wait_for_vsin_dom(driver)
                    request_count += 1
                    tab_html = driver.page_source or ""
                except VsinCaptchaDetectedError:
                    print(f"    🛑 CAPTCHA detected on {target_url}; stopping all further VSiN requests immediately!", flush=True)
                    break
                except Exception as exc:
                    print(f"    ⚠️ Error loading {target_url}: {exc}", flush=True)
                    continue

                processed_leagues.add(league_key)
                today_games = 0
                dates_summary = {}

                if tab_html and ("sp-table-wrap" in tab_html or "<table" in tab_html.lower()):
                    sport_tag = "ufc" if sport_code in ("UFC", "MMA") else (
                        f"{sport_code.lower()}.{league_id}" if league_id else sport_code.lower()
                    )
                    save_html_snapshots(
                        tab_html,
                        gz_path=league_base + ".html.gz",
                        html_path=league_base + ".html",
                        todays_path=todays_splits_dir / f"{src_prefix}.{sport_tag}.html",
                        dry_run=dry_run,
                    )

                    league_soup = BeautifulSoup(tab_html, "html.parser")
                    stats = parse_tab_splits(league_soup, source, cur, dry_run=dry_run, quiet=quiet)
                    total_inserted_dk += stats["inserted_dk"]
                    total_updated_dk += stats["updated_dk"]
                    total_updated_circa += stats["updated_circa"]
                    dates_summary = stats.get("games_by_date", {})
                    today_games = dates_summary.get(today_str, 0)
                else:
                    print(f"    ⚠️ No betting splits table found on {target_url}")

                wants_open = should_keep_league_tab_open(
                    source=source,
                    today_games=today_games,
                    sport=sport_code,
                    section=section_name,
                    dk_min_games=dk_min_games,
                    circa_min_games=circa_min_games,
                )
                keep_open = (not dry_run) and wants_open and len(tabs_kept_open) < max_league_tabs
                if keep_open:
                    protected_handles.append(worker_handle)
                    tabs_kept_open.append(target_url)
                    worker_handle = None
                    print(
                        f"    📌 [KEEP OPEN {len(tabs_kept_open)}/{max_league_tabs}] {source} {sport_code} (league={league_id}): "
                        f"{today_games} games today (>5), all dates={dates_summary} — keeping tab open.",
                        flush=True,
                    )
                else:
                    tabs_closed.append(target_url)
                    if wants_open and not dry_run:
                        print(
                            f"    ✅ [SEEDED -> LINE HISTORY (cap {max_league_tabs} full)] {source} {sport_code} (league={league_id}): "
                            f"{today_games} games today ({today_str}), all dates={dates_summary} — will poll via splits_history.php respecting enforce_vsin_rate_limit.",
                            flush=True,
                        )
                    else:
                        print(
                            f"    ✅ [SEEDED -> LINE HISTORY] {source} {sport_code} (league={league_id}): "
                            f"{today_games} games today ({today_str}), all dates={dates_summary} — will poll via splits_history.php.",
                            flush=True,
                        )
        except Exception as exc:
            print(f"  ⚠️ Error in {source} other-leagues seeding loop: {exc}", flush=True)
        finally:
            if worker_handle and worker_handle in driver.window_handles and worker_handle not in protected_handles:
                try:
                    driver.switch_to.window(worker_handle)
                    safe_close_current_tab(driver, protected_handles)
                except Exception:
                    pass

    # Focus back on a main tab before disconnecting WebDriver
    try:
        remaining = driver.window_handles
        for source in ("DK", "CIRCA"):
            h = main_tabs_by_source.get(source)
            if h and h in remaining:
                driver.switch_to.window(h)
                break
    except Exception:
        pass

    try:
        driver.quit()
    except Exception:
        pass

    if cur:
        cur.close()
    if conn:
        conn.close()

    # Run mdconvert.py to refresh markdown split files if not dry_run
    if not dry_run and (REPO_DIR / "mdconvert.py").is_file():
        try:
            subprocess.run([sys.executable, str(REPO_DIR / "mdconvert.py")], cwd=REPO_DIR, timeout=60, check=False)
        except Exception as exc:
            print(f"  ⚠️ Warning running mdconvert.py: {exc}")

    # Record completion marker for today (only if not aborted by CAPTCHA tripwire)
    if not dry_run and not is_vsin_captcha_tripped():
        try:
            Path(marker_file).write_text(today_str, encoding="utf-8")
        except Exception as exc:
            print(f"  ⚠️ Warning writing marker file {marker_file}: {exc}")

    print("\n" + "=" * 72)
    print(f"🏁 [tab-bootstrap] Completed 7:00 AM VSiN DK & Circa Tab Bootstrap for {today_str}")
    print(f"   DK Inserted: {total_inserted_dk} | DK Updated: {total_updated_dk} | CIRCA Updated: {total_updated_circa}")
    print(f"   League Tabs Kept Open ({len(tabs_kept_open)}):")
    for u in tabs_kept_open:
        print(f"     - {u}")
    print(f"   League Tabs Closed ({len(tabs_closed)}):")
    for u in tabs_closed:
        print(f"     - {u}")
    print("=" * 72)
    return 0


def main():
    from playwright_mcp_driver import get_configured_playwright_port
    parser = argparse.ArgumentParser(
        description="Daily 7:00 AM Playwright MCP tab manager and DK/Circa 'Other' leagues bootstrapper."
    )
    parser.add_argument("--port", type=int, default=get_configured_playwright_port(8932), help="Playwright MCP port (default: PLAYWRIGHT_PORT or 8932).")
    parser.add_argument("--host", type=str, default=os.environ.get("PLAYWRIGHT_MCP_HOST", "127.0.0.1"), help="Playwright MCP host (default: 127.0.0.1).")
    parser.add_argument("--mcp-url", type=str, default=os.environ.get("PLAYWRIGHT_MCP_URL"), help="Explicit Playwright MCP URL (e.g. http://127.0.0.1:8932/mcp).")
    parser.add_argument("--output-dir", type=str, default="selenium", help="Directory for snapshot storage (default: selenium).")
    parser.add_argument("--sleep-min", type=float, default=15.0, help="Minimum random sleep between page loads in seconds (default: 15.0, floor: 15.0).")
    parser.add_argument("--sleep-max", type=float, default=18.0, help="Maximum random sleep between page loads in seconds (default: 18.0).")
    parser.add_argument("--rotate-vpn", action="store_true", help="Rotate Proton VPN server before bootstrapping tabs.")
    parser.add_argument("--no-vpn-rotate", action="store_true", help="Do not rotate Proton VPN server before bootstrapping tabs (default).")
    parser.add_argument("--dk-min-games", type=int, default=6, help="Minimum games scheduled today to keep a DK Soccer/Tennis tab open (default: 6 = strictly > 5).")
    parser.add_argument("--circa-min-games", type=int, default=6, help="Minimum games scheduled today to keep a CIRCA Soccer/Tennis tab open (default: 6 = strictly > 5).")
    parser.add_argument(
        "--max-league-tabs",
        type=int,
        default=DEFAULT_MAX_LEAGUE_TABS,
        help=f"Maximum extra league tabs kept open beyond the 2 main DK/Circa tabs (default: {DEFAULT_MAX_LEAGUE_TABS}).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Inspect and parse DOM without modifying DB or leaving new tabs open.")
    parser.add_argument("--quiet", action="store_true", help="Suppress individual matchup printouts.")
    parser.add_argument("--force", action="store_true", help="Bypass overnight break and daily completion marker.")
    parser.add_argument("--check-marker", action="store_true", help="Skip if already executed today (used by run_all.py morning window).")
    parser.add_argument("--marker-file", type=str, default=MARKER_FILE_DEFAULT, help=f"Marker file path (default: {MARKER_FILE_DEFAULT}).")
    parser.add_argument(
        "--sections",
        type=str,
        default=None,
        help="Optional comma-separated section names to seed (e.g. 'main sports' or 'main sports,other leagues').",
    )
    args = parser.parse_args()

    allowed_sections = (
        [s.strip().lower() for s in args.sections.split(",") if s.strip()]
        if args.sections
        else None
    )

    sys.exit(
        bootstrap_tabs(
            host=args.host,
            port=args.port,
            mcp_url=args.mcp_url,
            output_dir=args.output_dir,
            sleep_min=args.sleep_min,
            sleep_max=args.sleep_max,
            dk_min_games=args.dk_min_games,
            circa_min_games=args.circa_min_games,
            max_league_tabs=max(0, args.max_league_tabs),
            dry_run=args.dry_run,
            quiet=args.quiet,
            force=args.force,
            check_marker=args.check_marker,
            marker_file=args.marker_file,
            allowed_sections=allowed_sections,
            rotate_vpn=bool(args.rotate_vpn and not args.no_vpn_rotate),
        )
    )


if __name__ == "__main__":
    main()
