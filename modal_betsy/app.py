"""
modal_betsy/app.py
==================
Modular Modal application splitting Betsy's daily routine into isolated serverless
functions + a hardened Gunicorn Django web server.

Architecture:
  - 4 Cron Dispatchers (stays comfortably under Modal Starter's 5-cron limit):
      1. cron_morning_seeding     (7:00 AM ET)        -> fans out morning seeding, grading, housekeeping, reports
      2. cron_periodic_feeds      (every 15 min ET)   -> fans out all 10 data-feed workers in parallel
      3. cron_periodic_scanners   (every 15 min +4m)  -> fans out pre-kickoff & live edge alert scanners
      4. cron_hourly_maintenance  (:30 every hour)    -> targeted Pikkit backfill for unlinked upcoming games
  - 16 Dedicated Isolated Worker Functions (each owns one job, with its own timeout,
    container isolation, logs, and `max_containers=1` anti-overlap guard)
  - 1 Hardened Gunicorn Web Server (`web_server` on port 8001) running Django with
    DDoSProtectionMiddleware + WafSqlAndAiShieldMiddleware + IntelligentLoginBanMiddleware
    and optional Custom Domain TLS (`betsy.gpt-bet.com`) via GoDaddy CNAME.

Deploy:
    modal deploy modal_betsy/app.py

Run any individual worker on demand:
    modal run modal_betsy/app.py --job covers_periodic
    modal run modal_betsy/app.py --job morning
    modal run modal_betsy/app.py --job feeds
    modal run modal_betsy/app.py --job scanners
"""

from __future__ import annotations

import os
import subprocess
import sys

import modal

from modal_betsy.common import (
    APP_NAME,
    SECRET_NAME,
    VOLUME_NAME,
    build_base_image,
    build_web_image,
    ensure_db_dsn_env,
    run_repo_script,
)

app = modal.App(APP_NAME)
worker_image = build_base_image()
web_image = build_web_image()

betsy_secret = modal.Secret.from_name(SECRET_NAME)
state_volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)

_ENABLE_CUSTOM_DOMAIN = os.environ.get("ENABLE_MODAL_CUSTOM_DOMAIN", "0").strip().lower() in (
    "1",
    "true",
    "yes",
)
_CUSTOM_DOMAINS = (
    [
        d.strip()
        for d in os.environ.get("MODAL_CUSTOM_DOMAINS", "betsy.gpt-bet.com").split(",")
        if d.strip()
    ]
    if _ENABLE_CUSTOM_DOMAIN
    else None
)
_WEB_MIN_CONTAINERS = int(os.environ.get("MODAL_WEB_MIN_CONTAINERS", "0"))

