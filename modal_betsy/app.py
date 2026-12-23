"""
modal_betsy/app.py
==================
Modular Modal application splitting Betsy's daily routine into isolated serverless
functions + a ZERO-PUBLIC-EXPOSURE private Tailscale-only Django portal.

Architecture:
  - 5 Cron Dispatchers (uses Modal Starter's 5-cron cap):
      1. cron_morning_seeding     (7:00 AM ET)        -> fans out morning seeding, grading, housekeeping, reports
      2. cron_periodic_feeds      (every 15 min ET)   -> fans out all 12 data-feed workers in parallel
      3. cron_periodic_scanners   (every 15 min +4m)  -> fans out pre-kickoff, live edge, prop AI, and Polymarket scanners
      4. cron_hourly_maintenance  (:30 every hour)    -> Pikkit backfill, hourly Pikkit refresh, and web watchdog
      5. cron_overnight_backfill  (3:00 AM ET)        -> quiet past-7-day backfill for scores, Covers, Action, and Pikkit
  - Isolated Worker Functions (each owns one job, with its own timeout,
    container isolation, logs, and `max_containers=1` anti-overlap guard)
  - ZERO Public Web Endpoints (no `@modal.web_server`, no `@modal.fastapi_endpoint`,
    no Cloudflare, no public `.modal.run` URL):
      * `TailscalePortal` (`@app.cls`): Optional always-on private Tailscale container
        (`MODAL_TAILSCALE_ALWAYS_ON=1` -> `min_containers=1`) serving Django exclusively
        over your WireGuard tailnet via `tailscale serve`.
      * `job_tailscale_portal`: On-demand private Tailscale portal (`$0 idle` when off).
        Launch whenever you want to dig deeper into a Slack alert:
          modal run modal_betsy/app.py --job portal --minutes 120

Deploy (zero public endpoints):
    modal deploy modal_betsy/app.py

Deploy with always-on private Tailscale portal (~$12-20/mo, within Modal $30 free credits):
    MODAL_TAILSCALE_ALWAYS_ON=1 modal deploy modal_betsy/app.py

Run any individual worker or on-demand portal:
    modal run modal_betsy/app.py --job portal --minutes 120
    modal run modal_betsy/app.py --job portal_status
    modal run modal_betsy/app.py --job covers_periodic
    modal run modal_betsy/app.py --job morning
    modal run modal_betsy/app.py --job feeds
    modal run modal_betsy/app.py --job scanners
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from pathlib import Path

import modal

from modal_betsy.common import (
    AGENT_AUTH_VOLUME_NAME,
    APP_NAME,
    GIT_BRANCH,
    GIT_VOLUME_NAME,
    REPO_ROOT,
    SECRET_NAME,
    VOLUME_NAME,
    build_base_image,
    build_tailscale_web_image,
    register_agent_auth_volume,
    register_git_volume,
    register_state_volume,
    run_repo_script,
)

app = modal.App(APP_NAME)
worker_image = build_base_image()
tailscale_web_image = build_tailscale_web_image()

betsy_secret = modal.Secret.from_name(SECRET_NAME)
MODAL_EXTRA_SECRET_NAME = os.environ.get("MODAL_BETSY_EXTRA_SECRET_NAME", "betsy-modal-secrets")
betsy_modal_secret = modal.Secret.from_name(MODAL_EXTRA_SECRET_NAME)
_WORKER_SECRETS = [betsy_modal_secret, betsy_secret]
state_volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)
git_volume = modal.Volume.from_name(GIT_VOLUME_NAME, create_if_missing=True)
agent_auth_volume = modal.Volume.from_name(AGENT_AUTH_VOLUME_NAME, create_if_missing=True)
register_state_volume(state_volume)
register_git_volume(git_volume)
register_agent_auth_volume(agent_auth_volume)
_WORKER_VOLUMES = {
    "/vol/state": state_volume,
    "/vol/git": git_volume,
    "/vol/agent-auth": agent_auth_volume,
}

_TAILSCALE_ALWAYS_ON = (
    1
    if os.environ.get("MODAL_TAILSCALE_ALWAYS_ON", "0").strip().lower() in ("1", "true", "yes")
    else 0
)

# ===========================================================================
# 1. MORNING SEEDING, GRADING, HOUSEKEEPING & REPORTS WORKERS (7:00 AM ET)
# ===========================================================================


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=300,
    max_containers=1,
)
def job_covers_periodic(dry_run: bool = False) -> dict:
    """Refreshes Covers Normal/Top-10% consensus splits and live 'Trending to' totals."""
    args = ["--days", "4"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("update_covers.py", args=args, timeout_sec=260, heartbeat_keys=("covers",))


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=240,
    max_containers=1,
)
def job_sicscore() -> dict:
    """Updates SICScore team health grades and gametime injury metrics."""
    return run_repo_script("update_sicscore_gametime.py", timeout_sec=200)


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=240,
    max_containers=1,
)
def job_covers_referees() -> dict:
    """Syncs Covers NBA/NFL referee stats and crew assignments."""
    return run_repo_script("update_covers_referees.py", timeout_sec=180)


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=420,
    max_containers=1,
)
def job_chao_monitor(dry_run: bool = False) -> dict:
    """Scrapes Dr. Chao official picks and runs the AI evaluation pipeline."""
    args = ["--scrape"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("monitor_chao.py", args=args, timeout_sec=360)


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=420,
    max_containers=1,
)
def job_vsin_blogs(only: str = "all", force: bool = False, dry_run: bool = False) -> dict:
    """Runs VSiN capper blog monitors (JD NHL, Zach Cohen NBA, Nigel Seeley Soccer, Mike Somich Horse Racing) using saved vsin_cookies.pkl."""
    args = ["--only", only]
    if force:
        args.append("--force")
    if dry_run:
        args.append("--dry-run")
    return run_repo_script(
        "monitor_vsin_blogs.py",
        args=args,
        timeout_sec=360,
        commit_state=(not dry_run),
    )


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=240,
    max_containers=1,
)
def job_exchange_orderbooks(dry_run: bool = False) -> dict:
    """Tracks 2h->T0 multi-exchange orderbooks & sharp sportsbooks into research.*."""
    args = ["--window-minutes", "125", "--min-cash-usd", "0"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("update_exchange_orderbooks.py", args=args, timeout_sec=180)


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=240,
    max_containers=1,
)
def job_sharpapi_splits(dry_run: bool = False) -> dict:
    """Updates SharpAPI odds, juice, and live in-play lines using SHARP_API_KEY."""
    args = ["--odds-only"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("update_sharpapi_splits.py", args=args, timeout_sec=180)


# ===========================================================================
# 3. ALERT & LIVE EDGE SCANNER WORKERS (OFFSET +4m AFTER FEEDS)
# ===========================================================================


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=360,
    max_containers=1,
)
def job_starting_soon_alerts(dry_run: bool = False) -> dict:
    """Evaluates pre-kickoff decision trees & model predictions for games <45m to start."""
    args = ["--dry-run"] if dry_run else []
    return run_repo_script("check_starting_soon_alerts.py", args=args, timeout_sec=300)


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=240,
    max_containers=1,
)
def job_polymarket_autobet(dry_run: bool = False, window_minutes: int = 120) -> dict:
    """
    Deterministic Polymarket CLOB auto-better ($25 base 1u, $50 2u JD/Chao boost,
    DT AI >= 6.0 PLAY / < 4.0 FADE, defaults to PAPER mode unless POLY_LIVE_TRADING=1).
    """
    args = ["--window-minutes", str(window_minutes)]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("polymarket_autobetter.py", args=args, timeout_sec=180)


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=300,
    max_containers=1,
)
def job_prop_ai_scorer(dry_run: bool = False) -> dict:
    """Runs OpenAI + Claude AI scoring for upcoming curated player props."""
    args = ["--sync-only", "--run-ai", "--ai-limit", "3"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("update_dk_prop_splits.py", args=args, timeout_sec=240)


# ===========================================================================
# 4. HOURLY MAINTENANCE WORKER
# ===========================================================================


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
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


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=180,
    max_containers=1,
)
def job_web_watchdog(dry_run: bool = False) -> dict:
    """Runs periodic Betsy web & pipeline health watchdog checks."""
    args = ["--cron"]
    if dry_run:
        args.append("--dry-run")
    return run_repo_script("betsy_web_watchdog.py", args=args, timeout_sec=120)


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=1200,
    max_containers=1,
)
def job_overnight_backfill(days: int = 7, dry_run: bool = False) -> dict:
    """Quiet 3:00 AM ET overnight recovery: backfills missing scores, grades, Covers, Action Network, and Pikkit links."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    today_et = datetime.now(ZoneInfo("America/New_York")).date()
    min_date = (today_et - timedelta(days=days)).isoformat()
    max_date = (today_et - timedelta(days=1)).isoformat()

    results: dict = {}
    cov_args = ["--days", str(days)] + (["--dry-run"] if dry_run else [])
    results["missing_covers_and_scores"] = run_repo_script(
        "backfill_missing_covers.py", args=cov_args, timeout_sec=300
    )

    if dry_run:
        results["covers_consensus"] = {"ok": True, "skipped": True, "reason": "dry_run"}
        results["action_network"] = {"ok": True, "skipped": True, "reason": "dry_run"}
    else:
        results["covers_consensus"] = run_repo_script(
            "backfill_covers_consensus.py",
            args=[
                "--min-date", min_date,
                "--max-date", max_date,
                "--sleep-min", "1.5",
                "--sleep-max", "2.5",
                "--max-tasks", "25",
            ],
            timeout_sec=240,
        )
        results["action_network"] = run_repo_script(
            "backfill_action_network.py",
            args=[
                "--min-date", min_date,
                "--max-date", max_date,
                "--sleep-min", "1.0",
                "--sleep-max", "2.0",
                "--max-tasks", "25",
            ],
            timeout_sec=240,
        )

    pikkit_results = {}
    for offset in (1, 2, 3):
        day_str = (today_et - timedelta(days=offset)).isoformat()
        pk_args = [
            "--date", day_str,
            "--include-final",
            "--delay", "8.0",
            "--limit", "6",
        ]
        if dry_run:
            pk_args.append("--dry-run")
        pikkit_results[day_str] = run_repo_script(
            "pikkit_backfill_search.py", args=pk_args, timeout_sec=240
        )
    results["pikkit_recent_days"] = pikkit_results
    return results


