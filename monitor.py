#!/usr/bin/env python3
import subprocess
from subprocess import call

print("Pulling down master...")
call(["git", "stash"],                  stderr=subprocess.STDOUT)
call(["git", "checkout", "master"],     stderr=subprocess.STDOUT)
call(["git", "pull"],                   stderr=subprocess.STDOUT)
call(["git", "stash", "pop"],           stderr=subprocess.STDOUT)

print("init picks (simple)...\n")
call(["python3", "monitor_dk_init_picks_simple.py", "print"])
