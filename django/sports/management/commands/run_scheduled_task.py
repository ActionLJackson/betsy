"""
Management command to execute Betsy background tasks via Django tasks framework.
Usage:
    python manage.py run_scheduled_task run_all [--morning] [--dry-run] [--async]
    python manage.py run_scheduled_task check_alerts [--channel ai-service-plays] [--dry-run] [--async]
"""
from django.core.management.base import BaseCommand, CommandError
from sports.tasks import check_starting_soon_alerts_task, run_all_monitors_task


class Command(BaseCommand):
    help = "Run or enqueue Betsy background tasks (run_all monitors or check_starting_soon_alerts)"

    def add_arguments(self, parser):
        parser.add_argument(
            "task_name",
            type=str,
            choices=["run_all", "check_alerts"],
            help="Name of the background task to run.",
        )
        parser.add_argument(
            "--morning",
            action="store_true",
            help="Force morning seeding window for run_all task.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Dry run mode without posting alerts or executing writes.",
        )
        parser.add_argument(
            "--channel",
            default="ai-service-plays",
            help="Slack channel for check_alerts task.",
        )
        parser.add_argument(
            "--async",
            "--enqueue",
            dest="is_async",
            action="store_true",
            help="Enqueue task in background via django.tasks framework.",
        )

    def handle(self, *args, **options):
        task_name = options["task_name"]
        is_async = options["is_async"]
        dry_run = options["dry_run"]
        morning = options["morning"]
        channel = options["channel"]

        self.stdout.write(f"Executing task '{task_name}' (async={is_async}, dry_run={dry_run})...")

        if task_name == "run_all":
            if is_async:
                res = run_all_monitors_task.enqueue(force_morning=morning, dry_run=dry_run)
                self.stdout.write(self.style.SUCCESS(f"Task enqueued: id={res.id}, status={res.status}"))
            else:
                out = run_all_monitors_task.call(force_morning=morning, dry_run=dry_run)
                status = out.get("status")
                if status == "success":
                    self.stdout.write(self.style.SUCCESS(f"Task completed successfully: {out}"))
                else:
                    self.stdout.write(self.style.WARNING(f"Task completed with status: {status} ({out})"))

        elif task_name == "check_alerts":
            if is_async:
                res = check_starting_soon_alerts_task.enqueue(dry_run=dry_run, channel=channel)
                self.stdout.write(self.style.SUCCESS(f"Task enqueued: id={res.id}, status={res.status}"))
            else:
                out = check_starting_soon_alerts_task.call(dry_run=dry_run, channel=channel)
                status = out.get("status")
                if status == "success":
                    self.stdout.write(self.style.SUCCESS(f"Task completed successfully: {out}"))
                else:
                    self.stdout.write(self.style.WARNING(f"Task completed with status: {status} ({out})"))
