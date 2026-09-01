import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from .analysis import create_snapshot
from .models import GameAnalysisSnapshot
from .slack_alerts import post_second_half_alert


REPO_DIR = Path(__file__).resolve().parents[2]
GEMINI_URL = "https://gemini.google.com/app"
ADVISORY_LOCK_ID = 864209731
DEFAULT_PROFILE_SPEC = (
    "Joe=127.0.0.1:9225:1,"
    "Joey=127.0.0.1:9223:1,"
    "Joseph=127.0.0.1:9224:2"
)
PENDING_RESPONSE_MARKERS = (
    "check back in a bit",
    "check back later",
    "generating your response",
    "responses with deep think can take some time",
)


@dataclass(frozen=True)
class GameCandidate:
    sports_data_id: int
    sport: str
    away_team: str
    home_team: str
    game_start: object
    away_score: object = None
    home_score: object = None
    dk_id: str = ""
    status: str = ""
    status_updated_at: object = None


@dataclass
class ActiveQuery:
    candidate: GameCandidate
    snapshot_id: object
    profile: object
    window_handle: str
    baseline_response_count: int
    submitted_monotonic: float
    next_poll_monotonic: float
    chat_url: str = ""


def load_environment():
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    for filename in (".env", ".env.local", "env.txt"):
        load_dotenv(REPO_DIR / filename, override=False)


def build_prompt(candidate, in_progress=False):
    state = "IN-PROGRESS LIVE" if in_progress else "HALFTIME"
    score = ""
    if candidate.away_score is not None and candidate.home_score is not None:
        score = (
            f" The current score is {candidate.away_team} {candidate.away_score}, "
            f"{candidate.home_team} {candidate.home_score}."
        )
    return (
        f"{candidate.away_team} vs {candidate.home_team}: handicap the 1H and predict the 2H. "
        f"This is a {state} analysis.{score} Analyze the play thus far using current first-half "
        "score, team and player statistics, injuries, pace, efficiency, weather when relevant, "
        "and the pregame market. Give a prioritized second-half spread, total, moneyline, and any "
        "strong player-prop angles. Clearly state the best 2H bet, a projected 2H score, a projected "
        "final score, and the main risks. Do not use Deep Research."
    )


def poll_interval_seconds(elapsed_seconds):
    if elapsed_seconds < 180:
        return 180 - elapsed_seconds
    if elapsed_seconds < 600:
        return 60
    if elapsed_seconds < 900:
        return 30
    return 60


def is_pending_response(analysis_text):
    normalized = re.sub(r"\s+", " ", analysis_text or "").strip().lower()
    return not normalized or any(marker in normalized for marker in PENDING_RESPONSE_MARKERS)


def fallback_summary(analysis_text, max_chars=1000):
    lines = [re.sub(r"\s+", " ", line).strip(" -*•\t") for line in analysis_text.splitlines()]
    useful = []
    terms = (
        "best", "2h", "second half", "spread", "moneyline", "total", "under", "over",
        "prediction", "projected", "lean", "prop", "risk",
    )
    for line in lines:
        if len(line) < 12 or not any(term in line.lower() for term in terms):
            continue
        rendered = f"• {line}"
        if rendered not in useful:
            useful.append(rendered)
        if len("\n".join(useful)) >= max_chars or len(useful) >= 5:
            break
    if not useful:
        compact = re.sub(r"\s+", " ", analysis_text).strip()
        return compact[:max_chars]
    return "\n".join(useful)[:max_chars]


def summarize_with_agy(analysis_text, matchup):
    agy = shutil.which("agy") or "/Users/joe/.local/bin/agy"
    if not os.path.isfile(agy):
        return fallback_summary(analysis_text)

    prompt = (
        f"Summarize this Gemini Deep Think halftime analysis for {matchup} into 2-5 concise "
        "Slack-ready bullets. Lead with the single best 2H bet, then the projected 2H/final "
        "score and one key risk. Preserve exact lines and odds when present. Do not invent a bet. "
        "Return only the bullets.\n\n" + analysis_text
    )
    try:
        result = subprocess.run(
            [
                agy,
                "--print",
                prompt,
                "--mode=plan",
                "--sandbox",
                "--effort=low",
                "--print-timeout=1m",
            ],
            cwd=REPO_DIR,
            capture_output=True,
            text=True,
            timeout=70,
        )
        summary = (result.stdout or "").strip()
        if result.returncode == 0 and summary:
            return summary[:1800]
    except Exception as exc:
        print(f"[2h-deep-think] agy summary fallback: {type(exc).__name__}: {exc}")
    return fallback_summary(analysis_text)


