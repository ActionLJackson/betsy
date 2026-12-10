import os
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse

from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone

from .analysis import (
    CONTEXT_COLUMNS,
    MAIN_PROVIDERS,
    PROVIDER_ORDER,
    PROVIDERS,
    TERMINAL_STATUSES,
    active_game_providers,
    compute_three_model_average,
    create_attempt,
    create_snapshot,
    get_or_create_shared_snapshot,
    fetch_game_context,
    is_grok_disabled,
    latest_attempts,
    recover_stale_attempts,
    run_command,
    run_attempts,
)
from .board import normalize_board_row
from .models import AutomatedPickAlert
from .slack_alerts import post_auto_alert
from venv_python import resolve_venv_python

_VENV_PYTHON = resolve_venv_python()

MAJOR_SPORTS = {"MLB", "NBA", "NFL", "NHL", "CFB", "CBB", "WNB", "XFB"}
MARKET_REFRESH_COMMANDS = {
    "major": (
        ("dk", [_VENV_PYTHON, "monitor_dk_all.py", "print"], 1200),
        ("circa", [_VENV_PYTHON, "monitor_circa_all.py", "print"], 1200),
        ("sbd", [_VENV_PYTHON, "monitor_sbd_all.py"], 1200),
    ),
    "other": (
        ("dk", [_VENV_PYTHON, "monitor_dk_other.py", "print"], 1200),
    ),
}


@dataclass(frozen=True)
class AlertCandidate:
    sports_data_id: int
    game_start: object
    market: str
    pick: str
    combined_gap: float
    source_count: int
    sport: str = ""