# ===========================================================================
# 5. SCHEDULED CRON DISPATCHERS (5 CRONS TOTAL — FITS MODAL STARTER'S 5-CRON CAP)
# ===========================================================================


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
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
    secrets=_WORKER_SECRETS,
    schedule=modal.Cron("*/15 * * * *", timezone="America/New_York"),
    timeout=120,
    max_containers=1,
)
def cron_periodic_feeds(dry_run: bool = False) -> dict:
    """Every 15 min ET: Spawns all 13 data-feed workers concurrently in isolated containers."""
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
        "vsin_blogs": job_vsin_blogs.spawn(dry_run=dry_run).object_id,
        "exchange_orderbooks": job_exchange_orderbooks.spawn(dry_run=dry_run).object_id,
        "sharpapi_splits": job_sharpapi_splits.spawn(dry_run=dry_run).object_id,
    }
    print(f"✅ [cron_periodic_feeds] Spawned {len(spawned)} isolated Modal workers.", flush=True)
    return spawned


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    schedule=modal.Cron("4,19,34,49 * * * *", timezone="America/New_York"),
    timeout=120,
    max_containers=1,
)
def cron_periodic_scanners(dry_run: bool = False) -> dict:
    """Every 15 min (+4m offset): Spawns pre-kickoff, live edge, prop AI, and Polymarket scanners after fresh feeds land."""
    spawned = {
        "starting_soon_alerts": job_starting_soon_alerts.spawn(dry_run=dry_run).object_id,
        "prop_and_ref_scanners": job_prop_and_ref_scanners.spawn(dry_run=dry_run).object_id,
        "live_edge_scanners": job_live_edge_scanners.spawn(dry_run=dry_run).object_id,
        "polymarket_autobet": job_polymarket_autobet.spawn(dry_run=dry_run).object_id,
        "prop_ai_scorer": job_prop_ai_scorer.spawn(dry_run=dry_run).object_id,
    }
    print(f"✅ [cron_periodic_scanners] Spawned {len(spawned)} isolated scanner workers.", flush=True)
    return spawned


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    schedule=modal.Cron("30 * * * *", timezone="America/New_York"),
    timeout=120,
    max_containers=1,
)
def cron_hourly_maintenance(dry_run: bool = False) -> dict:
    """Hourly at :30 ET: Backfills unlinked games, refreshes Pikkit today list, and runs web watchdog."""
    spawned = {
        "pikkit_backfill": job_pikkit_backfill.spawn(dry_run=dry_run).object_id,
        "pikkit_today": job_pikkit_today.spawn(dry_run=dry_run).object_id,
        "web_watchdog": job_web_watchdog.spawn(dry_run=dry_run).object_id,
    }
    print(f"✅ [cron_hourly_maintenance] Spawned {len(spawned)} hourly maintenance workers.", flush=True)
    return spawned


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    schedule=modal.Cron("0 3 * * *", timezone="America/New_York"),
    timeout=120,
    max_containers=1,
)
def cron_overnight_backfill(dry_run: bool = False) -> dict:
    """Daily at 3:00 AM ET: Quietly backfills missing scores, grades, and splits from the past 7 days."""
    call = job_overnight_backfill.spawn(days=7, dry_run=dry_run)
    return {"overnight_backfill": call.object_id}


