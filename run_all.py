#!/usr/bin/env python3
"""
run_all.py

Runs major monitor scripts concurrently in parallel and redirects output to separate log files.

If executed during the morning seeding window (between 7:00 AM and 7:15 AM EST/EDT) or with --force-morning,
runs the morning data seeding startup scripts in parallel first:
1. insert_sharpapi_games.py
2. pikkit_get_today.py --import_db
3. monitor_dk_other.py print

Then continues running the normal targeted update tasks in parallel:
1. update_game_start_times.py
2. update_dk_circa_splits.py --within-minutes 90
3. pikkit_refresh_event.py --all-open --within-minutes 90
4. monitor_sbd_all.py --within-minutes 1000
5. update_sicscore_gametime.py
6. update_live_scores.py --only-started

Finally runs check_starting_soon_alerts.py at the end.
"""

import argparse
import datetime
import os
import sys
import subprocess
import time
from zoneinfo import ZoneInfo

from pikkit_lock import is_pikkit_busy


def is_vsin_paused():
    val = os.getenv("VSIN_PAUSED") or os.getenv("VSIN_SPLITS_PAUSED")
    if val in ("0", "false", "no"):
        return False
    if val in ("1", "true", "yes"):
        return True
    try:
        now_est = datetime.datetime.now(ZoneInfo("America/New_York"))
        ban_until = datetime.datetime(2026, 9, 27, 4, 28, 0, tzinfo=ZoneInfo("America/New_York"))
        return now_est < ban_until
    except Exception:
        return False


def is_morning_seeding_window():
    """Checks if current US/Eastern time is between 7:00 AM and 7:15 AM EST/EDT."""
    try:
        now_est = datetime.datetime.now(ZoneInfo("America/New_York"))
        return now_est.hour == 7 and 0 <= now_est.minute <= 15
    except Exception as e:
        print(f"Warning: Failed to evaluate Eastern time window: {e}")
        return False


def run_tasks_in_parallel(tasks, repo_dir, env):
    processes = []
    print("Starting tasks in parallel asynchronously:")
    for task in tasks:
        log_path = os.path.join(repo_dir, task["log"])
        print(f" - {task['name']}: {' '.join(task['cmd'])} -> Logging to {task['log']}")
        try:
            f = open(log_path, "w", encoding="utf-8")
            proc = subprocess.Popen(
                task["cmd"],
                stdout=f,
                stderr=subprocess.STDOUT,
                cwd=repo_dir,
                env=env,
            )
            processes.append((task, proc, f))
        except Exception as e:
            print(f"Failed to start {task['name']}: {e}")

    active_processes = list(processes)
    while active_processes:
        for item in list(active_processes):
            task, proc, f = item
            retcode = proc.poll()
            if retcode is not None:
                print(f"Finished: {task['name']} (Exit Code: {retcode})")
                f.close()
                active_processes.remove(item)
        time.sleep(0.5)

    print("Parallel task execution complete.")


def start_background_task(task, repo_dir, env):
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
        )
        return {"task": task, "proc": proc, "file": f}
    except Exception as e:
        print(f"Failed to start background task {task['name']}: {e}")
        return None