def merge_summary(existing, second_half):
    second_half = (second_half or "").strip()
    existing = (existing or "").strip()
    if not second_half:
        return existing
    section = f"2H Deep Think:\n{second_half}"
    if not existing:
        return section
    if "2H Deep Think:" in existing:
        return re.sub(r"\n*2H Deep Think:[\s\S]*$", f"\n\n{section}", existing).strip()
    return f"{existing}\n\n{section}"


def _dict_rows(cursor):
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def candidate_from_row(row):
    return GameCandidate(
        sports_data_id=row["id"],
        sport=(row.get("sport") or "").upper(),
        away_team=row.get("away_team") or "Away",
        home_team=row.get("home_team") or "Home",
        game_start=row.get("date"),
        away_score=row.get("away_score"),
        home_score=row.get("home_score"),
        dk_id=row.get("dk_id") or "",
        status=(row.get("status") or "").lower(),
        status_updated_at=row.get("status_updated_at"),
    )


def fetch_candidates(game_id=None, allow_in_progress=False):
    params = []
    if game_id is not None:
        where = "d.id = %s"
        params.append(game_id)
        if allow_in_progress:
            where += (
                " AND LOWER(COALESCE(d.status, '')) IN "
                "('inprogress', 'in_progress', 'live') AND d.is_final IS NOT TRUE"
            )
        else:
            where += " AND LOWER(COALESCE(d.status, '')) = 'halftime'"
    else:
        where = """
            UPPER(d.sport) IN ('NFL', 'NBA', 'CFB', 'NCAAF', 'NCAAFB')
            AND LOWER(COALESCE(d.status, '')) = 'halftime'
            AND d.date BETWEEN NOW() - INTERVAL '2 hours' AND NOW() + INTERVAL '5 minutes'
            AND d.is_final IS NOT TRUE
        """

    with connection.cursor() as cursor:
        cursor.execute(
            f"""
                SELECT d.id, d.sport, d.away_team, d.home_team, d.date,
                       d.away_score, d.home_score, d.dk_id, d.status, d.status_updated_at
                FROM sports.data d
                WHERE {where}
                  AND NOT EXISTS (
                      SELECT 1
                      FROM sports_gameanalysissnapshot s
                      WHERE s.sports_data_id = d.id
                        AND s.second_half_deep_think_text IS NOT NULL
                  )
                  AND NOT EXISTS (
                      SELECT 1
                      FROM sports_gameanalysissnapshot s
                      WHERE s.sports_data_id = d.id
                        AND s.second_half_deep_think_status = 'running'
                        AND s.second_half_deep_think_started_at > NOW() - INTERVAL '60 minutes'
                  )
                ORDER BY COALESCE(d.status_updated_at, d.modified_at), d.date, d.id
            """,
            params,
        )
        return [candidate_from_row(row) for row in _dict_rows(cursor)]


def fetch_current_game(sports_data_id):
    with connection.cursor() as cursor:
        cursor.execute(
            """
                SELECT id, sport, away_team, home_team, date, away_score, home_score,
                       dk_id, status, status_updated_at
                FROM sports.data WHERE id = %s
            """,
            [sports_data_id],
        )
        rows = _dict_rows(cursor)
    return rows[0] if rows else None


