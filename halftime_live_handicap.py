#!/usr/bin/env python3
"""
halftime_live_handicap.py

CLI tool to run automatic live in-play halftime handicaps for NFL, CFB/NCAAF, and NBA games,
posting the results directly to #betsy-live.
"""

import argparse
import os
import sys
import time
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent
DJANGO_DIR = REPO_DIR / "django"
if str(DJANGO_DIR) not in sys.path:
    sys.path.insert(0, str(DJANGO_DIR))
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")

import django
django.setup()

from sports.halftime_live_monitor import (
    check_and_run_halftime_live_handicap,
    get_configured_sports,
    ELIGIBLE_HALFTIME_SPORTS,
)


def main():
    parser = argparse.ArgumentParser(
        description="Run automatic Live In-Play Halftime Handicap for NFL, CFB/NCAAF, and NBA games and post to #betsy-live."
    )
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", default=None, help="Force dry-run.")
    parser.add_argument("--live", dest="dry_run", action="store_false", help="Force live execution.")
    parser.add_argument("--game-id", type=int, help="Run for a specific sports.data ID.")
    parser.add_argument(
        "--channel",
        default="betsy-live",
        help="Slack channel to post alerts to (default: betsy-live).",
    )
    parser.add_argument(
        "--sports",
        default=None,
        help="Comma-separated sports to monitor (default: NFL,CFB,NCAAF,NBA).",
    )
    parser.add_argument(
        "--model",
        default="claude_fable",
        choices=["claude_fable", "gemini_38", "gpt_sol_56", "grok_46", "gpt_oss_120b"],
        help="Model to use for live in-play analysis (default: claude_fable).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Bypass deduplication and run even if already handicapped at halftime.",
    )
    parser.add_argument(
        "--watch",
        action="store_true",
        help="Continuously poll halftime status for today's games.",
    )
    parser.add_argument(
        "--poll-interval",
        type=int,
        default=30,
        help="Polling interval in seconds when --watch is enabled (default: 30).",
    )
    args = parser.parse_args()

    # Determine if live or dry-run
    env_enable = os.getenv("ENABLE_HALFTIME_LIVE_HANDICAP", "0").strip().lower()
    is_env_live = env_enable in ("1", "true", "yes")
    dry_run = (not is_env_live) if args.dry_run is None else args.dry_run

    mode_label = "DRY RUN" if dry_run else "LIVE"
    sports_list = get_configured_sports(args.sports)
    print(f"⚡ Starting Halftime Live In-Play Monitor ({mode_label})")
    print(f"   Sports: {', '.join(sports_list)} | Model: {args.model} | Channel: #{args.channel}")

    if args.watch:
        print(f"   Continuously polling active games every {args.poll_interval}s. Press Ctrl+C to stop.\n")
        try:
            while True:
                check_and_run_halftime_live_handicap(
                    dry_run=dry_run,
                    channel=args.channel,
                    sports=sports_list,
                    model=args.model,
                    force=args.force,
                    game_id=args.game_id,
                )
                time.sleep(args.poll_interval)
        except KeyboardInterrupt:
            print("\nExiting Halftime Live In-Play Monitor.")
            return 0

    results = check_and_run_halftime_live_handicap(
        dry_run=dry_run,
        channel=args.channel,
        sports=sports_list,
        model=args.model,
        force=args.force,
        game_id=args.game_id,
    )
    return 0


if __name__ == "__main__":
    main()
