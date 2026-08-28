#!/usr/bin/env python3
"""
run_all.py

Runs major monitor scripts concurrently in parallel and redirects output to separate log files.

If executed during the morning seeding window (between 7:00 AM and 7:15 AM EST/EDT) or with --force-morning,
runs the morning data seeding startup scripts in parallel first:
1. run_all_monitors_early.sh
2. pikkit_get_today.py --import_db
3. monitor_dk_other.py print

Then continues running the normal targeted update tasks in parallel:
1. update_game_start_times.py
2. update_dk_circa_splits.py --within-minutes 300
3. pikkit_refresh_event.py --all-open --within-minutes 120
4. monitor_sbd_all.py --within-minutes 1000

Finally runs check_starting_soon_alerts.py at the end.
"""

import argparse
import datetime
import os
import sys
import subprocess
import time
from zoneinfo import ZoneInfo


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


def run_cycle(repo_dir, env, force_morning=False, dry_run=False):
    in_morning_window = is_morning_seeding_window()

    if in_morning_window or force_morning:
        print("\n🌅 Morning Seeding Window Detected (7:00 AM - 7:15 AM EST). Running morning startup scripts in parallel...")
        startup_tasks = [
            {
                "name": "Early Monitors Script (run_all_monitors_early.sh)",
                "cmd": ["bash", os.path.join(repo_dir, "run_all_monitors_early.sh")],
                "log": "run_all_monitors_early.log",
            },
            {
                "name": "Pikkit Import Today",
                "cmd": [sys.executable, "-u", os.path.join(repo_dir, "pikkit_get_today.py"), "--import_db"],
                "log": "pikkit_get_today.log",
            },
            {
                "name": "DraftKings Other Monitor",
                "cmd": [sys.executable, "-u", os.path.join(repo_dir, "monitor_dk_other.py"), "print"],
                "log": "monitor_dk_other.log",
            },
        ]
        run_tasks_in_parallel(startup_tasks, repo_dir, env)
        print("✅ Morning startup seeding tasks completed successfully.\n")

    normal_tasks = [
        {
            "name": "Sofascore Game Start Times & Status Update",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_game_start_times.py"), "--today"],
            "log": "update_game_start_times.log",
        },
        {
            "name": "Targeted DraftKings & Circa Splits Update",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "update_dk_circa_splits.py"), "--within-minutes", "300"],
            "log": "update_dk_circa_splits.log",
        },
        {
            "name": "Pikkit Targeted Event Refresh",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "pikkit_refresh_event.py"), "--all-open", "--within-minutes", "120"],
            "log": "pikkit_refresh_event.log",
        },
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
    ]

    print("Running normal monitor tasks in parallel:")
    run_tasks_in_parallel(normal_tasks, repo_dir, env)
    print("All parallel monitor tasks completed.")

    # Execute check_starting_soon_alerts.py at the end after monitor tasks finish
    print("\nRunning check_starting_soon_alerts.py at the end of all monitor runs...")
    alert_script = os.path.join(repo_dir, "check_starting_soon_alerts.py")
    cmd = [sys.executable, "-u", alert_script]
    if dry_run:
        cmd.append("--dry-run")
    try:
        res = subprocess.run(cmd, cwd=repo_dir, env=env)
        print(f"Finished check_starting_soon_alerts.py (Exit Code: {res.returncode})")
    except Exception as e:
        print(f"Failed to execute check_starting_soon_alerts.py: {e}")

    print("All cycle steps completed.")


def main():
    parser = argparse.ArgumentParser(description="Run Betsy monitors in parallel and check starting-soon alerts.")
    parser.add_argument("--force-morning", "--morning", action="store_true", help="Force run morning seeding scripts.")
    parser.add_argument("--loop", nargs="?", const=15, type=int, default=None, help="Run continuously every N minutes (default: 15).")
    parser.add_argument("--interval", type=int, default=None, help="Interval in minutes when running in a loop.")
    parser.add_argument("--dry-run", action="store_true", help="Pass --dry-run to alert checks.")
    args = parser.parse_args()

    repo_dir = os.path.dirname(os.path.realpath(__file__))
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"

    interval_minutes = args.interval or args.loop

    if interval_minutes is not None:
        interval_seconds = max(30, interval_minutes * 60)
        print(f"\n🔄 Running in continuous loop every {interval_minutes} minutes...")
        while True:
            cycle_start = time.monotonic()
            run_cycle(repo_dir, env, force_morning=args.force_morning, dry_run=args.dry_run)
            elapsed = time.monotonic() - cycle_start
            sleep_duration = max(5, interval_seconds - elapsed)
            next_run_time = datetime.datetime.now() + datetime.timedelta(seconds=sleep_duration)
            print(f"\n⏳ Cycle took {elapsed:.1f}s. Sleeping {sleep_duration:.1f}s until next run at {next_run_time.strftime('%I:%M:%S %p')}...\n")
            time.sleep(sleep_duration)
    else:
        run_cycle(repo_dir, env, force_morning=args.force_morning, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
