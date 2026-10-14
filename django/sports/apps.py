#!/usr/bin/env python3
from django.apps import AppConfig


class SportsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'sports'

    def ready(self):
        import os
        if os.environ.get("VSIN_CRON_ENABLED") in ("0", "false", "no") or os.environ.get("BETA_DISABLE_CRON") == "1":
            return
        try:
            from .vsin import start_background_vsin_scheduler
            start_background_vsin_scheduler()
        except Exception as exc:
            print(f"[vsin-app] Scheduler start warning: {exc}")