# ===========================================================================
# 1. MORNING SEEDING, GRADING, HOUSEKEEPING & REPORTS WORKERS (7:00 AM ET)
# ===========================================================================


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=300,
    max_containers=1,
    retries=1,
)
def job_covers_morning(dry_run: bool = False) -> dict:
    """Seeds upcoming games & pre-game Normal/Top-10% consensus splits from Covers.com (6-day window)."""
    args = ["--days", "6"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("update_covers.py", args=args, timeout_sec=240, heartbeat_keys=("covers",))


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=300,
    max_containers=1,
    retries=1,
)
def job_action_network_morning(dry_run: bool = False) -> dict:
    """Seeds Soccer/Tennis/UFC matchups & T-0 splits from Action Network (4-day window)."""
    args = ["--days", "4"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("update_action_network.py", args=args, timeout_sec=240, heartbeat_keys=("action",))


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=660,
    max_containers=1,
)
def job_pikkit_today(dry_run: bool = False) -> dict:
    """Pulls today's Pikkit events and links them (UPDATE-only per Golden Ingestion Rule)."""
    args = ["--refresh-list"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("pikkit_get_today.py", args=args, timeout_sec=600, heartbeat_keys=("pk",))


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=360,
    max_containers=1,
)
def job_morning_grading(dry_run: bool = False) -> dict:
    """Finalizes yesterday's scores and grades settled games + Pikkit props on Primary Postgres."""
    args = ["--yesterday", "--no-agy"]
    if dry_run:
        args.append("--dry-run")
    score_res = run_repo_script("update_live_scores.py", args=args, timeout_sec=260)

    prop_res = {"ok": True, "skipped": dry_run}
    if not dry_run:
        try:
            import psycopg2
            from ingest_and_backtest_pikkit_props import grade_pikkit_props_via_espn

            dsn = os.environ.get("SPORTS_DB_DSN") or os.environ.get("DATABASE_URL")
            if dsn:
                with psycopg2.connect(dsn, connect_timeout=10) as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT pg_is_in_recovery();")
                        if not bool((cur.fetchone() or [False])[0]):
                            grade_pikkit_props_via_espn(conn)
                prop_res = {"ok": True, "graded": True}
        except Exception as exc:
            prop_res = {"ok": False, "error": str(exc)}
    return {"scores": score_res, "pikkit_props": prop_res}


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=300,
    max_containers=1,
)
def job_morning_housekeeping() -> dict:
    """Archives unlinked tennis rows, stale split snapshots, and rotates search partitions."""
    results = {
        "archive_unlinked_tennis": run_repo_script("archive_unlinked_tennis.py", timeout_sec=90),
        "setup_active_search_partition": run_repo_script(
            "migrations/setup_active_search_partition.py", timeout_sec=90
        ),
    }
    return results


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=360,
    max_containers=1,
)
def job_morning_reports(dry_run: bool = False) -> dict:
    """Sends morning Slack recap reports & Daily CBB Quant Research Nugget."""
    wd_args = ["--cron", "--force-morning-reports"]
    if dry_run:
        wd_args.append("--dry-run")
    nugget_args = [] if dry_run else ["--post-slack"]
    return {
        "web_watchdog_morning": run_repo_script("betsy_web_watchdog.py", args=wd_args, timeout_sec=150),
        "cbb_daily_nugget": run_repo_script("cbb_daily_nugget_agent.py", args=nugget_args, timeout_sec=180),
    }


