#!/usr/bin/env python3
from django.apps import AppConfig


class SportsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'sports'

    def ready(self):
        try:
            from .vsin import start_background_vsin_scheduler
            start_background_vsin_scheduler()
        except Exception as exc:
            print(f"[vsin-app] Scheduler start warning: {exc}")