def claim_candidate(candidate, profile_label):
    stale_before = timezone.now() - timedelta(minutes=60)
    try:
        with transaction.atomic():
            designated = (
                GameAnalysisSnapshot.objects.select_for_update()
                .filter(
                    sports_data_id=candidate.sports_data_id,
                    second_half_deep_think_status__isnull=False,
                )
                .order_by("-created_at")
                .first()
            )
            if designated:
                if designated.second_half_deep_think_text:
                    return None
                if (
                    designated.second_half_deep_think_status
                    == GameAnalysisSnapshot.SECOND_HALF_STATUS_RUNNING
                    and designated.second_half_deep_think_started_at
                    and designated.second_half_deep_think_started_at > stale_before
                ):
                    return None
                snapshot = designated
            else:
                snapshot = (
                    GameAnalysisSnapshot.objects.select_for_update()
                    .filter(sports_data_id=candidate.sports_data_id)
                    .order_by("-created_at")
                    .first()
                )
                if snapshot is None:
                    snapshot = create_snapshot(candidate.sports_data_id, "spread", "pass")
                    snapshot.selection_text = (
                        f"{candidate.away_team} @ {candidate.home_team} - Second-half Deep Think"
                    )

            now = timezone.now()
            snapshot.second_half_deep_think_status = GameAnalysisSnapshot.SECOND_HALF_STATUS_RUNNING
            snapshot.second_half_deep_think_error = ""
            snapshot.second_half_deep_think_profile = profile_label
            snapshot.second_half_deep_think_started_at = now
            snapshot.second_half_deep_think_detected_at = candidate.status_updated_at or now
            snapshot.second_half_deep_think_completed_at = None
            snapshot.second_half_deep_think_chat_url = ""
            snapshot.second_half_deep_think_slack_ts = ""
            snapshot.second_half_deep_think_slack_skipped_at = None
            snapshot.save(
                update_fields=[
                    "selection_text",
                    "second_half_deep_think_status",
                    "second_half_deep_think_error",
                    "second_half_deep_think_profile",
                    "second_half_deep_think_started_at",
                    "second_half_deep_think_detected_at",
                    "second_half_deep_think_completed_at",
                    "second_half_deep_think_chat_url",
                    "second_half_deep_think_slack_ts",
                    "second_half_deep_think_slack_skipped_at",
                ]
            )
            return snapshot
    except IntegrityError:
        return None


def record_chat_url(snapshot_id, chat_url):
    if chat_url:
        GameAnalysisSnapshot.objects.filter(pk=snapshot_id).update(
            second_half_deep_think_chat_url=chat_url[:500]
        )


def record_failure(snapshot_id, error):
    GameAnalysisSnapshot.objects.filter(pk=snapshot_id).update(
        second_half_deep_think_status=GameAnalysisSnapshot.SECOND_HALF_STATUS_FAILED,
        second_half_deep_think_error=str(error)[:4000],
        second_half_deep_think_completed_at=timezone.now(),
    )


def record_completion(snapshot_id, analysis_text, chat_url):
    snapshot = GameAnalysisSnapshot.objects.get(pk=snapshot_id)
    game = snapshot.raw_data.get("game") or {}
    matchup = f"{game.get('away_team', 'Away')} @ {game.get('home_team', 'Home')}"
    fallback = fallback_summary(analysis_text)
    snapshot.second_half_deep_think_text = analysis_text
    snapshot.second_half_deep_think_status = GameAnalysisSnapshot.SECOND_HALF_STATUS_COMPLETE
    snapshot.second_half_deep_think_error = ""
    snapshot.second_half_deep_think_completed_at = timezone.now()
    snapshot.second_half_deep_think_chat_url = (chat_url or "")[:500]
    snapshot.ai_summary = merge_summary(snapshot.ai_summary, fallback)
    snapshot.save(
        update_fields=[
            "second_half_deep_think_text",
            "second_half_deep_think_status",
            "second_half_deep_think_error",
            "second_half_deep_think_completed_at",
            "second_half_deep_think_chat_url",
            "ai_summary",
        ]
    )
    summary = summarize_with_agy(analysis_text, matchup)
    if summary != fallback:
        snapshot.ai_summary = merge_summary(snapshot.ai_summary, summary)
        snapshot.save(update_fields=["ai_summary"])
    return snapshot


def _normalize_pair(left, right):
    if left is None or right is None:
        return left, right
    if timezone.is_aware(left) and timezone.is_naive(right):
        right = timezone.make_aware(right, left.tzinfo)
    elif timezone.is_naive(left) and timezone.is_aware(right):
        left = timezone.make_aware(left, right.tzinfo)
    return left, right


def slack_deadline_passed(snapshot, now=None):
    now = now or timezone.now()
    detected = snapshot.second_half_deep_think_detected_at or snapshot.second_half_deep_think_started_at
    detected, now = _normalize_pair(detected, now)
    return bool(detected and now > detected + timedelta(minutes=15))


