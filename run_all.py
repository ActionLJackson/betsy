#!/usr/bin/env python3
"""
run_all.py

Runs major monitor scripts concurrently in parallel and redirects output to separate log files.

If executed during the morning seeding window (between 7:00 AM and 7:15 AM EST/EDT) or with --force-morning,
runs the morning data seeding startup scripts in parallel first:
1. bootstrap_dk_circa_tabs.py (refreshes main DK/Circa tabs, closes stale tabs without games today,
   checks DK & Circa view=all Other Leagues/Soccer/Tennis, imports games, and keeps tabs open with >=5 / >5 games today)
2. pikkit_get_today.py
Also performs morning housekeeping:
- pikkit_backfill_search.py
- archive_unlinked_tennis.py
- archive_splits.py (archives stale todays_splits & aged pikkit_splits into tar.gz)
- update_live_scores.py --yesterday (morning finalization & grading)

Then continues running targeted update tasks in parallel:
1. update_game_start_times.py
2. update_dk_circa_browser.py --within-minutes 90
3. pikkit_refresh_event.py --all-open --within-minutes 90 (async background)
4. get_rxforum.py (async background, respects 2:00 AM - 7:00 AM EST quiet hours)
5. monitor_sbd_all.py --within-minutes 1000
6. update_sicscore_gametime.py
7. update_live_scores.py --only-started
8. monitor_jd.py

Finally runs check_starting_soon_alerts.py at the end.
"""

import argparse
import datetime
import os
import signal
import sys
import subprocess
import time
from zoneinfo import ZoneInfo

from pikkit_lock import is_pikkit_busy
from pikkit_probe_event_range import load_dotenv
from venv_python import ensure_venv_env, resolve_venv_python
from vsin_captcha_guard import is_vsin_captcha_tripped, read_vsin_paused_flag


def is_vsin_paused():
    if read_vsin_paused_flag(extra_env_keys=("VSIN_SPLITS_PAUSED", "SKIP_DK_CIRCA_SCRAPING")):
        return True
    if is_vsin_captcha_tripped(probe_chrome=True, caller="run_all.py"):
        return True
    return False


def is_morning_seeding_window():
    """Checks if current US/Eastern time is between 7:00 AM and 7:15 AM EST/EDT."""
    try:
        now_est = datetime.datetime.now(ZoneInfo("America/New_York"))
        return now_est.hour == 7 and 0 <= now_est.minute <= 15
    except Exception as e:
        print(f"Warning: Failed to evaluate Eastern time window: {e}")
        return False


def was_delegated_feed_updated_recently(source_key: str, max_age_sec: int) -> bool:
    """
    Returns True if `source_key` in `sports.source_feed_status` was updated within `max_age_sec`.
    Always returns False in standalone mode so all morning seeding/backfills run locally.
    """
    from venv_python import is_standalone_mode
    if is_standalone_mode():
        return False
    try:
        import psycopg2
        dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
        with psycopg2.connect(dsn, connect_timeout=4) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT EXTRACT(EPOCH FROM (NOW() - last_updated_at))
                    FROM sports.source_feed_status
                    WHERE source_key = %s
                    """,
                    (source_key,),
                )
                row = cur.fetchone()
                if row and row[0] is not None and float(row[0]) <= float(max_age_sec):
                    return True
    except Exception:
        pass
    return False


def check_unlinked_upcoming_games(upcoming_hours: float = 4.0) -> int:
    """Checks sports.data for unfinalized major sports games in the next N hours lacking pk_id and not previously missed."""
    try:
        from pikkit_refresh_event import DB_DSN
        import psycopg2
        with psycopg2.connect(os.environ.get("SPORTS_DB_DSN", DB_DSN)) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS sports.pikkit_search_misses (
                        game_id INTEGER PRIMARY KEY,
                        sport VARCHAR(32),
                        away_team VARCHAR(128),
                        home_team VARCHAR(128),
                        attempted_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
                    );
                    SELECT count(*) FROM sports.data d
                    WHERE (d.pk_id IS NULL OR d.pk_id = '')
                      AND (d.is_final IS NOT TRUE)
                      AND UPPER(d.sport) IN ('CFB', 'NFL', 'MLB', 'NHL', 'NBA', 'WNBA', 'CBB', 'NCAAB')
                      AND d.date >= (NOW() - INTERVAL '15 minutes')
                      AND d.date <= (NOW() + (%s || ' hours')::interval)
                      AND NOT EXISTS (
                          SELECT 1 FROM sports.pikkit_search_misses m WHERE m.game_id = d.id
                      )
                """, (float(upcoming_hours),))
                res = cur.fetchone()
                return res[0] if res else 0
    except Exception:
        return 0


_TASK_LOG_TO_FEED_KEYS = {
    "bootstrap_dk_circa_tabs.log": ("dk", "circa"),
    "update_dk_circa_browser.log": ("dk", "circa"),
    "update_covers.log": ("covers",),
    "monitor_sbd_all.log": ("sbd",),
    "update_playerprops_splits.log": ("pp",),
    "update_action_network.log": ("action",),
    "pikkit_get_today.log": ("pk",),
}


