#!/usr/bin/env python3
"""
vsin_captcha_guard.py

Immediate CAPTCHA / anti-bot tripwire for all VSiN browser and AJAX scrapers.
Rules enforced:
1. Never click, solve, wait out, or bypass any CAPTCHA or human verification gate.
2. As SOON as a CAPTCHA / Cloudflare challenge appears on any VSiN page or XHR:
   - Record a global tripwire file (/tmp/betsy_vsin_captcha_tripwire.json).
   - Immediately stop visiting/reloading any more VSiN pages across all scripts.
   - Send a Slack alert so the user can SSH/VNC in and click the button manually.
3. Passively inspect already-open Chrome tabs (without reloading or navigating)
   to auto-clear the tripwire once the user has completed the challenge in VNC.
"""

import argparse
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
TRIPWIRE_FILE = Path(os.environ.get("VSIN_CAPTCHA_TRIPWIRE_FILE", "/tmp/betsy_vsin_captcha_tripwire.json"))
VSIN_RATE_LIMIT_LOCK_FILE = Path(tempfile.gettempdir()) / "betsy_vsin_rate_limit.lock"
VSIN_LAST_CALL_TS_FILE = Path(tempfile.gettempdir()) / "betsy_vsin_last_call.ts"
DEFAULT_VSIN_MIN_INTERVAL = 10.0
ALERT_COOLDOWN_SECONDS = 3600  # Re-alert at most once per hour while tripped
REPO_DIR = Path(__file__).resolve().parent


def enforce_vsin_rate_limit(
    min_interval: float = DEFAULT_VSIN_MIN_INTERVAL,
    caller: str = "",
    ts_file: Path = VSIN_LAST_CALL_TS_FILE,
) -> float:
    """
    System-wide VSiN rate limiter (modeled after pikkit_lock.enforce_pikkit_rate_limit).
    Guarantees at least `min_interval` seconds (minimum 10.0s floor) between any two
    VSiN page loads, tab refreshes, splits_history.php XHRs, or HTTP requests across
    all scripts and processes using an exclusive flock on VSIN_RATE_LIMIT_LOCK_FILE.
    Returns the number of seconds slept.
    """
    min_interval = max(float(min_interval or 0), DEFAULT_VSIN_MIN_INTERVAL)
    if min_interval <= 0:
        return 0.0

    slept = 0.0
    lock_fd = None
    try:
        lock_fd = open(VSIN_RATE_LIMIT_LOCK_FILE, "a+", encoding="utf-8")
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)

        now = time.time()
        last_ts = 0.0
        try:
            if ts_file.exists():
                raw = ts_file.read_text(encoding="utf-8").strip()
                if raw:
                    last_ts = float(raw)
        except Exception:
            last_ts = 0.0

        if last_ts > 0:
            elapsed = now - last_ts
            if 0 <= elapsed < min_interval:
                wait_s = min_interval - elapsed
                suffix = f" ({caller})" if caller else ""
                print(
                    f"  ⏳ [VSiN Rate Limit] Pausing {wait_s:.2f}s before VSiN fetch{suffix} "
                    f"(min_interval={min_interval:.1f}s)...",
                    flush=True,
                )
                time.sleep(wait_s)
                slept = wait_s

        try:
            ts_file.write_text(f"{time.time():.6f}", encoding="utf-8")
        except Exception:
            pass
    except Exception:
        pass
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                lock_fd.close()
            except Exception:
                pass

    return slept


class VsinCaptchaDetectedError(RuntimeError):
    """Raised to immediately abort multi-tab or multi-link VSiN scraping when a CAPTCHA appears."""


_TITLE_MARKERS = (
    "just a moment",
    "attention required",
    "security check",
    "verify you are human",
    "human verification",
    "bot verification",
    "one more step",
    "access denied",
    "ddos-guard",
)

_STRONG_HTML_MARKERS = (
    "cf-turnstile",
    "challenges.cloudflare.com/turnstile",
    "cdn-cgi/challenge-platform",
    "_cf_chl_opt",
    "cf-chl-widget",
    "verify you are human",
    "verifying you are human",
    "complete the security check",
    "please stand by, while we are checking your browser",
    "checking if the site connection is secure",
    "sorry, you have been blocked",
    "you are being rate limited",
    "error 1015",
)

_VALID_VSIN_CONTENT_MARKERS = (
    "sp-table-wrap",
    "sp-table",
    "sp-hist-table",
    "sp-league-picker",
    "vsinexpertid=",
    "td-main-content-wrap",
)


def _post_slack_alert(message: str, channel: str = "betsy-knn") -> None:
    post_slack_py = REPO_DIR / "post_slack.py"
    if not post_slack_py.is_file():
        return
    try:
        subprocess.run(
            [sys.executable, str(post_slack_py), message, channel],
            cwd=str(REPO_DIR),
            timeout=20,
            check=False,
        )
    except Exception as exc:
        print(f"[vsin_captcha_guard] Warning: Failed sending Slack alert: {exc}", file=sys.stderr)