# ===========================================================================
# 2. PERIODIC 15-MINUTE DATA FEED WORKERS
# ===========================================================================


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=300,
    max_containers=1,
)
def job_live_scores(dry_run: bool = False) -> dict:
    """Syncs live scores, game clocks, and start times (--no-agy for stateless API-only Modal run)."""
    args = ["--sync-all", "--today", "--no-agy"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("update_live_scores.py", args=args, timeout_sec=240)


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=240,
    max_containers=1,
)
def job_covers_periodic(dry_run: bool = False) -> dict:
    """Refreshes Covers Normal/Top-10% consensus splits and live 'Trending to' totals."""
    args = ["--days", "4"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("update_covers.py", args=args, timeout_sec=200, heartbeat_keys=("covers",))


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=240,
    max_containers=1,
)
def job_action_network_periodic(dry_run: bool = False) -> dict:
    """Refreshes Action Network Soccer/Tennis/UFC splits and T-0 frozen lines."""
    args = ["--days", "2"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("update_action_network.py", args=args, timeout_sec=200, heartbeat_keys=("action",))


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=240,
    max_containers=1,
)
def job_sbd_monitor() -> dict:
    """Refreshes SportsBettingDime consensus splits and SBD IDs."""
    return run_repo_script(
        "monitor_sbd_all.py",
        args=["--within-minutes", "1000"],
        timeout_sec=200,
        heartbeat_keys=("sbd",),
    )


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=240,
    max_containers=1,
)
def job_playerprops() -> dict:
    """Refreshes PlayerProps.ai public splits and resolves 12:00 AM placeholder start times."""
    return run_repo_script(
        "update_playerprops_splits.py",
        args=["--days", "3"],
        timeout_sec=200,
        heartbeat_keys=("pp",),
    )


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=240,
    max_containers=1,
)
def job_sicscore() -> dict:
    """Updates SICScore team health grades and gametime injury metrics."""
    return run_repo_script("update_sicscore_gametime.py", timeout_sec=200)


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=240,
    max_containers=1,
)
def job_covers_referees() -> dict:
    """Syncs Covers NBA/NFL referee stats and crew assignments."""
    return run_repo_script("update_covers_referees.py", timeout_sec=180)


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=240,
    max_containers=1,
)
def job_dk_props(dry_run: bool = False) -> dict:
    """Syncs DraftKings prop differentials and Pikkit prop splits."""
    args = ["--max-requests", "8"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("update_dk_prop_splits.py", args=args, timeout_sec=200)


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=660,
    max_containers=1,
)
def job_pikkit_refresh() -> dict:
    """Rate-limited Pikkit targeted event refresh for games starting within 90 minutes."""
    return run_repo_script(
        "pikkit_refresh_event.py",
        args=["--all-open", "--within-minutes", "90"],
        timeout_sec=600,
        heartbeat_keys=("pk",),
    )


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=420,
    max_containers=1,
)
def job_chao_monitor(dry_run: bool = False) -> dict:
    """Scrapes Dr. Chao official picks and runs the AI evaluation pipeline."""
    args = ["--scrape"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("monitor_chao.py", args=args, timeout_sec=360)


# ===========================================================================
# 3. ALERT & LIVE EDGE SCANNER WORKERS (OFFSET +4m AFTER FEEDS)
# ===========================================================================


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=360,
    max_containers=1,
)
def job_starting_soon_alerts(dry_run: bool = False) -> dict:
    """Evaluates pre-kickoff decision trees & model predictions for games <45m to start."""
    args = ["--dry-run"] if dry_run else []
    return run_repo_script("check_starting_soon_alerts.py", args=args, timeout_sec=300)


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=300,
    max_containers=1,
)
def job_prop_and_ref_scanners(dry_run: bool = False) -> dict:
    """Runs #ref-ai-totals, #goldmine-props, and #propawinnabaego alert scanners."""
    args = ["--dry-run"] if dry_run else []
    return {
        "ref_ai_totals": run_repo_script("check_ref_ai_totals.py", args=args, timeout_sec=90),
        "goldmine_props": run_repo_script("check_goldmine_props.py", args=args, timeout_sec=90),
        "propawinnabaego": run_repo_script("check_propawinnabaego.py", args=args, timeout_sec=90),
    }


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=240,
    max_containers=1,
)
def job_live_edge_scanners(dry_run: bool = False) -> dict:
    """Runs NBA shot-quality & NHL intermission live edge scanners."""
    args = ["--dry-run"] if dry_run else []
    return {
        "nba_live_scanner": run_repo_script("betsy_nba_live_scanner.py", args=args, timeout_sec=110),
        "nhl_live_scanner": run_repo_script("betsy_nhl_live_scanner.py", args=args, timeout_sec=110),
    }


# ===========================================================================
# 4. HOURLY MAINTENANCE WORKER
# ===========================================================================


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    timeout=240,
    max_containers=1,
)
def job_pikkit_backfill(dry_run: bool = False) -> dict:
    """Targeted search backfill linking unlinked major-sport games starting within 4 hours."""
    args = [
        "--upcoming-hours", "4",
        "--sport", "CFB,NFL,MLB,NHL,NBA,WNBA,CBB",
        "--delay", "10.0",
        "--limit", "6",
    ]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("pikkit_backfill_search.py", args=args, timeout_sec=200)