# ===========================================================================
# 6. PRIVATE TAILSCALE-ONLY DJANGO PORTAL (ZERO PUBLIC INTERNET EXPOSURE)
# ===========================================================================


@app.cls(
    image=tailscale_web_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    cpu=0.5,
    memory=1024,
    min_containers=_TAILSCALE_ALWAYS_ON,
    max_containers=1,
    scaledown_window=300,
)
class TailscalePortal:
    """
    Private Tailscale-only Django portal with ZERO public Modal endpoints.
    Deploy with `MODAL_TAILSCALE_ALWAYS_ON=1 modal deploy modal_betsy/app.py`
    to keep 1 private Tailnet container always reachable for 1-tap Slack links.
    """

    @modal.enter()
    def start_portal(self):
        from modal_betsy.tailscale_portal import TailscaleDjangoPortal

        self._portal = TailscaleDjangoPortal(enable_django=True, enable_git_server=True)
        self._info = self._portal.start(git_volume=git_volume, state_volume=state_volume)

    @modal.method()
    def status(self) -> dict:
        healthy = bool(getattr(self, "_portal", None) and self._portal.is_healthy())
        return {**getattr(self, "_info", {}), "healthy": healthy}

    @modal.exit()
    def stop_portal(self):
        portal = getattr(self, "_portal", None)
        if portal is not None:
            portal.stop()


