#!/usr/bin/env python3
import argparse
import os
import sys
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

from sports.second_half_deep_think import (  # noqa: E402
    preflight,
    run_halftime_scheduler,
    run_once,
)


def main():
    parser = argparse.ArgumentParser(
        description="Run Gemini Deep Think for NFL/NBA/CFB games at halftime."
    )
    parser.add_argument("--dry-run", dest="dry_run", action="store_true", default=None, help="Force dry-run.")
    parser.add_argument("--live", dest="dry_run", action="store_false", help="Force live execution.")
    parser.add_argument("--game-id", type=int, help="Run one sports.data row for a controlled test.")
    parser.add_argument(
        "--allow-in-progress",
        action="store_true",
        help="Allow --game-id to run when status is in-progress instead of halftime.",
    )
    parser.add_argument("--skip-status-refresh", action="store_true")
    parser.add_argument("--no-slack", action="store_true")
    parser.add_argument("--profile", help="Restrict the run/preflight to one configured profile label.")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument(
        "--watch",
        "--schedule",
        action="store_true",
        help="Schedule and monitor today's NFL/CFB/NBA games in 30s halftime windows starting 1 hour post-kickoff.",
    )
    parser.add_argument(
        "--poll-interval",
        type=int,
        default=30,
        help="Polling interval in seconds during active halftime windows (default: 30).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single pass of the scheduler window check and exit.",
    )
    parser.add_argument(
        "--live-in-play",
        action="store_true",
        help="Run standard model live-in-play halftime handicap (NFL/CFB/NBA) instead of Deep Think browser automation.",
    )
    parser.add_argument(
        "--model",
        default="claude_fable",
        help="Model identifier to use for live-in-play halftime handicaps (default: claude_fable).",
    )
    args = parser.parse_args()

    deep_think_env = os.getenv("DEEP_THINK_HALFTIME", "0").strip().lower()
    is_live = deep_think_env in ("1", "true", "yes")
    dry_run = (not is_live) if args.dry_run is None else args.dry_run

    if args.allow_in_progress and not args.game_id:
        parser.error("--allow-in-progress requires --game-id")
    if args.preflight:
        return preflight(args.profile)
    if args.watch:
        return run_halftime_scheduler(
            poll_interval=args.poll_interval,
            once=args.once,
            dry_run=dry_run,
            use_live_in_play=args.live_in_play,
            model=args.model,
        )
    return run_once(
        dry_run=dry_run,
        game_id=args.game_id,
        allow_in_progress=args.allow_in_progress,
        skip_status_refresh=args.skip_status_refresh,
        no_slack=args.no_slack,
        selected_profile=args.profile,
        use_live_in_play=args.live_in_play,
        model=args.model,
    )


if __name__ == "__main__":
    raise SystemExit(main())

