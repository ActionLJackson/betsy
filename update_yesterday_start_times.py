#!/usr/bin/env python3
"""
Wrapper for update_game_start_times.py targeting yesterday's date.
"""
import sys
import update_game_start_times

if __name__ == "__main__":
    if "--yesterday" not in sys.argv and "--date" not in sys.argv:
        sys.argv.append("--yesterday")
    update_game_start_times.main()