@app.function(
    image=tailscale_web_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    cpu=0.5,
    memory=1024,
    timeout=86400,
    max_containers=1,
)
def job_tailscale_portal(minutes: int = 120, hostname: str = "") -> dict:
    """
    On-demand private Tailscale Django + Git portal ($0 idle when stopped, ZERO public URL).
    Run via: `modal run modal_betsy/app.py --job portal --minutes 120`
    """
    from modal_betsy.tailscale_portal import TailscaleDjangoPortal

    clamped_minutes = max(1, min(int(minutes), 1435))
    portal = TailscaleDjangoPortal(
        hostname=hostname or None,
        enable_django=True,
        enable_git_server=True,
    )
    info = portal.start(git_volume=git_volume, state_volume=state_volume)
    if not info.get("running"):
        return info

    deadline = time.monotonic() + (clamped_minutes * 60)
    print(
        f"🕒 [tailscale_portal] Private portal open for up to {clamped_minutes} min "
        f"(Ctrl-C to close early and disconnect from Tailscale).",
        flush=True,
    )
    try:
        while time.monotonic() < deadline:
            if not portal.is_healthy():
                info["stopped_reason"] = "process_exited"
                break
            time.sleep(5)
        else:
            info["stopped_reason"] = "duration_elapsed"
    finally:
        portal.stop()
        print("🔒 [tailscale_portal] Portal closed and logged out of Tailscale.", flush=True)
    return info