def post_ready_slack(no_slack=False, sports_data_id=None):
    queryset = GameAnalysisSnapshot.objects.filter(
        second_half_deep_think_status=GameAnalysisSnapshot.SECOND_HALF_STATUS_COMPLETE,
        second_half_deep_think_text__isnull=False,
        second_half_deep_think_slack_ts="",
        second_half_deep_think_slack_skipped_at__isnull=True,
    )
    if sports_data_id is not None:
        queryset = queryset.filter(sports_data_id=sports_data_id)
    snapshots = list(queryset.order_by("second_half_deep_think_completed_at"))
    for snapshot in snapshots:
        if slack_deadline_passed(snapshot):
            snapshot.second_half_deep_think_slack_skipped_at = timezone.now()
            snapshot.save(update_fields=["second_half_deep_think_slack_skipped_at"])
            print(f"[2h-deep-think] Slack skipped for {snapshot.sports_data_id}: halftime is over 15m old.")
            continue
        if no_slack:
            snapshot.second_half_deep_think_slack_skipped_at = timezone.now()
            snapshot.save(update_fields=["second_half_deep_think_slack_skipped_at"])
            print(f"[2h-deep-think] Slack disabled for {snapshot.sports_data_id}; marked skipped.")
            continue
        game = fetch_current_game(snapshot.sports_data_id)
        if not game:
            continue
        try:
            ts = post_second_half_alert(snapshot, game)
            snapshot.second_half_deep_think_slack_ts = str(ts)
            snapshot.save(update_fields=["second_half_deep_think_slack_ts"])
            print(f"[2h-deep-think] Posted {snapshot.sports_data_id} to Slack at {ts}.")
        except Exception as exc:
            print(f"[2h-deep-think] Slack retry pending for {snapshot.sports_data_id}: {exc}")


def refresh_target_statuses(dry_run=False):
    from update_live_scores import update_live_scores

    now = timezone.localtime() if timezone.is_aware(timezone.now()) else timezone.now()
    dates = [now.date()]
    if now.hour < 4:
        dates.append(now.date() - timedelta(days=1))
    for target_date in dates:
        for sport in ("NFL", "NBA", "CFB"):
            try:
                update_live_scores(
                    sport=sport,
                    target_date=target_date,
                    dry_run=dry_run,
                    only_started=True,
                )
            except Exception as exc:
                print(f"[2h-deep-think] {sport} status refresh warning: {type(exc).__name__}: {exc}")


def parse_profile_spec(raw=None):
    raw = raw or os.environ.get("GEMINI_CHROME_PROFILES", DEFAULT_PROFILE_SPEC)
    profiles = []
    for item in raw.split(","):
        item = item.strip()
        match = re.fullmatch(r"([^=]+)=([^:]+):(\d+)(?::(\d+))?", item)
        if not match:
            raise ValueError(
                "GEMINI_CHROME_PROFILES entries must look like Joe=127.0.0.1:9225:1"
            )
        label, host, port, capacity = match.groups()
        profiles.append(
            ChromeProfile(label.strip(), host, int(port), int(capacity or 1))
        )
    return profiles


