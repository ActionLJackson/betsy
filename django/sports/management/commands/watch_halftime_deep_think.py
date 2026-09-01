import os
from pathlib import Path
import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from sports.second_half_deep_think import (
    load_environment,
    run_halftime_scheduler,
    run_once,
)


class Command(BaseCommand):
    help = "Monitor NFL/CFB/NBA games today and run Gemini Deep Think during 30s halftime polling windows starting 1 hour post-kickoff."

    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Run a single scheduling pass instead of continuously looping throughout the day.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Print candidates and prompts without submitting queries.",
        )
        parser.add_argument(
            "--poll-interval",
            type=int,
            default=30,
            help="Polling interval in seconds during active halftime windows (default: 30).",
        )
        parser.add_argument(
            "--no-wait",
            action="store_true",
            help="Do not pause for 00:00:00 placeholder start times.",
        )

    def handle(self, *args, **options):
        load_environment()
        self.stdout.write(
            self.style.SUCCESS(
                f"Starting Halftime Deep Think Watcher (poll_interval={options['poll_interval']}s, once={options['once']})"
            )
        )
        run_halftime_scheduler(
            poll_interval=options["poll_interval"],
            once=options["once"],
            dry_run=options["dry_run"],
        )
