#!/usr/bin/env python3
"""
halftime_live_monitor.py

Monitors in-progress games entering halftime for sports with sufficient halftime length
(NFL, CFB/NCAAF, and NBA), triggers an automatic live in-play handicap using standard CLI models
(e.g. Claude Fable 5.1, Gemini 3.8, GPT Sol 5.6), and posts formatted analysis cards to #betsy-live.
"""

import json
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from django.db import connection
from django.utils import timezone

logger = logging.getLogger(__name__)

REPO_DIR = Path(__file__).resolve().parents[2]
STATE_FILE = REPO_DIR / "sent_halftime_live_alerts.json"

ELIGIBLE_HALFTIME_SPORTS = ("NFL", "CFB", "NCAAF", "NCAAFB", "NBA")


def load_halftime_state():
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            logger.warning(f"Could not read {STATE_FILE}: {exc}")
    return {}


def save_halftime_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)
    except Exception as exc:
        logger.error(f"Error saving {STATE_FILE}: {exc}")


def get_configured_sports(sports_override=None):
    """
    Resolves eligible sports for halftime live handicapping.
    Restricted to NFL, CFB/NCAAF, and NBA by default.
    """
    if sports_override:
        if isinstance(sports_override, str):
            items = [s.strip().upper() for s in sports_override.split(",") if s.strip()]
        else:
            items = [str(s).strip().upper() for s in sports_override]
        return tuple(items)

    env_sports = os.getenv("HALFTIME_LIVE_SPORTS", "")
    if env_sports:
        items = [s.strip().upper() for s in env_sports.split(",") if s.strip()]
        return tuple(items)

    return ELIGIBLE_HALFTIME_SPORTS


def find_active_halftime_games(sports=None):
    """
    Queries sports.data for active non-final games in eligible sports
    whose status indicates halftime.
    """
    allowed_sports = get_configured_sports(sports)
    if not allowed_sports:
        return []

    sql = """
        SELECT d.id, d.sport, d.away_team, d.home_team, d.date, d.status,
               d.away_score, d.home_score, d.modified_at
        FROM sports.data d
        WHERE UPPER(d.sport) = ANY(%s)
          AND d.is_final IS NOT TRUE
          AND (
              LOWER(COALESCE(d.status, '')) LIKE '%%half%%'
              OR LOWER(COALESCE(d.status, '')) = 'ht'
              OR LOWER(COALESCE(d.status, '')) = 'halftime'
          )
        ORDER BY d.date ASC, d.id ASC;
    """

    with connection.cursor() as cur:
        cur.execute(sql, [list(allowed_sports)])
        rows = cur.fetchall()

    games = []
    for gid, sport, away, home, gdate, status, a_score, h_score, mod_at in rows:
        games.append({
            "id": gid,
            "sport": (sport or "").upper().strip(),
            "away_team": away or "Away",
            "home_team": home or "Home",
            "date": gdate,
            "status": (status or "").lower().strip(),
            "away_score": a_score,
            "home_score": h_score,
            "modified_at": mod_at,
        })
    return games


def is_game_already_handicapped(sports_data_id, state=None):
    """
    Checks if a live in-play analysis was already completed or is currently running
    for this game in the last 2 hours.
    """
    state = state if state is not None else load_halftime_state()
    dedup_key = f"{sports_data_id}_halftime"
    if dedup_key in state:
        return True

    try:
        from sports.models import LiveInPlayAnalysis
        cutoff = timezone.now() - timedelta(hours=2)
        if LiveInPlayAnalysis.objects.filter(
            sports_data_id=sports_data_id,
            status__in=[LiveInPlayAnalysis.STATUS_COMPLETE, LiveInPlayAnalysis.STATUS_RUNNING],
            created_at__gte=cutoff,
        ).exists():
            return True
    except Exception:
        pass

    return False