def fetch_upcoming_contexts(now=None, window_minutes=45):
    now = now or timezone.now()
    horizon = now + timedelta(minutes=window_minutes)
    columns = list(CONTEXT_COLUMNS) + ["pk_id", "modified_at"]
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT {', '.join(columns)}
            FROM sports.data
            WHERE date > %s
              AND date <= %s
              AND (
                dk_id IS NOT NULL
                OR pk_id IS NOT NULL
                OR tickets_dk IS NOT NULL
                OR tickets_dk_t IS NOT NULL
                OR tickets_dk_ml IS NOT NULL
                OR tickets_pk IS NOT NULL
                OR tickets_pk_t IS NOT NULL
                OR tickets_pk_ml IS NOT NULL
              )
            ORDER BY date, id
            """,
            [now, horizon],
        )
        return [dict(zip(columns, row)) for row in cursor.fetchall()]


def qualifying_candidates(context, gap_threshold=50, min_sources=2):
    row = normalize_board_row(context)
    candidates = []
    sport_name = (context.get("sport") or "").strip()
    sport_upper = sport_name.upper()
    is_soccer = sport_upper in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport_upper.startswith("SOC")
    for market in row["markets"]:
        is_soc_qual = is_soccer and market["key"] in ("moneyline", "spread", "total")
        req_sources = 1 if is_soc_qual else min_sources
        directional_gaps = [
            float(source["gap"])
            for source in market["sources"]
            if source["gap"] not in (None, 0)
        ]
        if len(directional_gaps) < req_sources:
            continue
        if len({gap > 0 for gap in directional_gaps}) != 1:
            continue
        combined_gap = float(market["combined_gap"])
        thresh = 25.0 if is_soc_qual else gap_threshold
        if is_soc_qual:
            if abs(combined_gap) < thresh or not market["sharp_pick"]:
                continue
        else:
            if abs(combined_gap) <= thresh or not market["sharp_pick"]:
                continue
        candidates.append(
            AlertCandidate(
                sports_data_id=context["id"],
                game_start=context["date"],
                market=market["key"],
                pick=market["sharp_pick"],
                combined_gap=combined_gap,
                source_count=len(directional_gaps),
                sport=sport_name,
            )
        )
    return candidates


def validate_base_url(base_url):
    parsed = urlparse(base_url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("BETSY_PUBLIC_BASE_URL must be a public https URL.")
    return base_url.rstrip("/") + "/"


def snapshot_detail_url(base_url, snapshot):
    path = reverse("analysis_snapshot_detail", args=[snapshot.pk])
    return urljoin(validate_base_url(base_url), path.lstrip("/"))


def resolve_auto_alert_channel(candidate, default_channel="betsy", average_score=None):
    if average_score is not None and average_score < 7.11:
        return "betsy-knn"
    sport_val = getattr(candidate, "sport", None) or (candidate.get("sport") if isinstance(candidate, dict) else "") or (candidate.get("sport_prefix") if isinstance(candidate, dict) else "")
    sport_upper = (sport_val or "").upper()
    if sport_upper in ("MLB", "BASEBALL") or sport_upper.startswith("MLB"):
        return "mlb"
    if sport_upper in ("TEN", "TENNIS", "ATP", "WTA") or sport_upper.startswith("TEN"):
        return "tennis"
    if sport_upper in ("CFB", "NCAAF", "NCAAFB", "COLLEGE_FOOTBALL", "COLLEGE-FOOTBALL") or sport_upper.startswith("CFB") or sport_upper.startswith("NCAAF"):
        return "cfb"
    if sport_upper in ("NFL", "FOOTBALL", "XFB", "UFL", "XFL") or sport_upper.startswith("NFL") or sport_upper.startswith("XFB") or sport_upper.startswith("UFL"):
        return "nfl"
    if sport_upper in ("NHL", "HOCKEY") or sport_upper.startswith("NHL"):
        return "hockey"
    if sport_upper in ("NBA", "BASKETBALL") or sport_upper.startswith("NBA"):
        return "nba"
    if sport_upper in ("WNBA", "WNB") or sport_upper.startswith("WNB"):
        return "wnba"
    if sport_upper in ("CBB", "NCAAB", "COLLEGE_BASKETBALL", "COLLEGE-BASKETBALL") or sport_upper.startswith("CBB") or sport_upper.startswith("NCAAB"):
        return "cbb"
    if sport_upper in ("UFC", "MMA", "BOX", "BOXING") or sport_upper.startswith("UFC") or sport_upper.startswith("BOX"):
        return "ufc"
    if sport_upper in ("CBA", "CBASE", "COLLEGE_BASEBALL", "COLLEGE-BASEBALL") or sport_upper.startswith("CBA"):
        return "cbase"
    if sport_upper in ("SOC", "SOCCER", "WORLD-CUP", "WORLDCUP") or sport_upper.startswith("SOC"):
        return "worldcup"
    if sport_upper in ("OLY", "OLYMPICS") or sport_upper.startswith("OLY"):
        return "olympics"
    return default_channel or "betsy"


def prepare_alert(candidate, channel=None):
    effective_channel = resolve_auto_alert_channel(candidate, default_channel=channel or "betsy")
    with transaction.atomic():
        alert, created = AutomatedPickAlert.objects.get_or_create(
            sports_data_id=candidate.sports_data_id,
            market=candidate.market,
            defaults={
                "pick": candidate.pick,
                "game_start": candidate.game_start,
                "detected_combined_gap": candidate.combined_gap,
                "combined_gap": candidate.combined_gap,
                "source_count": candidate.source_count,
                "slack_channel": effective_channel,
                "detail_url": "",
            },
        )
    if not created:
        return alert, False
    return alert, True


def refresh_group(context):
    sport = (context.get("sport") or "")[:3].upper()
    return "major" if sport in MAJOR_SPORTS else "other"


def market_state(context, market_key):
    row = normalize_board_row(context)
    return next((market for market in row["markets"] if market["key"] == market_key), None)


def market_source_keys(context, market_key):
    market = market_state(context, market_key)
    if not market:
        return set()
    return {
        source["key"]
        for source in market["sources"]
        if source["gap"] is not None
    }


def market_uses_pikkit(context, market_key):
    market = market_state(context, market_key)
    return bool(
        market
        and any(
            source["key"] == "pikkit" and source["gap"] is not None
            for source in market["sources"]
        )
    )


def revalidated_candidate(alert, context, gap_threshold=50, min_sources=2):
    return next(
        (
            candidate
            for candidate in qualifying_candidates(context, gap_threshold, min_sources)
            if candidate.market == alert.market and candidate.pick == alert.pick
        ),
        None,
    )


def fail_refresh(alerts, message, refresh_log=""):
    now = timezone.now()
    for alert in alerts:
        alert.status = AutomatedPickAlert.STATUS_FAILED
        alert.error_message = message
        alert.refresh_log = refresh_log
        alert.refreshed_at = now
        alert.completed_at = now
        alert.save(
            update_fields=[
                "status",
                "error_message",
                "refresh_log",
                "refreshed_at",
                "completed_at",
            ]
        )


def refresh_and_revalidate_alerts(
    alerts,
    base_url,
    gap_threshold=50,
    min_sources=2,
    window_minutes=45,
):
    alerts = list(alerts)
    if not alerts:
        return []

    by_game = {}
    contexts = {}
    for alert in alerts:
        by_game.setdefault(alert.sports_data_id, []).append(alert)
    for sports_data_id, game_alerts in by_game.items():
        context = fetch_game_context(sports_data_id)
        if context:
            contexts[sports_data_id] = context
        else:
            fail_refresh(game_alerts, "sports.data row was not found during refresh.")

    env = os.environ.copy()
    env["PATH"] = f"{Path(sys.executable).parent}:{env.get('PATH', '')}"
    group_results = {}
    active_groups = {refresh_group(context) for context in contexts.values()}
    for group in active_groups:
        group_results[group] = {}
        for source, command, timeout in MARKET_REFRESH_COMMANDS[group]:
            code, output = run_command(command, timeout, env)
            group_results[group][source] = {
                "code": code,
                "output": output or f"{' '.join(command)} exited with code {code}.",
            }

    ready = []
    for sports_data_id, context in contexts.items():
        game_alerts = by_game[sports_data_id]
        group = refresh_group(context)
        required_sources = set().union(
            *(market_source_keys(context, alert.market) for alert in game_alerts)
        )
        source_failures = {
            source: result["output"]
            for source, result in group_results[group].items()
            if result["code"] != 0
        }
        blocking_failures = {
            source: output
            for source, output in source_failures.items()
            if source in required_sources
        }
        refresh_steps = []
        for source, result in group_results[group].items():
            if result["code"] == 0:
                refresh_steps.append(f"{source.upper()} board refresh: ok")
            elif source in required_sources:
                refresh_steps.append(f"{source.upper()} board refresh: failed")
            else:
                refresh_steps.append(
                    f"{source.upper()} board refresh: unavailable, not used by signal"
                )
        if blocking_failures:
            failure_text = "\n\n".join(
                f"{source.upper()}: {output}"
                for source, output in blocking_failures.items()
            )
            fail_refresh(
                game_alerts,
                f"A source used by the signal failed to refresh:\n\n{failure_text}",
                "\n".join(refresh_steps),
            )
            continue

        if context.get("pk_id"):
            code, output = run_command(
                [
                    sys.executable,
                    "pikkit_refresh_event.py",
                    "--sports-data-id",
                    str(sports_data_id),
                ],
                120,
                env,
            )
            if code != 0:
                if "Timed out waiting for Pikkit lock" in (output or "") or "Pikkit job is currently running" in (output or ""):
                    refresh_steps.append(f"Pikkit event {context['pk_id']}: busy in background (used DB cache)")
                else:
                    fail_refresh(
                        game_alerts,
                        f"Pikkit event refresh failed: {output or f'exit code {code}'}",
                        "\n".join(refresh_steps + ["Pikkit event refresh: failed"]),
                    )
                    continue
            else:
                refresh_steps.append(f"Pikkit event {context['pk_id']}: ok")
        elif any(market_uses_pikkit(context, alert.market) for alert in game_alerts):
            fail_refresh(
                game_alerts,
                "Pikkit contributes to this signal but sports.data.pk_id is missing.",
                "\n".join(refresh_steps + ["Pikkit event refresh: missing pk_id"]),
            )
            continue
        else:
            refresh_steps.append("Pikkit event refresh: not applicable")

        refreshed = fetch_game_context(sports_data_id)
        if not refreshed:
            fail_refresh(
                game_alerts,
                "sports.data row disappeared after source refresh.",
                "\n".join(refresh_steps),
            )
            continue

        refreshed_at = timezone.now()
        horizon = refreshed_at + timedelta(minutes=window_minutes)
        for alert in game_alerts:
            current = market_state(refreshed, alert.market)
            if current and current["combined_gap"] is not None:
                alert.combined_gap = float(current["combined_gap"])
                alert.source_count = len(
                    [
                        source
                        for source in current["sources"]
                        if source["gap"] not in (None, 0)
                    ]
                )
            alert.refresh_log = "\n".join(refresh_steps)
            alert.refreshed_at = refreshed_at
            candidate = revalidated_candidate(alert, refreshed, gap_threshold, min_sources)
            if not candidate or not (refreshed_at < refreshed["date"] <= horizon):
                alert.status = AutomatedPickAlert.STATUS_NO_LONGER_QUALIFIES
                alert.error_message = (
                    "Refreshed market no longer has the same unanimous pick above the gap "
                    "threshold within the start window."
                )
                alert.completed_at = refreshed_at
                alert.save(
                    update_fields=[
                        "combined_gap",
                        "source_count",
                        "status",
                        "error_message",
                        "refresh_log",
                        "refreshed_at",
                        "completed_at",
                    ]
                )
                continue

            alert.combined_gap = candidate.combined_gap
            alert.source_count = candidate.source_count
            try:
                snapshot, _ = get_or_create_shared_snapshot(sports_data_id, alert.market, alert.pick)
                alert.snapshot = snapshot
                alert.detail_url = snapshot_detail_url(base_url, snapshot)
                alert.status = AutomatedPickAlert.STATUS_ANALYZING
                alert.error_message = ""
                alert.save(
                    update_fields=[
                        "combined_gap",
                        "source_count",
                        "snapshot",
                        "detail_url",
                        "status",
                        "error_message",
                        "refresh_log",
                        "refreshed_at",
                    ]
                )
                attempts = latest_attempts(snapshot)
                for provider in active_game_providers():
                    if provider == "grok" and is_grok_disabled():
                        continue
                    if provider not in attempts:
                        create_attempt(snapshot, provider)
                ready.append(alert)
            except Exception as exc:
                fail_refresh(
                    [alert],
                    f"Analysis snapshot preparation failed: {type(exc).__name__}: {exc}",
                    alert.refresh_log,
                )
    return ready


def provider_results(snapshot):
    attempts = latest_attempts(snapshot)
    return [
        {
            "provider": provider,
            "label": PROVIDERS[provider]["label"],
            "status": attempts[provider].status if provider in attempts else "not_run",
            "score": attempts[provider].score if provider in attempts else None,
        }
        for provider in PROVIDER_ORDER
        if not (provider == "grok" and is_grok_disabled() and provider not in attempts)
    ]


def successful_scores(results):
    has_provider = any("provider" in r for r in results if isinstance(r, dict))
    if not has_provider:
        return [
            float(r["score"])
            for r in results
            if r.get("status") == "complete" and r.get("score") is not None
        ]
    scores_dict = {
        result.get("provider"): result["score"]
        for result in results
        if result.get("status") == "complete" and result.get("score") is not None and result.get("provider")
    }
    return compute_three_model_average(scores_dict)


def process_alert(alert, score_threshold=5.75, min_successful_models=2):
    snapshot = alert.snapshot
    if not snapshot:
        raise ValueError(f"Automated alert {alert.pk} has no analysis snapshot.")

    recover_stale_attempts(snapshot)
    attempts = latest_attempts(snapshot)
    for provider in active_game_providers():
        if provider == "grok" and is_grok_disabled():
            continue
        if provider not in attempts:
            create_attempt(snapshot, provider)
    attempts = latest_attempts(snapshot)
    runnable_ids = [
        attempt.pk
        for attempt in attempts.values()
        if attempt.status == attempt.STATUS_PENDING
    ]
    if runnable_ids:
        run_attempts(runnable_ids)

    results = provider_results(snapshot)
    main_results = [r for r in results if r.get("provider") in MAIN_PROVIDERS]
    active = [result for result in main_results if result["status"] not in TERMINAL_STATUSES]
    if active:
        raise RuntimeError("One or more main model attempts did not reach a terminal state.")

    scores = successful_scores(results)
    alert.successful_models = len(scores)
    alert.average_score = sum(scores) / len(scores) if scores else None
    alert.completed_at = timezone.now()

    if len(scores) < min_successful_models:
        alert.status = AutomatedPickAlert.STATUS_FAILED
        alert.error_message = (
            f"Only {len(scores)} of {len(MAIN_PROVIDERS)} main models completed successfully."
        )
        alert.save(
            update_fields=[
                "successful_models",
                "average_score",
                "status",
                "error_message",
                "completed_at",
            ]
        )
        return alert

    if alert.average_score <= score_threshold:
        alert.status = AutomatedPickAlert.STATUS_BELOW_THRESHOLD
        alert.save(
            update_fields=[
                "successful_models",
                "average_score",
                "status",
                "completed_at",
            ]
        )
        return alert

    # Route channel:
    # If average AI score >= 7.11 -> send to sport channel (#mlb, #cfb, #nfl, etc.)
    # If average AI score < 7.11 -> send to #betsy-knn with option to post to sport channel
    if alert.average_score is not None and alert.average_score >= 7.11:
        alert.slack_channel = resolve_auto_alert_channel(snapshot.raw_data.get("game") or alert, default_channel="betsy", average_score=alert.average_score)
    else:
        alert.slack_channel = "betsy-knn"

    try:
        alert.slack_message_ts = post_auto_alert(alert, snapshot, results)
        alert.status = AutomatedPickAlert.STATUS_POSTED
        alert.error_message = ""
    except Exception as exc:
        alert.status = AutomatedPickAlert.STATUS_FAILED
        alert.error_message = f"Slack post failed: {type(exc).__name__}: {exc}"
    alert.save(
        update_fields=[
            "successful_models",
            "average_score",
            "slack_channel",
            "slack_message_ts",
            "status",
            "error_message",
            "completed_at",
        ]
    )
    return alert
