#!/usr/bin/env python3
"""
run_all.py

Runs major monitor scripts concurrently in parallel and redirects output to separate log files:
1. monitor_dk_all.py print
2. monitor_circa_all.py print
3. monitor_sbd_all.py
4. pikkit_get_today.py --import_db --no-cache
5. monitor_dk_other.py print

After all parallel monitor tasks complete, runs mdconvert.py at the very end.
"""

import os
import sys
import subprocess
import time

def main():
    repo_dir = os.path.dirname(os.path.realpath(__file__))
    
    tasks = [
        {
            "name": "DraftKings Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "monitor_dk_all.py"), "print"],
            "log": "monitor_dk_all.log",
        },
        {
            "name": "Circa Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "monitor_circa_all.py"), "print"],
            "log": "monitor_circa_all.log",
        },
        {
            "name": "SportsBettingDime Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "monitor_sbd_all.py")],
            "log": "monitor_sbd_all.log",
        },
        {
            "name": "Pikkit Get Today",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "pikkit_get_today.py"), "--import_db", "--no-cache"],
            "log": "pikkit_get_today.log",
        },
        {
            "name": "DK Other Monitor",
            "cmd": [sys.executable, "-u", os.path.join(repo_dir, "monitor_dk_other.py"), "print"],
            "log": "monitor_dk_other.log",
        },
    ]

    processes = []
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"

    print("Starting monitor scripts in parallel asynchronously:")
    for task in tasks:
        log_path = os.path.join(repo_dir, task["log"])
        print(f" - {task['name']}: {' '.join(task['cmd'])} -> Logging to {task['log']}")
        try:
            # Open log file for writing (and capture stderr as well)
            f = open(log_path, "w", encoding="utf-8")
            
            # Start process asynchronously with unbuffered stdout
            proc = subprocess.Popen(
                task["cmd"],
                stdout=f,
                stderr=subprocess.STDOUT,
                cwd=repo_dir,
                env=env
            )
            processes.append((task, proc, f))
        except Exception as e:
            print(f"Failed to start {task['name']}: {e}")

    # Wait for all parallel monitor processes to complete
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

    print("All parallel monitor tasks completed.")

    # Execute mdconvert at the very end after all monitor tasks have finished
    print("\nRunning mdconvert.py at the end of all monitor runs...")
    mdconvert_py = os.path.join(repo_dir, "mdconvert.py")
    try:
        res = subprocess.run([sys.executable, "-u", mdconvert_py], cwd=repo_dir, env=env)
        print(f"Finished mdconvert.py (Exit Code: {res.returncode})")
    except Exception as e:
        print(f"Failed to execute mdconvert.py: {e}")

    print("All steps completed successfully.")

if __name__ == "__main__":
    main()