def _record_source_feed_heartbeat(log_name: str, repo_dir: str) -> None:
    keys = _TASK_LOG_TO_FEED_KEYS.get(log_name)
    if not keys:
        return
    try:
        log_path = os.path.join(repo_dir, log_name)
        tail_txt = ""
        if os.path.isfile(log_path):
            tail_txt = open(log_path, "r", encoding="utf-8", errors="ignore").read()[-2500:].lower()
            if any(marker in tail_txt for marker in (
                "taking a break",
                "is paused",
                "vsin pause",
                "another pikkit task is currently active",
                "captcha tripwire",
                "active captcha challenge",
                "attention required",
                "aborting before any tab refresh",
            )):
                return
        if log_name == "update_dk_circa_browser.log":
            import re
            m = re.search(
                r"dk new games inserted:\s*(\d+)\s*\|\s*dk games updated:\s*(\d+)\s*\|\s*circa games updated:\s*(\d+)",
                tail_txt,
            )
            if not m:
                return
            dk_ins, dk_upd, circa_upd = int(m.group(1)), int(m.group(2)), int(m.group(3))
            filtered = []
            if dk_ins > 0 or dk_upd > 0:
                filtered.append("dk")
            if circa_upd > 0:
                filtered.append("circa")
            keys = tuple(filtered)
            if not keys:
                return
        import psycopg2
        dsn = os.environ.get("SPORTS_DB_DSN", "dbname='sports' user='postgres' host='localhost' port='5432'")
        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE SCHEMA IF NOT EXISTS sports;
                CREATE TABLE IF NOT EXISTS sports.source_feed_status (
                    source_key TEXT PRIMARY KEY,
                    last_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    note TEXT
                );
                """
            )
            for k in keys:
                cur.execute(
                    """
                    INSERT INTO sports.source_feed_status (source_key, last_updated_at)
                    VALUES (%s, NOW())
                    ON CONFLICT (source_key) DO UPDATE SET last_updated_at = NOW();
                    """,
                    (k,),
                )
        conn.close()
    except Exception as exc:
        print(f"⚠️ [run_all] Warning recording source_feed_status heartbeat for {log_name}: {exc}")


def run_tasks_in_parallel(tasks, repo_dir, env, default_timeout=240):
    processes = []
    print("Starting tasks in parallel asynchronously:")
    for task in tasks:
        log_path = os.path.join(repo_dir, task["log"])
        timeout_sec = float(task.get("timeout", default_timeout))
        print(f" - {task['name']} (timeout={int(timeout_sec)}s): {' '.join(task['cmd'])} -> Logging to {task['log']}")
        try:
            f = open(log_path, "w", encoding="utf-8")
            proc = subprocess.Popen(
                task["cmd"],
                stdout=f,
                stderr=subprocess.STDOUT,
                cwd=repo_dir,
                env=env,
            )
            processes.append((task, proc, f, time.monotonic(), timeout_sec))
        except Exception as e:
            print(f"Failed to start {task['name']}: {e}")

    active_processes = list(processes)
    while active_processes:
        now_m = time.monotonic()
        for item in list(active_processes):
            task, proc, f, started_m, timeout_sec = item
            retcode = proc.poll()
            if retcode is not None:
                print(f"Finished: {task['name']} (Exit Code: {retcode}, {now_m - started_m:.1f}s)")
                try:
                    f.close()
                except Exception:
                    pass
                if retcode == 0:
                    _record_source_feed_heartbeat(task.get("log", ""), repo_dir)
                active_processes.remove(item)
            elif (now_m - started_m) > timeout_sec:
                print(f"⚠️ Timed out: {task['name']} exceeded {int(timeout_sec)}s — terminating so alerts run on time.")
                try:
                    proc.kill()
                    proc.wait(timeout=3)
                except Exception:
                    pass
                try:
                    f.write(f"\n[run_all] Terminated after exceeding {int(timeout_sec)}s timeout.\n")
                    f.close()
                except Exception:
                    pass
                active_processes.remove(item)
        time.sleep(0.5)

    print("Parallel task execution complete.")


def start_background_task(task, repo_dir, env, slug=None, max_age_sec=780):
    if slug:
        pid_file = f"/tmp/betsy_bg_{slug}.pid"
        if os.path.isfile(pid_file):
            try:
                raw = open(pid_file, "r", encoding="utf-8").read().strip().split(":")
                old_pid = int(raw[0])
                old_ts = float(raw[1]) if len(raw) > 1 else os.path.getmtime(pid_file)
                os.kill(old_pid, 0)
                age = time.time() - old_ts
                if age < max_age_sec:
                    print(f" - [Async Background] {task['name']} already running (PID {old_pid}, age {age:.0f}s < {max_age_sec}s). Skipping duplicate spawn.")
                    return None
                else:
                    print(f" - [Async Background] Killing stale {task['name']} process group (PID/PGID {old_pid}, age {age:.0f}s >= {max_age_sec}s)...")
                    try:
                        os.killpg(old_pid, signal.SIGTERM)
                        time.sleep(1.5)
                    except Exception:
                        pass
                    try:
                        os.killpg(old_pid, signal.SIGKILL)
                    except Exception:
                        try:
                            os.kill(old_pid, signal.SIGKILL)
                        except Exception:
                            pass
            except (ValueError, ProcessLookupError, OSError):
                pass

    log_path = os.path.join(repo_dir, task["log"])
    print(f" - [Async Background] {task['name']}: {' '.join(task['cmd'])} -> Logging to {task['log']}")
    try:
        f = open(log_path, "w", encoding="utf-8")
        proc = subprocess.Popen(
            task["cmd"],
            stdout=f,
            stderr=subprocess.STDOUT,
            cwd=repo_dir,
            env=env,
            start_new_session=True,
        )
        if slug:
            try:
                with open(f"/tmp/betsy_bg_{slug}.pid", "w", encoding="utf-8") as pf:
                    pf.write(f"{proc.pid}:{time.time()}")
            except Exception:
                pass
        return {"task": task, "proc": proc, "file": f}
    except Exception as e:
        print(f"Failed to start background task {task['name']}: {e}")
        return None


def run_cycle(repo_dir, env, force_morning=False, dry_run=False, bg_state=None, wait_for_bg=False, enable_vsin=False, enable_sharpapi=False, skip_browser_splits=False, no_browser_reload=False, skip_jd=False, skip_backfill=False, skip_rxforum=False):
    in_morning_window = is_morning_seeding_window()
    vsin_paused = is_vsin_paused()
    dk_circa_skipped = bool(skip_browser_splits or vsin_paused)
    just_bootstrapped_dk_circa = False

    if in_morning_window or force_morning:
        lightsail_bootstrapped = (not force_morning) and was_delegated_feed_updated_recently("morning_bootstrap_lightsail", 7200)
        lightsail_backfilled = (not force_morning) and was_delegated_feed_updated_recently("lightsail_overnight_backfill", 21600)

        if lightsail_bootstrapped:
            print("\n🌅 Morning Seeding Window Detected (7:00 AM - 7:15 AM EST). Lightsail (julian) already completed morning bootstrap; running lightweight daytime handoff...")
        else:
            print("\n🌅 Morning Seeding Window Detected (7:00 AM - 7:15 AM EST). Running Covers.com primary game seeding first...")
            covers_script = os.path.join(repo_dir, "update_covers.py")
            if os.path.isfile(covers_script):
                covers_log = os.path.join(repo_dir, "update_covers.log")
                covers_cmd = [sys.executable, "-u", covers_script, "--days", "6"]
                if dry_run:
                    covers_cmd.append("--dry-run")
                try:
                    with open(covers_log, "a", encoding="utf-8") as cf:
                        subprocess.run(
                            covers_cmd,
                            stdout=cf,
                            stderr=subprocess.STDOUT,
                            cwd=repo_dir,
                            env=env,
                            check=False,
                            timeout=180,
                        )
                    print(f"✅ Covers.com 7:00 AM primary seeding & consensus sync finished (logged to {os.path.basename(covers_log)}).")
                except Exception as cov_exc:
                    print(f"⚠️ Warning running Covers.com 7:00 AM seeding: {cov_exc}")

            action_script = os.path.join(repo_dir, "update_action_network.py")
            if os.path.isfile(action_script):
                action_log = os.path.join(repo_dir, "update_action_network.log")
                action_cmd = [sys.executable, "-u", action_script, "--days", "4"]
                if dry_run:
                    action_cmd.append("--dry-run")
                try:
                    with open(action_log, "a", encoding="utf-8") as af:
                        subprocess.run(
                            action_cmd,
                            stdout=af,
                            stderr=subprocess.STDOUT,
                            cwd=repo_dir,
                            env=env,
                            check=False,
                            timeout=180,
                        )
                    print(f"✅ Action Network 7:00 AM Soccer/Tennis/UFC seeding & T-0 splits sync finished (logged to {os.path.basename(action_log)}).")
                except Exception as act_exc:
                    print(f"⚠️ Warning running Action Network 7:00 AM seeding: {act_exc}")

        playwright_linux_script = os.path.join(repo_dir, "playwright_linux.sh")
        if sys.platform != "darwin" and os.path.isfile(playwright_linux_script) and not dry_run:
            try:
                print("🚀 [7:00 AM Startup] Ensuring Betsy local Playwright MCP server is running on port 8933 (with julian)...")
                subprocess.run(["bash", playwright_linux_script, "--daemon"], cwd=repo_dir, env=env, timeout=30, check=False)
            except Exception as pw_exc:
                print(f"⚠️ Warning starting playwright_linux.sh on port 8933: {pw_exc}")
        startup_tasks = []
        if not skip_browser_splits and not lightsail_bootstrapped:
            if vsin_paused:
                print("⏸️ [VSiN Pause / CAPTCHA Guard] DraftKings & Circa Browser Tab Bootstrap & Seeding is PAUSED. Skipping.")
            else:
                bootstrap_tabs_script = os.path.join(repo_dir, "bootstrap_dk_circa_tabs.py")
                if os.path.exists(bootstrap_tabs_script):
                    bt_cmd = [sys.executable, "-u", bootstrap_tabs_script]
                    if dry_run:
                        bt_cmd.append("--dry-run")
                    if force_morning:
                        bt_cmd.append("--force")
                    else:
                        bt_cmd.append("--check-marker")
                    startup_tasks.append({
                        "name": "DraftKings & Circa 7:00 AM Tab Bootstrap & Other/Soccer/Tennis Seeding",
                        "cmd": bt_cmd,
                        "log": "bootstrap_dk_circa_tabs.log",
                        "timeout": 1800,
                    })
                    just_bootstrapped_dk_circa = True
        elif lightsail_bootstrapped:
            print("✅ [Delegation] Skipping duplicate bootstrap_dk_circa_tabs.py on Mac Studio (already bootstrapped by Lightsail julian).")
        if not lightsail_bootstrapped:
            pk_today_cmd = [sys.executable, "-u", os.path.join(repo_dir, "pikkit_get_today.py")]
            if dk_circa_skipped:
                pk_today_cmd.append("--refresh-list")
            startup_tasks.append({
                "name": "Pikkit Import Today",
                "cmd": pk_today_cmd,
                "log": "pikkit_get_today.log",
                "timeout": 900,
            })
        if startup_tasks:
            run_tasks_in_parallel(startup_tasks, repo_dir, env)
            print("✅ Morning startup seeding tasks completed successfully.\n")

        # Pikkit Search Backfill: Fill in missing game associations via Pikkit search
        backfill_script = os.path.join(repo_dir, "pikkit_backfill_search.py")
        if os.path.isfile(backfill_script) and not (lightsail_bootstrapped or lightsail_backfilled):
            backfill_log = os.path.join(repo_dir, "pikkit_backfill_search.log")
            print("🔍 Running morning Pikkit Backfill Search for missing game associations...")
            backfill_cmd = [sys.executable, "-u", backfill_script]
            if not force_morning:
                backfill_cmd.append("--check-marker")
            else:
                backfill_cmd.append("--force")
            try:
                with open(backfill_log, "a", encoding="utf-8") as f:
                    subprocess.run(
                        backfill_cmd,
                        stdout=f,
                        stderr=subprocess.STDOUT,
                        cwd=repo_dir,
                        env=env,
                        check=False,
                    )
                print(f"✅ Morning Pikkit Backfill Search finished (logged to {os.path.basename(backfill_log)}).\n")
            except Exception as e:
                print(f"⚠️ Warning: Morning Pikkit Backfill Search failed to execute: {e}\n")
        elif lightsail_bootstrapped or lightsail_backfilled:
            print("✅ [Delegation] Skipping morning Pikkit Backfill Search (already run by Lightsail).\n")

        # Archive tennis games lacking pk_id to sports.tennis
        archive_tennis_script = os.path.join(repo_dir, "archive_unlinked_tennis.py")
        if os.path.isfile(archive_tennis_script) and not lightsail_bootstrapped:
            print("🎾 Archiving tennis games without pk_id to sports.tennis...")
            try:
                subprocess.run(
                    [sys.executable, "-u", archive_tennis_script],
                    cwd=repo_dir,
                    env=env,
                    check=False,
                )
            except Exception as e:
                print(f"⚠️ Warning: Failed to execute archive_unlinked_tennis.py: {e}\n")

        # Archive stale splits from todays_splits and aged Pikkit responses
        archive_splits_script = os.path.join(repo_dir, "archive_splits.py")
        if os.path.isfile(archive_splits_script) and not lightsail_backfilled:
            print("📦 Running morning archival of stale todays_splits and Pikkit responses...")
            try:
                subprocess.run(
                    [sys.executable, "-u", archive_splits_script, "--archive-pikkit", "--days", "3", "--pikkit-days", "3"],
                    cwd=repo_dir,
                    env=env,
                    check=False,
                )
            except Exception as e:
                print(f"⚠️ Warning: Failed to execute archive_splits.py: {e}\n")

        # Rotate weekly active_search_board partitions & refresh team_translations aliases
        search_part_script = os.path.join(repo_dir, "migrations", "setup_active_search_partition.py")
        if os.path.isfile(search_part_script):
            print("🔎 Refreshing weekly active_search_board partitions & team aliases...")
            try:
                subprocess.run(
                    [sys.executable, "-u", search_part_script],
                    cwd=repo_dir,
                    env=env,
                    check=False,
                )
            except Exception as e:
                print(f"⚠️ Warning: Failed to execute setup_active_search_partition.py: {e}\n")

        # Morning Live Score & Grading Finalization for Yesterday's Games (MUST run on Primary read-write DB)
        scoring_script = os.path.join(repo_dir, "update_live_scores.py")
        if os.path.isfile(scoring_script):
            scoring_log = os.path.join(repo_dir, "update_live_scores_morning.log")
            print("🏆 Running morning score finalization & grading on Primary DB for yesterday's games...")
            score_cmd = [sys.executable, "-u", scoring_script, "--yesterday", "--no-agy"]
            try:
                with open(scoring_log, "a", encoding="utf-8") as f:
                    subprocess.run(
                        score_cmd,
                        stdout=f,
                        stderr=subprocess.STDOUT,
                        cwd=repo_dir,
                        env=env,
                        check=False,
                    )
                print(f"✅ Morning score finalization finished (logged to {os.path.basename(scoring_log)}).\n")
            except Exception as e:
                print(f"⚠️ Warning: Morning score finalization failed to execute: {e}\n")

        # Also grade yesterday's Pikkit props on Primary DB before read-only morning Slack reports run
        try:
            import psycopg2
            from ingest_and_backtest_pikkit_props import DB_DSN as _PROP_DSN, grade_pikkit_props_via_espn
            with psycopg2.connect(os.environ.get("SPORTS_DB_DSN", _PROP_DSN)) as pg_conn:
                with pg_conn.cursor() as chk_cur:
                    chk_cur.execute("SELECT pg_is_in_recovery();")
                    if not bool((chk_cur.fetchone() or [False])[0]):
                        grade_pikkit_props_via_espn(pg_conn)
        except Exception as prop_grade_err:
            print(f"⚠️ Note grading Pikkit props on Primary DB: {prop_grade_err}")

        # Morning Slack Alert Reports (handled by betsy_web_watchdog.py — safe on read-only replica or primary)
        web_watchdog_script = os.path.join(repo_dir, "betsy_web_watchdog.py")
        if os.path.isfile(web_watchdog_script):
            web_wd_log = os.path.join(repo_dir, "betsy_web_watchdog.log")
            print("🌐📊 Delegating morning Slack reports to betsy_web_watchdog.py...")
            web_wd_cmd = [sys.executable, "-u", web_watchdog_script, "--cron"]
            if force_morning:
                web_wd_cmd.append("--force-morning-reports")
            if dry_run:
                web_wd_cmd.append("--dry-run")
            try:
                with open(web_wd_log, "a", encoding="utf-8") as f:
                    subprocess.run(
                        web_wd_cmd,
                        stdout=f,
                        stderr=subprocess.STDOUT,
                        cwd=repo_dir,
                        env=env,
                        check=False,
                    )
                print(f"✅ Morning Slack reports & web watchdog finished (logged to {os.path.basename(web_wd_log)}).\n")
            except Exception as e:
                print(f"⚠️ Warning: betsy_web_watchdog.py failed to execute: {e}\n")

        # Daily CBB Quant Research Nugget, Derivative Spotter & AI Capper Reflection
        cbb_nugget_script = os.path.join(repo_dir, "cbb_daily_nugget_agent.py")
        if os.path.isfile(cbb_nugget_script):
            nugget_log = os.path.join(repo_dir, "cbb_daily_nugget_agent.log")
            print("🏀 Running Daily CBB Quant Research Nugget & Derivative Spotter...")
            nugget_cmd = [sys.executable, "-u", cbb_nugget_script]
            if not dry_run:
                nugget_cmd.append("--post-slack")
            try:
                with open(nugget_log, "a", encoding="utf-8") as f:
                    subprocess.run(
                        nugget_cmd,
                        stdout=f,
                        stderr=subprocess.STDOUT,
                        cwd=repo_dir,
                        env=env,
                        check=False,
                    )
                print(f"✅ Daily CBB Nugget Agent finished (logged to {os.path.basename(nugget_log)}).\n")
            except Exception as e:
                print(f"⚠️ Warning: Daily CBB Nugget Agent failed to execute: {e}\n")
    elif dk_circa_skipped:
        # NOTE: Pikkit is strictly UPDATE-only (Golden Ingestion Rule: ONLY DK inserts games into sports.data).
        upsert_marker = "/tmp/betsy_pikkit_today_upsert_ts.txt"
        should_run_pk_refresh = True
        try:
            if os.path.exists(upsert_marker):
                with open(upsert_marker, "r", encoding="utf-8") as mf:
                    last_ts = float(mf.read().strip() or "0")
                if (time.time() - last_ts) < 3600:
                    should_run_pk_refresh = False
        except Exception:
            should_run_pk_refresh = True

        pk_today_script = os.path.join(repo_dir, "pikkit_get_today.py")
        if should_run_pk_refresh and os.path.isfile(pk_today_script):
            pk_today_log = os.path.join(repo_dir, "pikkit_get_today.log")
            print("🔄 [DK/Circa Skipped] Running periodic Pikkit Today UPDATE-only refresh (--refresh-list, no inserts)...")
            pk_today_cmd = [sys.executable, "-u", pk_today_script, "--refresh-list"]
            if dry_run:
                pk_today_cmd.append("--dry-run")
            try:
                with open(pk_today_log, "a", encoding="utf-8") as f:
                    subprocess.run(
                        pk_today_cmd,
                        stdout=f,
                        stderr=subprocess.STDOUT,
                        cwd=repo_dir,
                        env=env,
                        check=False,
                        timeout=600,
                    )
                with open(upsert_marker, "w", encoding="utf-8") as mf:
                    mf.write(str(time.time()))
                print(f"✅ Periodic Pikkit Today UPDATE-only refresh finished (logged to {os.path.basename(pk_today_log)}).\n")
            except Exception as e:
                print(f"⚠️ Warning: Periodic Pikkit Today refresh failed: {e}\n")

    # Targeted Pre-Kickoff Pikkit Backfill:
    # If any upcoming major sports games in the next 4 hours lack pk_id (e.g. FCS college football,
    # rescheduled games, or late-posted matchups), run a targeted search pass so they are linked
    # and refreshed BEFORE check_starting_soon_alerts.py evaluates them.
    backfill_script = os.path.join(repo_dir, "pikkit_backfill_search.py")
    if os.path.isfile(backfill_script) and not skip_backfill:
        unlinked_count = check_unlinked_upcoming_games(upcoming_hours=4.0)
        if unlinked_count > 0:
            print(f"\n🔍 Found {unlinked_count} upcoming major game(s) in next 4h lacking pk_id. Running targeted Pikkit search backfill...")
            backfill_log = os.path.join(repo_dir, "pikkit_backfill_search.log")
            backfill_cmd = [
                sys.executable, "-u", backfill_script,
                "--upcoming-hours", "4",
                "--sport", "CFB,NFL,MLB,NHL,NBA,WNBA,CBB",
                "--delay", "10.0",
                "--limit", "6",
            ]
            if dry_run:
                backfill_cmd.append("--dry-run")
            try:
                with open(backfill_log, "a", encoding="utf-8") as f:
                    subprocess.run(
                        backfill_cmd,
                        stdout=f,
                        stderr=subprocess.STDOUT,
                        cwd=repo_dir,
                        env=env,
                        check=False,
                        timeout=120,
                    )
                print(f"✅ Targeted Pre-Kickoff Pikkit Backfill finished (logged to {os.path.basename(backfill_log)}).\n")
            except Exception as e:
                print(f"⚠️ Warning: Targeted Pre-Kickoff Pikkit Backfill failed: {e}\n")

    # Pikkit Targeted Refresh runs asynchronously in the background so check_starting_soon_alerts.py
    # does NOT get delayed waiting for rate-limited Pikkit network calls.
    pikkit_task = {
        "name": "Pikkit Targeted Event Refresh",
        "cmd": [sys.executable, "-u", os.path.join(repo_dir, "pikkit_refresh_event.py"), "--all-open", "--within-minutes", "90"],
        "log": "pikkit_refresh_event.log",
    }

    pikkit_bg = None
    pikkit_busy, pikkit_meta = is_pikkit_busy()
    if pikkit_busy:
        pid = pikkit_meta.get("pid", "unknown")
        caller = pikkit_meta.get("caller", "unknown")
        print(f"\n⚡ Pikkit refresh is already active in background (PID: {pid}, caller: {caller}). Skipping background spawn...")
    else:
        if bg_state and bg_state.get("pikkit"):
            try:
                bg_state["pikkit"]["file"].close()
            except Exception:
                pass
        print("\n⚡ Starting Pikkit refresh in background...")
        entry = start_background_task(pikkit_task, repo_dir, env)
        if bg_state is not None:
            bg_state["pikkit"] = entry
        pikkit_bg = entry

    # TheRx Forum Service Plays Monitor runs asynchronously in background, respecting quiet hours (2:00 AM - 7:00 AM EST)
    # and skipping when Chrome is intentionally shut down between hourly runs.
    rxforum_script = os.path.join(repo_dir, "get_rxforum.py")
    if os.path.exists(rxforum_script) and not skip_rxforum and not vsin_paused:
        now_est = datetime.datetime.now(ZoneInfo("America/New_York"))
        is_quiet = datetime.time(2, 0) <= now_est.time() < datetime.time(7, 0)
        if is_quiet:
            print("\n🌙 [Quiet Hours] Skipping get_rxforum.py (quiet hours 2:00 AM - 7:00 AM EST).")
        else:
            rx_running = False
            if bg_state and bg_state.get("rxforum"):
                prev_entry = bg_state["rxforum"]
                if prev_entry["proc"].poll() is None:
                    rx_running = True
                    print(f"\n⚡ RX Forum monitor is already active in background (PID: {prev_entry['proc'].pid}). Skipping spawn...")
                else:
                    try:
                        prev_entry["file"].close()
                    except Exception:
                        pass
            if not rx_running:
                rxforum_cmd = [sys.executable, "-u", rxforum_script]
                if dry_run:
                    rxforum_cmd.append("--dry-run")
                rxforum_task = {
                    "name": "TheRx Forum Service Plays Monitor",
                    "cmd": rxforum_cmd,
                    "log": "get_rxforum.log",
                }
                print("\n⚡ Starting TheRx Forum monitor in background...")
                entry = start_background_task(rxforum_task, repo_dir, env, slug="rxforum", max_age_sec=300)
                if bg_state is not None and entry is not None:
                    bg_state["rxforum"] = entry

    sync_cmd = [
        sys.executable,
        "-u",
        os.path.join(repo_dir, "update_live_scores.py"),
        "--sync-all",
        "--today",
        "--agy-model",
        "gemini-4-hydrogen-low",
        "--agy-effort",
        "low",
    ]
    if dry_run:
        sync_cmd.append("--dry-run")
    primary_tasks = [
        {
            "name": "Game Start Times & Live Scores Monitor",
            "cmd": sync_cmd,
            "log": "update_live_scores.log",
        },
    ]

    if enable_sharpapi:
        primary_tasks.append({
            "name": "SharpAPI Odds & Live Lines Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_sharpapi_splits.py"), "--odds-only"],
            "log": "update_sharpapi_splits.log",
        })

    # TODO: Disable temporarily becaues it causes us to get banned
    # if enable_vsin:
    #     if is_vsin_paused():
    #         print("\n⏸️ [VSiN Pause] update_dk_circa_splits.py is PAUSED until 4:28 AM EDT tomorrow (throttled). Skipping.")
    #     else:
    #         primary_tasks.append({
    #             "name": "Targeted DraftKings & Circa Splits Update (Legacy VSiN)",
    #             "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_dk_circa_splits.py"), "--within-minutes", "90"],
    #             "log": "update_dk_circa_splits.log",
    #         })

    covers_periodic_cmd = [sys.executable, "-u", os.path.join(repo_dir, "update_covers.py"), "--days", "4"]
    action_periodic_cmd = [sys.executable, "-u", os.path.join(repo_dir, "update_action_network.py"), "--days", "2"]
    if dry_run:
        covers_periodic_cmd.append("--dry-run")
        action_periodic_cmd.append("--dry-run")

    primary_tasks.extend([
        {
            "name": "Covers.com Matchups, Consensus (Normal & Top 10%) & Live 'Trending to' Monitor",
            "cmd": covers_periodic_cmd,
            "log": "update_covers.log",
        },
        {
            "name": "Action Network Soccer/Tennis/UFC Seeding & T-0 Frozen Splits Monitor",
            "cmd": action_periodic_cmd,
            "log": "update_action_network.log",
        },
        {
            "name": "SportsBettingDime Targeted Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "monitor_sbd_all.py"), "--within-minutes", "1000"],
            "log": "monitor_sbd_all.log",
        },
        {
            "name": "PlayerProps.ai Splits Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_playerprops_splits.py"), "--days", "3"],
            "log": "update_playerprops_splits.log",
        },
        {
            "name": "SICScore Gametime Health Grades Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_sicscore_gametime.py")],
            "log": "update_sicscore_gametime.log",
        },
    ])

    # Local Mac Studio-only non-replicated research tracker (2h -> T-0, all volumes + sharp books).
    # Writes exclusively to `research.*` (outside `betsy_data_pub`) for zero Lightsail impact.
    exchange_script = os.path.join(repo_dir, "update_exchange_orderbooks.py")
    if sys.platform == "darwin" and os.path.exists(exchange_script):
        ex_cmd = [
            sys.executable,
            "-u",
            exchange_script,
            "--window-minutes",
            "125",
            "--min-cash-usd",
            "0",
        ]
        if dry_run:
            ex_cmd.append("--dry-run")
        primary_tasks.append({
            "name": "2h->T0 Multi-Exchange & Sharp Books (Pinnacle/bet365/Circa) Research Tracker",
            "cmd": ex_cmd,
            "log": "update_exchange_orderbooks.log",
            "timeout": 90,
        })

    if not dk_circa_skipped:
        if just_bootstrapped_dk_circa:
            print("⏭️ [Dedup] bootstrap_dk_circa_tabs.py just refreshed DK & Circa in this cycle; skipping redundant update_dk_circa_browser.py reload.")
        else:
            browser_splits_script = os.path.join(repo_dir, "update_dk_circa_browser.py")
            if os.path.exists(browser_splits_script):
                bs_cmd = [sys.executable, "-u", browser_splits_script]
                if no_browser_reload:
                    bs_cmd.append("--no-reload")
                if dry_run:
                    bs_cmd.append("--dry-run")
                primary_tasks.append({
                    "name": "DraftKings & Circa Browser Splits Monitor",
                    "cmd": bs_cmd,
                    "log": "update_dk_circa_browser.log",
                    "timeout": 480,
                })
    else:
        print("⏸️ [VSiN Pause / CAPTCHA Guard] Skipping update_dk_circa_browser.py.")

    # Run Unified VSiN Blog Monitor (J.D. NHL daily, Zach Cohen NBA daily, Nigel Seeley Soccer Wed-Fri 3h,
    # Mike Somich Horse Racing Thu-Sat 3h) + Dr. Chao AI pick pipeline asynchronously with PID lock deduplication
    vsin_blogs_script = os.path.join(repo_dir, "monitor_vsin_blogs.py")
    jd_script = vsin_blogs_script if os.path.exists(vsin_blogs_script) else os.path.join(repo_dir, "monitor_jd.py")
    if os.path.exists(jd_script) and not skip_jd and not vsin_paused and not is_vsin_captcha_tripped():
        jd_cmd = [sys.executable, "-u", jd_script]
        if dry_run:
            jd_cmd.append("--dry-run")
        jd_task = {
            "name": "Unified VSiN Blogs Monitor (JD NHL / Zach NBA / Nigel EPL / Somich)",
            "cmd": jd_cmd,
            "log": "monitor_jd.log",
            "channel": "vsin-nhl-ai-sorted",
        }
        start_background_task(jd_task, repo_dir, env, slug="monitor_jd", max_age_sec=3600)

    chao_script = os.path.join(repo_dir, "monitor_chao.py")
    if os.path.exists(chao_script):
        chao_cmd = [sys.executable, "-u", chao_script, "--scrape"]
        if dry_run:
            chao_cmd.append("--dry-run")
        chao_task = {
            "name": "Dr. Chao Official Picks AI Pipeline & Thread Monitor",
            "cmd": chao_cmd,
            "log": "monitor_chao.log",
        }
        start_background_task(chao_task, repo_dir, env, slug="monitor_chao", max_age_sec=2400)

    nba_live_scanner_script = os.path.join(repo_dir, "betsy_nba_live_scanner.py")
    if os.path.exists(nba_live_scanner_script):
        nba_scanner_cmd = [sys.executable, "-u", nba_live_scanner_script]
        if dry_run:
            nba_scanner_cmd.append("--dry-run")
        primary_tasks.append({
            "name": "NBA Shot Quality Luck & Rotation Live Edge Scanner",
            "cmd": nba_scanner_cmd,
            "log": "betsy_nba_live_scanner.log",
        })

    nhl_live_scanner_script = os.path.join(repo_dir, "betsy_nhl_live_scanner.py")
    if os.path.exists(nhl_live_scanner_script):
        nhl_scanner_cmd = [sys.executable, "-u", nhl_live_scanner_script]
        if dry_run:
            nhl_scanner_cmd.append("--dry-run")
        primary_tasks.append({
            "name": "NHL Intermission Shot Quality & KNN Live Edge Scanner",
            "cmd": nhl_scanner_cmd,
            "log": "betsy_nhl_live_scanner.log",
        })

    # Disabled Tennis Live Scanner posting to #betsy-live per user request
    # tennis_live_scanner_script = os.path.join(repo_dir, "betsy_tennis_live_scanner.py")

    covers_refs_script = os.path.join(repo_dir, "update_covers_referees.py")
    if os.path.exists(covers_refs_script):
        primary_tasks.append({
            "name": "Covers NBA/NFL Referee Stats & Crew Assignments Sync",
            "cmd": [sys.executable, "-u", covers_refs_script],
            "log": "update_covers_referees.log",
        })

    dk_props_script = os.path.join(repo_dir, "update_dk_prop_splits.py")
    if os.path.exists(dk_props_script):
        dk_props_cmd = [sys.executable, "-u", dk_props_script, "--max-requests", "8"]
        if dry_run:
            dk_props_cmd.append("--dry-run")
        primary_tasks.append({
            "name": "DraftKings Prop Differentials & Pikkit Prop Splits Sync",
            "cmd": dk_props_cmd,
            "log": "update_dk_prop_splits.log",
        })

    print("\nRunning primary monitor tasks in parallel:")
    run_tasks_in_parallel(primary_tasks, repo_dir, env)
    print("All parallel primary monitor tasks completed.")

    # Execute check_starting_soon_alerts.py immediately without waiting for Pikkit
    print("\n🚨 Running check_starting_soon_alerts.py immediately (independent of Pikkit refresh)...")
    alert_script = os.path.join(repo_dir, "check_starting_soon_alerts.py")
    cmd = [sys.executable, "-u", alert_script]
    if dry_run:
        cmd.append("--dry-run")
    try:
        res = subprocess.run(cmd, cwd=repo_dir, env=env)
        print(f"Finished check_starting_soon_alerts.py (Exit Code: {res.returncode})")
    except Exception as e:
        print(f"Failed to execute check_starting_soon_alerts.py: {e}")

    # Commented out VSiN browser posterity Soccer/Tennis tab scraper per user request:
    # if run_posterity_soc_ten and not is_vsin_captcha_tripped():
    #     bootstrap_tabs_script = os.path.join(repo_dir, "bootstrap_dk_circa_tabs.py")
    #     if os.path.exists(bootstrap_tabs_script):
    #         print("\n🌿 [Posterity Window] Fetching once-daily Soccer & Tennis snapshot during lowest 30-90m game-density window...")
    #         pst_cmd = [sys.executable, "-u", bootstrap_tabs_script, "--posterity-soccer-tennis"]
    #         if dry_run:
    #             pst_cmd.append("--dry-run")
    #         pst_log = os.path.join(repo_dir, "bootstrap_dk_circa_tabs.log")
    #         try:
    #             with open(pst_log, "a", encoding="utf-8") as pf:
    #                 subprocess.run(pst_cmd, stdout=pf, stderr=subprocess.STDOUT, cwd=repo_dir, env=env, check=False, timeout=420)
    #             archive_tennis_script = os.path.join(repo_dir, "archive_unlinked_tennis.py")
    #             if os.path.isfile(archive_tennis_script):
    #                 subprocess.run([sys.executable, "-u", archive_tennis_script], cwd=repo_dir, env=env, check=False, timeout=60)
    #             print("✅ [Posterity Window] Completed once-daily Soccer & Tennis posterity snapshot.")
    #         except Exception as pst_err:
    #             print(f"⚠️ Warning running posterity Soccer/Tennis snapshot: {pst_err}")

    # Launch non-blocking OpenAI + Claude prop AI scorer for upcoming curated props (VSiN, DrChao, DK Differential)
    if os.path.exists(dk_props_script) and not dry_run:
        try:
            prop_ai_task = {
                "name": "Curated Player Props OpenAI + Claude Scorer",
                "cmd": [sys.executable, "-u", dk_props_script, "--sync-only", "--run-ai", "--ai-limit", "3"],
                "log": "prop_ai_pipeline.log",
            }
            start_background_task(prop_ai_task, repo_dir, env, slug="prop_ai", max_age_sec=600)
            print("🤖 Launched background OpenAI + Claude scorer for upcoming curated props.")
        except Exception as prop_ai_exc:
            print(f"Warning launching background prop AI scorer: {prop_ai_exc}")

    # Parallel #ref-ai-totals, #goldmine-props, & #propawinnabaego alert scanners
    for extra_script, extra_label in (
        ("check_ref_ai_totals.py", "Parallel Covers Referee + Market/AI Totals (#ref-ai-totals)"),
        ("check_goldmine_props.py", "Pure Mathematical LOO Sweetspot Props (#goldmine-props)"),
        ("check_propawinnabaego.py", "3-Factor Consensus Props + Gold Bar Overlap (#propawinnabaego)"),
    ):
        extra_path = os.path.join(repo_dir, extra_script)
        if os.path.exists(extra_path):
            extra_cmd = [sys.executable, "-u", extra_path]
            if dry_run:
                extra_cmd.append("--dry-run")
            try:
                subprocess.run(extra_cmd, cwd=repo_dir, env=env, check=False)
            except Exception as e:
                print(f"Warning running {extra_label}: {e}")

    # Incremental web_search data lake sync (paused by default unless WEB_SEARCH_SNAPSHOTS_PAUSED=0)
    ws_lake_script = os.path.join(repo_dir, "web_search_lake.py")
    ws_paused = os.environ.get("WEB_SEARCH_SNAPSHOTS_PAUSED", "1").strip().lower() not in ("0", "false", "no", "off")
    if not ws_paused and os.path.exists(ws_lake_script) and not dry_run:
        try:
            ws_cmd = [sys.executable, "-u", ws_lake_script, "--sync"]
            if sys.platform == "darwin":
                ws_cmd.extend(["--ssh-host", "betsy"])
            start_background_task(
                {
                    "name": "Web Search Data Lake Incremental Sync",
                    "cmd": ws_cmd,
                    "log": "web_search_lake.log",
                },
                repo_dir,
                env,
                slug="web_search_lake",
                max_age_sec=300,
            )
        except Exception as ws_exc:
            print(f"Warning launching web_search_lake sync: {ws_exc}")

    if wait_for_bg and pikkit_bg:
        if pikkit_bg["proc"].poll() is None:
            print("\nWaiting for background Pikkit refresh to finish before exiting...")
            pikkit_bg["proc"].wait()
            try:
                pikkit_bg["file"].close()
            except Exception:
                pass
            print(f"Pikkit refresh completed (Exit Code: {pikkit_bg['proc'].returncode}).")

    print("All cycle steps completed.")


def main():
    parser = argparse.ArgumentParser(description="Run Betsy monitors in parallel and check starting-soon alerts.")
    parser.add_argument("--force-morning", "--morning", action="store_true", help="Force run morning seeding scripts.")
    parser.add_argument("--loop", nargs="?", const=15, type=int, default=None, help="Run continuously every N minutes (default: 15).")
    parser.add_argument("--interval", type=int, default=None, help="Interval in minutes when running in a loop.")
    parser.add_argument("--dry-run", action="store_true", help="Pass --dry-run to alert checks.")
    parser.add_argument("--wait-pikkit", action="store_true", help="Wait for background Pikkit refresh before exiting single run.")
    parser.add_argument("--enable-vsin", action="store_true", help="Enable legacy VSiN web scraping.")
    parser.add_argument("--enable-sharpapi", action="store_true", help="Enable SharpAPI monitors, start times, scores, and splits lake sync (disabled by default).")
    parser.add_argument("--skip-browser-splits", "--skip-dk-circa", dest="skip_browser_splits", action="store_true", help="Skip polling splits from Chrome debugging browser.")
    parser.add_argument("--no-browser-reload", action="store_true", help="Do not reload browser tabs when updating splits.")
    parser.add_argument("--skip-jd", action="store_true", help="Skip VSiN NHL J.D. picks monitor.")
    parser.add_argument("--skip-rxforum", action="store_true", help="Skip TheRx forum service plays monitor.")
    parser.add_argument("--skip-backfill", action="store_true", help="Skip pre-kickoff Pikkit search backfill for upcoming games.")
    parser.add_argument("--backfill-pikkit", action="store_true", help="Manually run pikkit_backfill_search.py.")
    args = parser.parse_args()

    load_dotenv()
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    venv_py = resolve_venv_python(repo_dir)
    if (
        os.path.realpath(venv_py) != os.path.realpath(sys.executable)
        and os.path.isfile(venv_py)
        and os.access(venv_py, os.X_OK)
        and os.environ.get("BETSY_VENV_REEXEC") != "1"
    ):
        reexec_env = ensure_venv_env(os.environ, repo_dir=repo_dir)
        reexec_env["BETSY_VENV_REEXEC"] = "1"
        os.execve(venv_py, [venv_py] + sys.argv, reexec_env)
    env = ensure_venv_env(os.environ, repo_dir=repo_dir)
    env["PYTHONUNBUFFERED"] = "1"
    env["VSIN_CRON_ENABLED"] = "0"
    env["RUN_ALL_CRON"] = "0"

    if not args.backfill_pikkit and not args.dry_run:
        try:
            import fcntl
            run_all_lock_fd = open("/tmp/betsy_run_all.lock", "w")
            os.set_inheritable(run_all_lock_fd.fileno(), False)
            fcntl.flock(run_all_lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            run_all_lock_fd.write(str(os.getpid()))
            run_all_lock_fd.flush()
        except BlockingIOError:
            print("⚡ Another run_all.py process is already active (/tmp/betsy_run_all.lock held); exiting.")
            return
        except Exception as lock_exc:
            print(f"Warning: Could not acquire /tmp/betsy_run_all.lock: {lock_exc}")

    if args.backfill_pikkit:
        backfill_script = os.path.join(repo_dir, "pikkit_backfill_search.py")
        print("🔍 Manually running pikkit_backfill_search.py...")
        subprocess.run([venv_py, "-u", backfill_script, "--force"], cwd=repo_dir, env=env)
        return

    interval_minutes = args.interval or args.loop
    enable_sharpapi = args.enable_sharpapi or os.getenv("ENABLE_SHARPAPI", "1").lower() in ("1", "true", "yes")

    if interval_minutes is not None:
        interval_seconds = max(30, interval_minutes * 60)
        print(f"\n🔄 Running in continuous loop every {interval_minutes} minutes...")
        bg_state = {}
        while True:
            cycle_start = time.monotonic()
            run_cycle(
                repo_dir, env,
                force_morning=args.force_morning,
                dry_run=args.dry_run,
                bg_state=bg_state,
                enable_vsin=args.enable_vsin,
                enable_sharpapi=enable_sharpapi,
                skip_browser_splits=args.skip_browser_splits,
                no_browser_reload=args.no_browser_reload,
                skip_jd=args.skip_jd,
                skip_backfill=args.skip_backfill,
                skip_rxforum=args.skip_rxforum,
            )
            elapsed = time.monotonic() - cycle_start
            sleep_duration = max(5, interval_seconds - elapsed)
            next_run_time = datetime.datetime.now() + datetime.timedelta(seconds=sleep_duration)
            print(f"\n⏳ Cycle took {elapsed:.1f}s. Sleeping {sleep_duration:.1f}s until next run at {next_run_time.strftime('%I:%M:%S %p')}...\n")
            time.sleep(sleep_duration)
    else:
        run_cycle(
            repo_dir, env,
            force_morning=args.force_morning,
            dry_run=args.dry_run,
            wait_for_bg=args.wait_pikkit,
            enable_vsin=args.enable_vsin,
            enable_sharpapi=enable_sharpapi,
            skip_browser_splits=args.skip_browser_splits,
            no_browser_reload=args.no_browser_reload,
            skip_jd=args.skip_jd,
            skip_backfill=args.skip_backfill,
            skip_rxforum=args.skip_rxforum,
        )


if __name__ == "__main__":
    main()