# ===========================================================================
# 7. PRIVATE MODAL GIT SERVER & VOLUME SYNC (ZERO PUBLIC INTERNET EXPOSURE)
# ===========================================================================


@app.function(
    image=worker_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    timeout=300,
    max_containers=1,
)
def job_git_receive_bundle(bundle_bytes: bytes, branch: str = GIT_BRANCH, force: bool = False) -> dict:
    """
    Receives a git bundle over Modal's authenticated gRPC API, updates `/vol/git/betsy.git`
    on the persistent `betsy-git-repos` Modal Volume, and commits the volume so all workers
    immediately see the new commits.
    """
    from modal_betsy.git_server import apply_git_bundle

    git_volume.reload()
    status = apply_git_bundle(bundle_bytes, branch=branch, force=force)
    git_volume.commit()
    print(
        f"✅ [modal-git] Updated /vol/git/betsy.git ({branch} -> {status.get('short_sha')}: "
        f"{status.get('subject')}) and committed Modal Volume.",
        flush=True,
    )
    return status


@app.function(
    image=worker_image,
    volumes=_WORKER_VOLUMES,
    timeout=60,
)
def job_git_status(branch: str = GIT_BRANCH) -> dict:
    """Returns current HEAD commit metadata for `/vol/git/betsy.git` on Modal Volume."""
    from modal_betsy.git_server import get_repo_status

    git_volume.reload()
    return get_repo_status(branch=branch)


@app.function(
    image=tailscale_web_image,
    secrets=_WORKER_SECRETS,
    volumes=_WORKER_VOLUMES,
    cpu=0.25,
    memory=512,
    timeout=86400,
    max_containers=1,
)
def job_git_server(minutes: int = 120, hostname: str = "betsy-git") -> dict:
    """
    Dedicated on-demand Tailscale-only Git Smart HTTP server (ZERO public internet exposure).
    Run via: `modal run modal_betsy/app.py --job git_server --minutes 120`
    """
    from modal_betsy.tailscale_portal import TailscaleDjangoPortal

    clamped_minutes = max(1, min(int(minutes), 1435))
    portal = TailscaleDjangoPortal(
        hostname=hostname or "betsy-git",
        enable_django=False,
        enable_git_server=True,
    )
    info = portal.start(git_volume=git_volume)
    if not info.get("running"):
        return info

    deadline = time.monotonic() + (clamped_minutes * 60)
    print(
        f"🕒 [modal-git] Private Tailscale Git server open for up to {clamped_minutes} min "
        f"(Ctrl-C to stop).",
        flush=True,
    )
    try:
        while time.monotonic() < deadline:
            if not portal.is_healthy():
                info["stopped_reason"] = "process_exited"
                break
            time.sleep(5)
        else:
            info["stopped_reason"] = "duration_elapsed"
    finally:
        portal.stop()
        print("🔒 [modal-git] Git server closed and logged out of Tailscale.", flush=True)
    return info


# ===========================================================================
# 8. ON-DEMAND CLI ENTRYPOINT
# ===========================================================================