# ===========================================================================
# 5. SCHEDULED CRON DISPATCHERS (4 CRONS TOTAL — FITS MODAL STARTER'S 5-CRON CAP)
# ===========================================================================


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    schedule=modal.Cron("0 7 * * *", timezone="America/New_York"),
    timeout=900,
    max_containers=1,
)
def cron_morning_seeding(dry_run: bool = False) -> dict:
    """7:00 AM ET: Fans out all morning seeding, grading, housekeeping, and report workers."""
    handles = {
        "covers_morning": job_covers_morning.spawn(dry_run=dry_run),
        "action_network_morning": job_action_network_morning.spawn(dry_run=dry_run),
        "pikkit_today": job_pikkit_today.spawn(dry_run=dry_run),
        "morning_grading": job_morning_grading.spawn(dry_run=dry_run),
        "morning_housekeeping": job_morning_housekeeping.spawn(),
    }
    # Wait for morning grading before triggering Slack recap reports
    grading_result = handles["morning_grading"].get()
    reports_handle = job_morning_reports.spawn(dry_run=dry_run)
    return {
        "spawned": list(handles.keys()) + ["morning_reports"],
        "grading": grading_result,
        "reports_call_id": reports_handle.object_id,
    }


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    schedule=modal.Cron("*/15 * * * *", timezone="America/New_York"),
    timeout=120,
    max_containers=1,
)
def cron_periodic_feeds(dry_run: bool = False) -> dict:
    """Every 15 min ET: Spawns all 10 data-feed workers concurrently in isolated containers."""
    spawned = {
        "live_scores": job_live_scores.spawn(dry_run=dry_run).object_id,
        "covers_periodic": job_covers_periodic.spawn(dry_run=dry_run).object_id,
        "action_network_periodic": job_action_network_periodic.spawn(dry_run=dry_run).object_id,
        "sbd_monitor": job_sbd_monitor.spawn().object_id,
        "playerprops": job_playerprops.spawn().object_id,
        "sicscore": job_sicscore.spawn().object_id,
        "covers_referees": job_covers_referees.spawn().object_id,
        "dk_props": job_dk_props.spawn(dry_run=dry_run).object_id,
        "pikkit_refresh": job_pikkit_refresh.spawn().object_id,
        "chao_monitor": job_chao_monitor.spawn(dry_run=dry_run).object_id,
    }
    print(f"✅ [cron_periodic_feeds] Spawned {len(spawned)} isolated Modal workers.", flush=True)
    return spawned


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    schedule=modal.Cron("4,19,34,49 * * * *", timezone="America/New_York"),
    timeout=120,
    max_containers=1,
)
def cron_periodic_scanners(dry_run: bool = False) -> dict:
    """Every 15 min (+4m offset): Spawns pre-kickoff and live edge scanners after fresh feeds land."""
    spawned = {
        "starting_soon_alerts": job_starting_soon_alerts.spawn(dry_run=dry_run).object_id,
        "prop_and_ref_scanners": job_prop_and_ref_scanners.spawn(dry_run=dry_run).object_id,
        "live_edge_scanners": job_live_edge_scanners.spawn(dry_run=dry_run).object_id,
    }
    print(f"✅ [cron_periodic_scanners] Spawned {len(spawned)} isolated scanner workers.", flush=True)
    return spawned


@app.function(
    image=worker_image,
    secrets=[betsy_secret],
    schedule=modal.Cron("30 * * * *", timezone="America/New_York"),
    timeout=120,
    max_containers=1,
)
def cron_hourly_maintenance(dry_run: bool = False) -> dict:
    """Hourly at :30 ET: Backfills unlinked upcoming major-sport games on Pikkit."""
    call = job_pikkit_backfill.spawn(dry_run=dry_run)
    return {"pikkit_backfill": call.object_id}


# ===========================================================================
# 6. HARDENED GUNICORN WEB SERVER (STATELESS EPHEMERAL CONTAINERS, ZERO SSH)
# ===========================================================================