class ChromeProfile:
    def __init__(self, label, host, port, capacity=1):
        self.label = label
        self.host = host
        self.port = port
        self.capacity = max(1, capacity)
        self.driver = None
        self.active_handles = set()
        self.By = None
        self.Keys = None
        self.WebDriverWait = None

    @property
    def available(self):
        return self.driver is not None and len(self.active_handles) < self.capacity

    def connect(self):
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys
        from selenium.webdriver.support.ui import WebDriverWait

        options = Options()
        options.add_experimental_option("debuggerAddress", f"{self.host}:{self.port}")
        driver_path = os.environ.get("CHROMEDRIVER_PATH")
        if driver_path:
            self.driver = webdriver.Chrome(service=Service(driver_path), options=options)
        else:
            self.driver = webdriver.Chrome(options=options)
        self.By = By
        self.Keys = Keys
        self.WebDriverWait = WebDriverWait
        return self

    def _visible(self, elements):
        return [element for element in elements if element.is_displayed()]

    def _mode_button(self):
        buttons = self.driver.find_elements(
            self.By.CSS_SELECTOR, '[data-test-id="bard-mode-menu-button"]'
        )
        if not buttons:
            buttons = self.driver.find_elements(
                self.By.CSS_SELECTOR, 'button[aria-label^="Open mode picker"]'
            )
        visible = self._visible(buttons)
        return visible[0] if visible else None

    def _mode_menu_items(self):
        return self._visible(
            self.driver.find_elements(self.By.CSS_SELECTOR, '[role="menuitem"]')
        )

    def ensure_deep_think(self):
        button = self.WebDriverWait(self.driver, 45).until(lambda _driver: self._mode_button())
        current = f"{button.text} {button.get_attribute('aria-label') or ''}"
        if "Deep Think" not in current:
            button.click()
            menu_items = self.WebDriverWait(self.driver, 20).until(
                lambda _driver: self._mode_menu_items()
            )
            target = next(
                (
                    item
                    for item in menu_items
                    if "Deep Think" in (item.text or "")
                    and "Research" not in (item.text or "")
                ),
                None,
            )
            if target is None:
                pro = next(
                    (item for item in menu_items if "3.1 Pro" in (item.text or "")),
                    None,
                )
                if pro is None:
                    raise RuntimeError("Gemini 3.1 Pro option was not found in the mode picker.")
                pro.click()
                button = self.WebDriverWait(self.driver, 20).until(
                    lambda _driver: self._mode_button()
                )
                button.click()
                menu_items = self.WebDriverWait(self.driver, 20).until(
                    lambda _driver: self._mode_menu_items()
                )
                target = next(
                    (
                        item
                        for item in menu_items
                        if "Deep Think" in (item.text or "")
                        and "Research" not in (item.text or "")
                    ),
                    None,
                )
            if target is None:
                raise RuntimeError("Gemini Deep Think option was not found after selecting Pro.")
            target.click()
            button = self.WebDriverWait(self.driver, 20).until(lambda _driver: self._mode_button())
        verified = f"{button.text} {button.get_attribute('aria-label') or ''}"
        if "Deep Think" not in verified:
            raise RuntimeError(f"Gemini mode verification failed: {verified!r}")

    def disable_personal_intelligence(self):
        selectors = (
            'button[aria-label="Upload & tools"]',
            'button[aria-label="Add files"]',
        )
        tools_button = None
        for selector in selectors:
            visible = self._visible(self.driver.find_elements(self.By.CSS_SELECTOR, selector))
            if visible:
                tools_button = visible[0]
                break
        if tools_button is None:
            raise RuntimeError("Gemini Upload & tools button was not found.")
        tools_button.click()
        switch = self.WebDriverWait(self.driver, 15).until(
            lambda driver: next(
                iter(self._visible(driver.find_elements(
                    self.By.CSS_SELECTOR,
                    '[role="switch"][aria-label="Personal Intelligence"]',
                ))),
                None,
            )
        )
        if (switch.get_attribute("aria-checked") or "").lower() == "true":
            switch.click()
            switch = self.WebDriverWait(self.driver, 15).until(
                lambda driver: next(
                    iter(self._visible(driver.find_elements(
                        self.By.CSS_SELECTOR,
                        '[role="switch"][aria-label="Personal Intelligence"]',
                    ))),
                    None,
                )
            )
        if (switch.get_attribute("aria-checked") or "").lower() != "false":
            raise RuntimeError("Personal Intelligence could not be verified off.")
        self.driver.find_element(self.By.TAG_NAME, "body").send_keys(self.Keys.ESCAPE)

    def submit(self, prompt):
        self.driver.switch_to.new_window("tab")
        handle = self.driver.current_window_handle
        self.active_handles.add(handle)
        try:
            self.driver.get(GEMINI_URL)
            self.ensure_deep_think()
            self.disable_personal_intelligence()
            textbox = self.WebDriverWait(self.driver, 45).until(
                lambda driver: next(
                    iter(self._visible(driver.find_elements(
                        self.By.CSS_SELECTOR,
                        '[contenteditable="true"][aria-label="Enter a prompt for Gemini"]',
                    ))),
                    None,
                )
            )
            baseline = len(self.driver.find_elements(self.By.CSS_SELECTOR, "message-content"))
            textbox.click()
            modifier = self.Keys.COMMAND if sys.platform == "darwin" else self.Keys.CONTROL
            textbox.send_keys(modifier, "a")
            textbox.send_keys(self.Keys.DELETE)
            textbox.send_keys(prompt)
            textbox.send_keys(self.Keys.RETURN)
            self.WebDriverWait(self.driver, 30).until(
                lambda driver: driver.current_url != GEMINI_URL
                or bool(driver.find_elements(self.By.CSS_SELECTOR, "model-response"))
            )
            return handle, baseline, self.driver.current_url
        except Exception:
            self.release(handle)
            raise

    def _response_state(self):
        busy = False
        for selector in (
            'button[aria-label*="Stop"]',
            'button[aria-label*="stop"]',
            'mat-progress-spinner',
            '[role="progressbar"]',
        ):
            if self._visible(self.driver.find_elements(self.By.CSS_SELECTOR, selector)):
                busy = True
                break
        responses = self._visible(self.driver.find_elements(self.By.CSS_SELECTOR, "message-content"))
        text = ""
        if responses:
            text = (responses[-1].get_attribute("innerText") or responses[-1].text or "").strip()
        return busy, responses, text

    def poll(self, handle, baseline_response_count):
        self.driver.switch_to.window(handle)
        chat_url = self.driver.current_url
        busy, responses, text = self._response_state()
        if not busy and is_pending_response(text):
            self.driver.refresh()
            self.WebDriverWait(self.driver, 30).until(
                lambda driver: bool(driver.find_elements(self.By.CSS_SELECTOR, "model-response"))
                or bool(driver.find_elements(
                    self.By.CSS_SELECTOR,
                    '[contenteditable="true"][aria-label="Enter a prompt for Gemini"]',
                ))
            )
            busy, responses, text = self._response_state()
            chat_url = self.driver.current_url
        if len(responses) <= baseline_response_count or busy:
            return None, chat_url
        if len(text) < 80 or is_pending_response(text):
            return None, chat_url
        return text, chat_url

    def release(self, handle):
        try:
            self.driver.switch_to.window(handle)
            self.driver.close()
        except Exception:
            pass
        self.active_handles.discard(handle)

    def preflight(self):
        self.driver.switch_to.new_window("tab")
        handle = self.driver.current_window_handle
        try:
            self.driver.get(GEMINI_URL)
            self.ensure_deep_think()
            self.disable_personal_intelligence()
            return True
        finally:
            self.release(handle)