def is_vsin_captcha_html(html: str, title: str = "", url: str = "") -> tuple[bool, str]:
    """
    Inspect HTML and title from a VSiN page or AJAX response.
    Returns (is_captcha, reason).
    """
    title_l = (title or "").strip().lower()
    html_l = (html or "").lower()

    for tm in _TITLE_MARKERS:
        if tm in title_l:
            return True, f"Page title matched challenge marker {tm!r} (title={title!r})"

    has_valid_vsin_content = any(m in html_l for m in _VALID_VSIN_CONTENT_MARKERS)

    # Check for visible/active Turnstile or CAPTCHA widget overlay even if page shell loaded
    if re.search(
        r'(<iframe[^>]+(?:challenges\.cloudflare\.com|turnstile|recaptcha|hcaptcha)|'
        r'class=["\'][^"\']*cf-turnstile|'
        r'id=["\']cf-chl-widget|'
        r'verify you are human|'
        r'verifying you are human)',
        html_l,
    ):
        # Note: Only flag if actual turnstile/challenge widget or prompt is in the DOM
        if not has_valid_vsin_content or "cf-chl-widget" in html_l or "verify you are human" in html_l or "challenges.cloudflare.com/turnstile" in html_l:
            return True, "CAPTCHA / Cloudflare Turnstile challenge widget detected in DOM"

    if not has_valid_vsin_content:
        for hm in _STRONG_HTML_MARKERS:
            if hm in html_l:
                return True, f"HTML matched challenge marker {hm!r} without valid VSiN content"

    return False, ""


def get_tripwire_state() -> dict | None:
    if not TRIPWIRE_FILE.is_file():
        return None
    try:
        return json.loads(TRIPWIRE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"tripped": True, "reason": "unreadable tripwire file"}


def trip_vsin_captcha_guard(caller: str, url: str = "", reason: str = "", title: str = "") -> dict:
    """
    Immediately activate the global VSiN CAPTCHA tripwire and notify Slack
    (deduplicated so we alert once per incident).
    """
    now_ts = time.time()
    now_iso = datetime.now(EASTERN).isoformat()
    prev = get_tripwire_state() or {}
    last_alert_ts = float(prev.get("last_alert_ts") or 0.0)
    should_alert = (not prev.get("tripped")) or ((now_ts - last_alert_ts) >= ALERT_COOLDOWN_SECONDS)

    state = {
        "tripped": True,
        "detected_at": prev.get("detected_at") or now_iso,
        "updated_at": now_iso,
        "caller": caller,
        "url": url,
        "title": title,
        "reason": reason or "CAPTCHA / human verification challenge detected",
        "last_alert_ts": now_ts if should_alert else last_alert_ts,
    }
    try:
        TRIPWIRE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception as exc:
        print(f"[vsin_captcha_guard] Warning writing {TRIPWIRE_FILE}: {exc}", file=sys.stderr)

    print(
        f"\n🛑 [VSiN CAPTCHA Guard] TRIPPED by {caller} on {url or 'VSiN'} — {state['reason']}\n"
        f"   Stopping all VSiN page visits immediately to avoid IP ban!",
        flush=True,
    )

    if should_alert:
        slack_msg = (
            f"🚨 *VSIN CAPTCHA DETECTED — ALL VSIN SCRAPING PAUSED IMMEDIATELY* 🚨\n"
            f"*Script:* `{caller}`\n"
            f"*URL:* `{url or 'https://data.vsin.com/betting-splits/'}`\n"
            f"*Reason:* {state['reason']}\n"
            f"*Action Required:* All VSiN page loads are halted immediately so our IP does not get banned. "
            f"Please SSH/VNC into `betsy` and click the CAPTCHA checkbox in Chrome. "
            f"Betsy will automatically detect once the tab is cleared and resume."
        )
        _post_slack_alert(slack_msg, channel="betsy-knn")

    return state


def clear_vsin_captcha_guard(reason: str = "Manual or VNC resolution detected", notify_slack: bool = True) -> bool:
    """Clear the tripwire file and optionally post a recovery message to Slack."""
    was_tripped = TRIPWIRE_FILE.is_file()
    if was_tripped:
        try:
            TRIPWIRE_FILE.unlink()
        except Exception as exc:
            print(f"[vsin_captcha_guard] Warning removing {TRIPWIRE_FILE}: {exc}", file=sys.stderr)
            return False
        print(f"✅ [VSiN CAPTCHA Guard] Cleared ({reason}). Resuming normal VSiN operations.", flush=True)
        if notify_slack:
            _post_slack_alert(
                f"✅ *VSIN CAPTCHA CLEARED*\n*Details:* {reason}\n*Status:* Resuming normal VSiN scraping.",
                channel="betsy-knn",
            )
    return was_tripped