def run_cycle(repo_dir, env, force_morning=False, dry_run=False, bg_state=None, wait_for_bg=False, enable_vsin=False, enable_sharpapi=False, skip_browser_splits=False, no_browser_reload=False):
    in_morning_window = is_morning_seeding_window()

    if in_morning_window or force_morning:
        print("\n🌅 Morning Seeding Window Detected (7:00 AM - 7:15 AM EST). Running morning startup scripts in parallel...")
        startup_tasks = []
        if not skip_browser_splits:
            if is_vsin_paused():
                print("⏸️ [VSiN Pause] DraftKings & Circa Browser Splits Seeding is PAUSED until 4:28 AM EDT tomorrow (throttled). Skipping.")
            else:
                browser_splits_script = os.path.join(repo_dir, "update_dk_circa_browser.py")
                if os.path.exists(browser_splits_script):
                    bs_cmd = [sys.executable, "-u", browser_splits_script]
                    if no_browser_reload:
                        bs_cmd.append("--no-reload")
                    else:
                        bs_cmd.append("--reload")
                    if dry_run:
                        bs_cmd.append("--dry-run")
                    startup_tasks.append({
                        "name": "DraftKings & Circa Browser Splits Seeding",
                        "cmd": bs_cmd,
                        "log": "update_dk_circa_browser.log",
                    })
        startup_tasks.append({
            "name": "DK Import Tennis Today",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "monitor_dk_tennis.py"), "print"],
            "log": "monitor_dk_tennis.log",
        })
        startup_tasks.append({
            "name": "Pikkit Import Today",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "pikkit_get_today.py"), "--upsert"],
            "log": "pikkit_get_today.log",
        })
        if enable_sharpapi:
            startup_tasks.insert(0, {
                "name": "SharpAPI Morning Game Seeding & Upsert",
                "cmd": [sys.executable, "-u", os.path.join(repo_dir, "insert_sharpapi_games.py")],
                "log": "insert_sharpapi_games.log",
            })
        run_tasks_in_parallel(startup_tasks, repo_dir, env)
        print("✅ Morning startup seeding tasks completed successfully.\n")

        # Pikkit Search Backfill: Fill in missing game associations via Pikkit search
        backfill_script = os.path.join(repo_dir, "pikkit_backfill_search.py")
        if os.path.isfile(backfill_script):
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

        # Archive tennis games lacking pk_id to sports.tennis
        archive_tennis_script = os.path.join(repo_dir, "archive_unlinked_tennis.py")
        if os.path.isfile(archive_tennis_script):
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

        # Morning Live Score & Grading Finalization for Yesterday's Games
        scoring_script = os.path.join(repo_dir, "update_live_scores.py")
        if os.path.isfile(scoring_script):
            scoring_log = os.path.join(repo_dir, "update_live_scores_morning.log")
            print("🏆 Running morning score finalization for yesterday's games...")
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

    if enable_sharpapi:
        primary_tasks = [
            {
                "name": "SharpAPI Start Times & Status Update",
                "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_sharpapi_start_times.py"), "--today"],
                "log": "update_sharpapi_start_times.log",
            },
            {
                "name": "SharpAPI Splits & Live Odds Monitor",
                "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_sharpapi_splits.py")],
                "log": "update_sharpapi_splits.log",
            },
        ]
    else:
        sync_cmd = [sys.executable, "-u", os.path.join(repo_dir, "update_live_scores.py"), "--sync-all", "--today", "--no-agy"]
        if dry_run:
            sync_cmd.append("--dry-run")
        primary_tasks = [
            {
                "name": "Game Start Times & Live Scores Monitor",
                "cmd": sync_cmd,
                "log": "update_live_scores.log",
            },
        ]

    if enable_vsin:
        if is_vsin_paused():
            print("\n⏸️ [VSiN Pause] update_dk_circa_splits.py is PAUSED until 4:28 AM EDT tomorrow (throttled). Skipping.")
        else:
            primary_tasks.append({
                "name": "Targeted DraftKings & Circa Splits Update (Legacy VSiN)",
                "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_dk_circa_splits.py"), "--within-minutes", "90"],
                "log": "update_dk_circa_splits.log",
            })

    primary_tasks.extend([
        {
            "name": "SportsBettingDime Targeted Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "monitor_sbd_all.py"), "--within-minutes", "1000"],
            "log": "monitor_sbd_all.log",
        },
        {
            "name": "SICScore Gametime Health Grades Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_sicscore_gametime.py")],
            "log": "update_sicscore_gametime.log",
        },
    ])

    if enable_sharpapi:
        primary_tasks.append({
            "name": "SharpAPI Live & Final Scores Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_sharpapi_scores.py"), "--only-started"],
            "log": "update_sharpapi_scores.log",
        })

    if not skip_browser_splits:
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

    # Synchronize Splits Lake & Warm Features for games starting or finished (only if SharpAPI enabled)
    if enable_sharpapi:
        sync_script = os.path.join(repo_dir, "sync_splits_lake_and_features.py")
        if os.path.exists(sync_script):
            print("\n🌊 Synchronizing Splits Lake and sports.splits_features...")
            try:
                res = subprocess.run([sys.executable, "-u", sync_script, "--today"], cwd=repo_dir, env=env)
                print(f"Finished Splits Lake & Features Sync (Exit Code: {res.returncode})")
            except Exception as e:
                print(f"Failed to execute Splits Lake sync: {e}")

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
    parser.add_argument("--skip-browser-splits", action="store_true", help="Skip polling splits from Chrome debugging browser.")
    parser.add_argument("--no-browser-reload", action="store_true", help="Do not reload browser tabs when updating splits.")
    parser.add_argument("--backfill-pikkit", action="store_true", help="Manually run pikkit_backfill_search.py.")
    args = parser.parse_args()

    repo_dir = os.path.dirname(os.path.realpath(__file__))
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"

    if args.backfill_pikkit:
        backfill_script = os.path.join(repo_dir, "pikkit_backfill_search.py")
        print("🔍 Manually running pikkit_backfill_search.py...")
        subprocess.run([sys.executable, "-u", backfill_script, "--force"], cwd=repo_dir, env=env)
        return

    interval_minutes = args.interval or args.loop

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
                enable_sharpapi=args.enable_sharpapi,
                skip_browser_splits=args.skip_browser_splits,
                no_browser_reload=args.no_browser_reload,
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
            enable_sharpapi=args.enable_sharpapi,
            skip_browser_splits=args.skip_browser_splits,
            no_browser_reload=args.no_browser_reload,
        )


if __name__ == "__main__":
    main()