@app.function(
    image=web_image,
    secrets=[betsy_secret],
    volumes={"/vol/state": state_volume},
    cpu=2.0,
    memory=2048,
    min_containers=_WEB_MIN_CONTAINERS,
    max_containers=5,
    scaledown_window=300,
)
@modal.concurrent(max_inputs=64)
@modal.web_server(
    8001,
    startup_timeout=45.0,
    custom_domains=_CUSTOM_DOMAINS,
)
def web_server():
    """
    Runs Betsy Django behind hardened Gunicorn inside ephemeral Modal containers
    with automatic HTTPS/TLS termination, DDoSProtectionMiddleware,
    WafSqlAndAiShieldMiddleware (SQLi + AI prompt-injection + exploit bot blocking),
    and IntelligentLoginBanMiddleware + django-axes.
    """
    env = ensure_db_dsn_env(dict(os.environ))
    env["BETSY_ENV"] = "production"
    env["DJANGO_DEBUG"] = "0"
    env["DISABLE_VSIN_BACKGROUND_CRON"] = "1"
    env["DJANGO_SETTINGS_MODULE"] = "myproject.settings"
    env["PYTHONPATH"] = "/app:/app/django"

    cmd = [
        sys.executable,
        "-m",
        "gunicorn",
        "myproject.wsgi:application",
        "--chdir", "/app/django",
        "--bind", "0.0.0.0:8001",
        "--workers", os.environ.get("GUNICORN_WORKERS", "3"),
        "--threads", os.environ.get("GUNICORN_THREADS", "4"),
        "--worker-class", "gthread",
        "--timeout", "60",
        "--graceful-timeout", "25",
        "--keep-alive", "5",
        "--max-requests", "1000",
        "--max-requests-jitter", "100",
        "--limit-request-line", "4094",
        "--limit-request-fields", "80",
        "--limit-request-field_size", "8190",
        "--access-logfile", "-",
        "--error-logfile", "-",
    ]
    subprocess.Popen(cmd, cwd="/app/django", env=env)


# ===========================================================================
# 7. ON-DEMAND CLI ENTRYPOINT
# ===========================================================================

_JOB_REGISTRY = {
    "morning": cron_morning_seeding,
    "feeds": cron_periodic_feeds,
    "scanners": cron_periodic_scanners,
    "hourly": cron_hourly_maintenance,
    "covers_morning": job_covers_morning,
    "action_morning": job_action_network_morning,
    "pikkit_today": job_pikkit_today,
    "grading": job_morning_grading,
    "housekeeping": job_morning_housekeeping,
    "reports": job_morning_reports,
    "live_scores": job_live_scores,
    "covers_periodic": job_covers_periodic,
    "action_periodic": job_action_network_periodic,
    "sbd": job_sbd_monitor,
    "playerprops": job_playerprops,
    "sicscore": job_sicscore,
    "referees": job_covers_referees,
    "dk_props": job_dk_props,
    "pikkit_refresh": job_pikkit_refresh,
    "chao": job_chao_monitor,
    "alerts": job_starting_soon_alerts,
    "prop_scanners": job_prop_and_ref_scanners,
    "live_scanners": job_live_edge_scanners,
    "pikkit_backfill": job_pikkit_backfill,
}

_DRY_RUN_CAPABLE = frozenset({
    "morning",
    "feeds",
    "scanners",
    "hourly",
    "covers_morning",
    "action_morning",
    "pikkit_today",
    "grading",
    "reports",
    "live_scores",
    "covers_periodic",
    "action_periodic",
    "dk_props",
    "chao",
    "alerts",
    "prop_scanners",
    "live_scanners",
    "pikkit_backfill",
})


@app.local_entrypoint()
def main(job: str = "feeds", dry_run: bool = False):
    """Run any Betsy Modal job or dispatcher immediately from the CLI."""
    fn = _JOB_REGISTRY.get(job)
    if fn is None:
        valid = ", ".join(sorted(_JOB_REGISTRY.keys()))
        raise ValueError(f"Unknown job '{job}'. Valid choices: {valid}")
    if job in _DRY_RUN_CAPABLE:
        result = fn.remote(dry_run=dry_run)
    else:
        result = fn.remote()
    print(result)
