#!/usr/bin/env python3
import subprocess
from subprocess import call
from datetime import datetime

import os

if not os.environ.get("GITHUB_ACTIONS"):
    print("Pulling down master...")
    call(["git", "stash"],                  stderr=subprocess.STDOUT)
    call(["git", "checkout", "master"],     stderr=subprocess.STDOUT)
    call(["git", "pull"],                   stderr=subprocess.STDOUT)
    call(["git", "stash", "pop"],           stderr=subprocess.STDOUT)

print("init picks (simple)...\n")
call(["python3", "monitor_dk_init_picks_simple.py", "print"])

# Run monitor_dk_other.py print around 11:59 PM (23:50 to 23:59)
now = datetime.now()
if now.hour == 23 and now.minute >= 40:
    print("Running monitor_dk_other.py for late night record keeping...")
    call(["python3", "monitor_dk_all.py","print"])
    call(["python3", "monitor_circa_all.py", "print"])
    call(["python3", "monitor_dk_other.py", "print"])