def check_driver_for_vsin_captcha(driver, caller: str, context_url: str = "") -> bool:
    """
    Passively read the current tab's title and DOM from Selenium WebDriver
    (without navigating or clicking) and trip the guard if a CAPTCHA is present.
    """
    try:
        curr_url = getattr(driver, "current_url", "") or context_url
        title = getattr(driver, "title", "") or ""
        html = getattr(driver, "page_source", "") or ""
    except Exception:
        return False

    if "vsin.com" not in curr_url.lower() and "vsin.com" not in context_url.lower():
        return False

    is_cap, reason = is_vsin_captcha_html(html, title=title, url=curr_url)
    if is_cap:
        trip_vsin_captcha_guard(caller=caller, url=curr_url, reason=reason, title=title)
        return True
    return False


def inspect_open_vsin_tabs_passively(driver, caller: str) -> bool:
    """
    Passively inspect all currently open VSiN tabs in Chrome WITHOUT reloading or navigating.
    - If ANY open VSiN tab currently shows a CAPTCHA: trips/keeps the guard active and returns True.
    - If NO open VSiN tab shows a CAPTCHA AND at least one open VSiN tab shows valid VSiN tables
       while the tripwire was previously set: auto-clears the tripwire and returns False!
    """
    try:
        handles = list(driver.window_handles)
    except Exception:
        return is_vsin_captcha_tripped(probe_chrome=False)

    found_valid_vsin_tab = False
    for handle in handles:
        try:
            driver.switch_to.window(handle)
            url = driver.current_url or ""
            if "vsin.com" not in url.lower():
                continue
            title = driver.title or ""
            html = driver.page_source or ""
        except Exception:
            continue

        is_cap, reason = is_vsin_captcha_html(html, title=title, url=url)
        if is_cap:
            trip_vsin_captcha_guard(caller=caller, url=url, reason=reason, title=title)
            return True

        html_l = html.lower()
        if any(m in html_l for m in _VALID_VSIN_CONTENT_MARKERS):
            found_valid_vsin_tab = True

    if TRIPWIRE_FILE.is_file() and found_valid_vsin_tab:
        clear_vsin_captcha_guard(
            reason=f"Verified open VSiN tab in Chrome has clean content via {caller} (CAPTCHA solved in VNC)",
            notify_slack=True,
        )
        return False

    return TRIPWIRE_FILE.is_file()


def is_vsin_captcha_tripped(probe_chrome: bool = False, host: str = "127.0.0.1", port: int = 9222, caller: str = "") -> bool:
    """
    Return True if the VSiN CAPTCHA tripwire is active.
    When probe_chrome=True, passively checks Chrome's CDP /json endpoint
    (without navigating, reloading, or detaching WebDriver) to:
      1) Trip the guard if any open vsin.com tab has a challenge title.
      2) Auto-clear the guard if all open vsin.com tabs now have clean VSiN titles.
    """
    state = get_tripwire_state()

    if probe_chrome:
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/json", timeout=3) as resp:
                tabs = json.loads(resp.read().decode("utf-8"))
            vsin_tabs = [
                t for t in tabs
                if t.get("type") == "page" and "vsin.com" in str(t.get("url") or "").lower()
            ]
            for t in vsin_tabs:
                t_title = str(t.get("title") or "")
                t_url = str(t.get("url") or "")
                t_title_l = t_title.lower()
                for tm in _TITLE_MARKERS:
                    if tm in t_title_l:
                        trip_vsin_captcha_guard(
                            caller=caller or "vsin_captcha_guard",
                            url=t_url,
                            reason=f"Open Chrome tab title matched challenge marker {tm!r} (title={t_title!r})",
                            title=t_title,
                        )
                        return True

            if state and vsin_tabs and all(
                "vsin" in str(t.get("title") or "").lower()
                and not any(tm in str(t.get("title") or "").lower() for tm in _TITLE_MARKERS)
                for t in vsin_tabs
            ):
                clear_vsin_captcha_guard(
                    reason=f"All {len(vsin_tabs)} open VSiN tab(s) in Chrome now show clean VSiN titles (verified via {caller or 'cdp_json'})",
                    notify_slack=True,
                )
                return False
        except Exception:
            pass

    return bool(state)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect or clear the VSiN CAPTCHA tripwire.")
    parser.add_argument("--status", action="store_true", help="Show current tripwire status.")
    parser.add_argument("--clear", action="store_true", help="Manually clear the VSiN CAPTCHA tripwire.")
    parser.add_argument("--probe-chrome", action="store_true", help="Passively inspect open Chrome 9222 tabs.")
    args = parser.parse_args()

    if args.clear:
        clear_vsin_captcha_guard(reason="Manually cleared via CLI (--clear)", notify_slack=True)
        return 0

    tripped = is_vsin_captcha_tripped(probe_chrome=args.probe_chrome, caller="vsin_captcha_guard_cli")
    state = get_tripwire_state()
    if tripped and state:
        print(f"🛑 VSiN CAPTCHA Tripwire is ACTIVE:\n{json.dumps(state, indent=2)}")
        return 1
    print("✅ VSiN CAPTCHA Tripwire is CLEAR.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
