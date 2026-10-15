import fcntl
import os
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from sports.auto_alerts import (
    fetch_upcoming_contexts,
    prepare_alert,
    process_alert,
    qualifying_candidates,
    refresh_and_revalidate_alerts,
    validate_base_url,
)
from sports.models import AutomatedPickAlert
from sports.slack_alerts import load_betsy_environment


REPO_DIR = Path(__file__).resolve().parents[4]
LOCK_PATH = REPO_DIR / ".auto-pick-watcher.lock"


class Command(BaseCommand):
    help = "Watch upcoming games, run unanimous consensus picks, and post scored alerts."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--poll-seconds", type=int, default=60)
        parser.add_argument("--window-minutes", type=int, default=45)
        parser.add_argument("--gap-threshold", type=float, default=50.0)
        parser.add_argument("--score-threshold", type=float, default=5.75)
        parser.add_argument("--min-sources", type=int, default=2)
        parser.add_argument("--min-successful-models", type=int, default=2)
        parser.add_argument("--channel", default=None)
        parser.add_argument("--base-url", default=None)

    def handle(self, *args, **options):
        load_betsy_environment()
        base_url = options["base_url"] or os.environ.get("BETSY_PUBLIC_BASE_URL", "")
        channel = options["channel"] or os.environ.get("BETSY_AUTO_ALERT_CHANNEL", "betsy")
        if not options["dry_run"]:
            try:
                base_url = validate_base_url(base_url)
            except ValueError as exc:
                raise CommandError(str(exc)) from exc

        with LOCK_PATH.open("a+", encoding="utf-8") as lock_file:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise CommandError("Another auto-pick watcher is already running.") from exc

            self.stdout.write(
                self.style.SUCCESS(
                    "Auto-pick watcher started: "
                    f"window={options['window_minutes']}m, gap>{options['gap_threshold']}, "
                    f"score>{options['score_threshold']}, channel={channel}"
                )
            )
            while True:
                self.run_cycle(base_url, channel, options)
                if options["once"]:
                    return
                time.sleep(max(5, options["poll_seconds"]))

    def run_cycle(self, base_url, channel, options):
        now = timezone.now()
        contexts = fetch_upcoming_contexts(now, options["window_minutes"])
        candidates = [
            candidate
            for context in contexts
            for candidate in qualifying_candidates(
                context,
                gap_threshold=options["gap_threshold"],
                min_sources=options["min_sources"],
            )
        ]
        self.stdout.write(
            f"[{now:%Y-%m-%d %H:%M:%S}] "
            f"scanned {len(contexts)} upcoming games; {len(candidates)} qualifying markets"
        )

        if options["dry_run"]:
            for candidate in candidates:
                self.stdout.write(
                    f"  would analyze {candidate.sports_data_id} {candidate.market} "
                    f"{candidate.pick}: gap={candidate.combined_gap:+.1f}, "
                    f"sources={candidate.source_count}, start={candidate.game_start}"
                )
            return

        for candidate in candidates:
            try:
                alert, created = prepare_alert(candidate, channel)
            except Exception as exc:
                self.stderr.write(
                    self.style.ERROR(
                        f"Failed to prepare {candidate.sports_data_id} {candidate.market}: {exc}"
                    )
                )
                continue
            if created:
                self.stdout.write(
                    f"Queued alert {alert.pk}: {candidate.market} {candidate.pick} "
                    f"detected gap={alert.combined_gap:+.1f}"
                )

        refreshing = list(
            AutomatedPickAlert.objects.filter(
                status=AutomatedPickAlert.STATUS_REFRESHING,
            ).order_by("game_start", "sports_data_id", "market")
        )
        if refreshing:
            self.stdout.write(
                f"Refreshing source data for {len(refreshing)} queued market(s) before analysis."
            )
            try:
                ready = refresh_and_revalidate_alerts(
                    refreshing,
                    base_url,
                    gap_threshold=options["gap_threshold"],
                    min_sources=options["min_sources"],
                    window_minutes=options["window_minutes"],
                )
                self.stdout.write(
                    f"Refresh gate passed {len(ready)} of {len(refreshing)} queued market(s)."
                )
            except Exception as exc:
                self.stderr.write(
                    self.style.ERROR(
                        f"Refresh gate failed: {type(exc).__name__}: {exc}"
                    )
                )

        pending_ids = list(
            AutomatedPickAlert.objects.filter(
                status=AutomatedPickAlert.STATUS_ANALYZING,
            ).values_list("pk", flat=True)
        )
        for alert_id in pending_ids:
            alert = AutomatedPickAlert.objects.select_related("snapshot").get(pk=alert_id)
            try:
                result = process_alert(
                    alert,
                    score_threshold=options["score_threshold"],
                    min_successful_models=options["min_successful_models"],
                )
                score = f"{result.average_score:.2f}" if result.average_score is not None else "N/A"
                self.stdout.write(
                    f"Completed alert {result.pk}: status={result.status}, "
                    f"score={score}, models={result.successful_models}"
                )
            except Exception as exc:
                alert.status = AutomatedPickAlert.STATUS_FAILED
                alert.error_message = f"{type(exc).__name__}: {exc}"
                alert.completed_at = timezone.now()
                alert.save(update_fields=["status", "error_message", "completed_at"])
                self.stderr.write(
                    self.style.ERROR(f"Alert {alert.pk} failed: {alert.error_message}")
                )