def connect_profiles(selected_label=None):
    connected = []
    for profile in parse_profile_spec():
        if selected_label and profile.label.lower() != selected_label.lower():
            continue
        try:
            profile.connect()
            connected.append(profile)
            print(
                f"[2h-deep-think] Connected Chrome profile {profile.label} "
                f"at {profile.host}:{profile.port} (capacity {profile.capacity})."
            )
        except Exception as exc:
            print(
                f"[2h-deep-think] Chrome profile {profile.label} unavailable at "
                f"{profile.host}:{profile.port}: {type(exc).__name__}: {exc}"
            )
    return connected


@contextmanager
def advisory_run_lock():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [ADVISORY_LOCK_ID])
        acquired = bool(cursor.fetchone()[0])
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [ADVISORY_LOCK_ID])


def preflight(selected_label=None):
    profiles = connect_profiles(selected_label)
    if not profiles:
        return 1
    failed = False
    for profile in profiles:
        try:
            profile.preflight()
            print(f"[2h-deep-think] {profile.label}: Deep Think ready; Personal Intelligence off.")
        except Exception as exc:
            failed = True
            print(f"[2h-deep-think] {profile.label}: preflight failed: {type(exc).__name__}: {exc}")
    return 1 if failed else 0


def run_once(
    *,
    dry_run=False,
    game_id=None,
    allow_in_progress=False,
    skip_status_refresh=False,
    no_slack=False,
    selected_profile=None,
):
    load_environment()
    with advisory_run_lock() as acquired:
        if not acquired:
            print("[2h-deep-think] Another worker owns the advisory lock; skipping this cron tick.")
            return 0

        if not skip_status_refresh:
            refresh_target_statuses(dry_run=dry_run)

        candidates = fetch_candidates(game_id=game_id, allow_in_progress=allow_in_progress)
        if dry_run:
            if not candidates:
                print("[2h-deep-think] No eligible games.")
            for candidate in candidates:
                print(
                    f"[2h-deep-think] Would submit {candidate.sports_data_id}: "
                    f"{build_prompt(candidate, in_progress=allow_in_progress)}"
                )
            return 0

        post_ready_slack(no_slack=no_slack, sports_data_id=game_id)
        if not candidates:
            print("[2h-deep-think] No eligible halftime games.")
            return 0

        profiles = connect_profiles(selected_profile)
        if not profiles:
            print("[2h-deep-think] No Chrome debugging profile is available; games remain unclaimed.")
            return 1

        active = []
        attempted_ids = set()
        next_scan = time.monotonic() + 60
        max_wait = int(os.environ.get("GEMINI_DEEP_THINK_MAX_WAIT_MINUTES", "45")) * 60

        while True:
            for profile in profiles:
                while profile.available:
                    candidate = next(
                        (item for item in candidates if item.sports_data_id not in attempted_ids),
                        None,
                    )
                    if candidate is None:
                        break
                    attempted_ids.add(candidate.sports_data_id)
                    snapshot = claim_candidate(candidate, profile.label)
                    if snapshot is None:
                        continue
                    prompt = build_prompt(candidate, in_progress=allow_in_progress)
                    try:
                        handle, baseline, chat_url = profile.submit(prompt)
                        submitted = time.monotonic()
                        record_chat_url(snapshot.pk, chat_url)
                        active.append(
                            ActiveQuery(
                                candidate=candidate,
                                snapshot_id=snapshot.pk,
                                profile=profile,
                                window_handle=handle,
                                baseline_response_count=baseline,
                                submitted_monotonic=submitted,
                                next_poll_monotonic=submitted + 180,
                                chat_url=chat_url,
                            )
                        )
                        print(
                            f"[2h-deep-think] Submitted {candidate.away_team} @ "
                            f"{candidate.home_team} in {profile.label}."
                        )
                    except Exception as exc:
                        record_failure(snapshot.pk, f"Submit failed: {type(exc).__name__}: {exc}")
                        print(f"[2h-deep-think] Submit failed for {candidate.sports_data_id}: {exc}")

            if not active:
                remaining = [c for c in candidates if c.sports_data_id not in attempted_ids]
                if not remaining:
                    post_ready_slack(no_slack=no_slack, sports_data_id=game_id)
                    return 0

            now_mono = time.monotonic()
            if now_mono >= next_scan:
                if not skip_status_refresh:
                    refresh_target_statuses(dry_run=False)
                discovered = fetch_candidates(game_id=game_id, allow_in_progress=allow_in_progress)
                known = {candidate.sports_data_id for candidate in candidates}
                candidates.extend(item for item in discovered if item.sports_data_id not in known)
                next_scan = now_mono + 60

            for query in list(active):
                now_mono = time.monotonic()
                if now_mono < query.next_poll_monotonic:
                    continue
                elapsed = now_mono - query.submitted_monotonic
                try:
                    response, chat_url = query.profile.poll(
                        query.window_handle,
                        query.baseline_response_count,
                    )
                    query.chat_url = chat_url or query.chat_url
                    record_chat_url(query.snapshot_id, query.chat_url)
                    if response:
                        query.profile.release(query.window_handle)
                        active.remove(query)
                        record_completion(query.snapshot_id, response, query.chat_url)
                        print(
                            f"[2h-deep-think] Completed {query.candidate.sports_data_id} "
                            f"after {elapsed / 60:.1f}m."
                        )
                        post_ready_slack(no_slack=no_slack, sports_data_id=game_id)
                        continue
                    if elapsed >= max_wait:
                        raise TimeoutError(f"Deep Think exceeded {max_wait // 60} minutes")
                    query.next_poll_monotonic = now_mono + poll_interval_seconds(elapsed)
                except Exception as exc:
                    query.profile.release(query.window_handle)
                    active.remove(query)
                    record_failure(
                        query.snapshot_id,
                        f"Polling failed: {type(exc).__name__}: {exc}",
                    )
                    print(f"[2h-deep-think] Polling failed for {query.candidate.sports_data_id}: {exc}")

            time.sleep(2)