def check_and_run_halftime_live_handicap(
    dry_run=False,
    channel="betsy-live",
    sports=None,
    model="claude_fable",
    force=False,
    game_id=None,
):
    """
    Scans for active halftime games in eligible sports (NFL, CFB/NCAAF, NBA).
    For each game, creates a LiveInPlayAnalysis record, executes the live in-play
    handicap, and posts the resulting card to Slack #betsy-live.
    """
    state = load_halftime_state()
    now = timezone.now()

    if game_id:
        sql = """
            SELECT d.id, d.sport, d.away_team, d.home_team, d.date, d.status,
                   d.away_score, d.home_score, d.modified_at
            FROM sports.data d
            WHERE d.id = %s;
        """
        with connection.cursor() as cur:
            cur.execute(sql, [game_id])
            row = cur.fetchone()
        if not row:
            print(f"[halftime_live] Game #{game_id} not found in sports.data.")
            return []
        games = [{
            "id": row[0],
            "sport": (row[1] or "").upper().strip(),
            "away_team": row[2] or "Away",
            "home_team": row[3] or "Home",
            "date": row[4],
            "status": (row[5] or "").lower().strip(),
            "away_score": row[6],
            "home_score": row[7],
            "modified_at": row[8],
        }]
    else:
        games = find_active_halftime_games(sports=sports)

    if not games:
        allowed = get_configured_sports(sports)
        print(f"[halftime_live] No games currently at halftime for sports: {', '.join(allowed)}.")
        return []

    print(f"[halftime_live] Found {len(games)} game(s) currently at halftime:")
    state_changed = False
    processed_analyses = []

    for g in games:
        gid = g["id"]
        sport = g["sport"]
        away = g["away_team"]
        home = g["home_team"]
        score_str = f"{g['away_score']} - {g['home_score']}" if g.get("away_score") is not None else ""
        dedup_key = f"{gid}_halftime"

        print(f"  • [{sport}] {away} @ {home} ({score_str}) [Status: {g['status']}]")

        if not force and is_game_already_handicapped(gid, state=state):
            print(f"    ↳ Already handicapped at halftime (skipping).")
            continue

        mode_str = "[DRY RUN] Would trigger" if dry_run else "Triggering"
        print(f"    ↳ ⚡ {mode_str} live in-play handicap using model '{model}' for #{gid} ({away} @ {home})...")

        if dry_run:
            processed_analyses.append({
                "sports_data_id": gid,
                "game": g,
                "model": model,
                "channel": channel,
                "dry_run": True,
            })
            continue

        try:
            from sports.models import GameAnalysisSnapshot, LiveInPlayAnalysis
            from sports.analysis import latest_snapshot, create_snapshot, post_live_analysis_to_slack
            from sports.live_in_play import run_live_in_play_analysis, MODEL_PROVIDERS

            # 1. Resolve or create base pregame snapshot for this game
            snapshot = (
                GameAnalysisSnapshot.objects.filter(sports_data_id=gid)
                .order_by("-created_at")
                .first()
            )
            if not snapshot:
                try:
                    snapshot = create_snapshot(gid, "spread", "home")
                except Exception:
                    snapshot = None

            # 2. Create LiveInPlayAnalysis record
            provider_label = MODEL_PROVIDERS.get(model, {}).get("label", model)
            live_obj = LiveInPlayAnalysis.objects.create(
                snapshot=snapshot,
                sports_data_id=gid,
                provider=model,
                provider_label=provider_label,
                status=LiveInPlayAnalysis.STATUS_PENDING,
            )

            # 3. Execute analysis synchronously
            print(f"    ↳ Running {provider_label} live in-play analysis...")
            run_live_in_play_analysis(live_obj.id)
            live_obj.refresh_from_db()

            if live_obj.status == LiveInPlayAnalysis.STATUS_COMPLETE:
                print(f"    ↳ Analysis completed. Posting alert to #{channel}...")
                post_res = post_live_analysis_to_slack(
                    live_obj,
                    username="betsy-bot",
                    channel=channel,
                )
                print(f"    ↳ Slack alert sent successfully: {post_res.get('channel')}")
                state[dedup_key] = now.isoformat()
                state_changed = True
                processed_analyses.append(live_obj)
            else:
                print(f"    ↳ Analysis failed with status '{live_obj.status}': {live_obj.error_message}")

        except Exception as exc:
            print(f"    ↳ Error running live in-play handicap for #{gid}: {exc}")

    if state_changed and not dry_run:
        save_halftime_state(state)

    return processed_analyses