_JOB_REGISTRY = {
    "morning": cron_morning_seeding,
    "feeds": cron_periodic_feeds,
    "scanners": cron_periodic_scanners,
    "hourly": cron_hourly_maintenance,
    "overnight": cron_overnight_backfill,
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
    "vsin_blogs": job_vsin_blogs,
    "exchange_orderbooks": job_exchange_orderbooks,
    "sharpapi": job_sharpapi_splits,
    "alerts": job_starting_soon_alerts,
    "prop_scanners": job_prop_and_ref_scanners,
    "live_scanners": job_live_edge_scanners,
    "polymarket_autobet": job_polymarket_autobet,
    "prop_ai": job_prop_ai_scorer,
    "pikkit_backfill": job_pikkit_backfill,
    "web_watchdog": job_web_watchdog,
    "overnight_backfill": job_overnight_backfill,
    "portal": job_tailscale_portal,
    "git_server": job_git_server,
    "git_status": job_git_status,
}

_DRY_RUN_CAPABLE = frozenset({
    "morning",
    "feeds",
    "scanners",
    "hourly",
    "overnight",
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
    "vsin_blogs",
    "exchange_orderbooks",
    "sharpapi",
    "alerts",
    "prop_scanners",
    "live_scanners",
    "polymarket_autobet",
    "prop_ai",
    "pikkit_backfill",
    "web_watchdog",
    "overnight_backfill",
})


@app.local_entrypoint()
def main(
    job: str = "feeds",
    dry_run: bool = False,
    minutes: int = 120,
    hostname: str = "",
    branch: str = GIT_BRANCH,
    force: bool = False,
):
    """Run any Betsy Modal job, private Tailscale portal, or private Modal Git command."""
    if job == "portal_status":
        print(TailscalePortal().status.remote())
        return
    if job == "git_push":
        with tempfile.NamedTemporaryFile(prefix="betsy_local_", suffix=".bundle", delete=False) as tmp:
            bundle_path = Path(tmp.name)
        try:
            rev_range = f"refs/heads/{branch}"
            if not force:
                try:
                    remote_st = job_git_status.remote(branch=branch)
                    remote_sha = (remote_st or {}).get("head_sha")
                    if remote_sha:
                        local_head = subprocess.check_output(
                            ["git", "-C", str(REPO_ROOT), "rev-parse", f"refs/heads/{branch}"],
                            text=True,
                        ).strip()
                        if local_head == remote_sha:
                            print(f"✅ Modal Git repo is already up-to-date at {remote_sha[:10]}.", flush=True)
                            return
                        chk = subprocess.run(
                            ["git", "-C", str(REPO_ROOT), "merge-base", "--is-ancestor", remote_sha, local_head],
                            capture_output=True,
                            check=False,
                        )
                        if chk.returncode == 0:
                            rev_range = f"{remote_sha}..refs/heads/{branch}"
                except Exception:
                    pass
            subprocess.run(
                ["git", "-C", str(REPO_ROOT), "bundle", "create", str(bundle_path), rev_range],
                check=True,
            )
            bundle_bytes = bundle_path.read_bytes()
            print(
                f"📦 Created {'incremental ' if '..' in rev_range else ''}bundle for '{branch}' "
                f"({len(bundle_bytes) / 1024:.1f} KiB); pushing to Modal Volume `betsy-git-repos`...",
                flush=True,
            )
            res = job_git_receive_bundle.remote(bundle_bytes, branch=branch, force=force)
            print(res)
        finally:
            bundle_path.unlink(missing_ok=True)
        return

    fn = _JOB_REGISTRY.get(job)
    if fn is None:
        valid = ", ".join(sorted(list(_JOB_REGISTRY.keys()) + ["portal_status", "git_push"]))
        raise ValueError(f"Unknown job '{job}'. Valid choices: {valid}")
    if job == "portal":
        result = fn.remote(minutes=minutes, hostname=hostname)
    elif job == "git_server":
        result = fn.remote(minutes=minutes, hostname=hostname or "betsy-git")
    elif job == "git_status":
        result = fn.remote(branch=branch)
    elif job in _DRY_RUN_CAPABLE:
        result = fn.remote(dry_run=dry_run)
    else:
        result = fn.remote()
    print(result)
