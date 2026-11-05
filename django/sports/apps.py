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

        try:
            import subprocess
            import sys
            from pathlib import Path
            if sys.platform.startswith("linux"):
                repo_dir = Path(__file__).resolve().parent.parent.parent
                ts_script = repo_dir / "setup_tailscale.py"
                if ts_script.is_file():
                    subprocess.Popen(
                        [sys.executable, str(ts_script)],
                        cwd=str(repo_dir),
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
        except Exception as exc:
            print(f"[tailscale-app] Bootstrap warning: {exc}")
