#!/usr/bin/env python3
import json
from collections import Counter
from datetime import datetime

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connection
from django.db.models import Count, Prefetch
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .analysis import (
    PROVIDERS,
    average_latest_score,
    create_snapshot,
    get_or_create_shared_snapshot,
    latest_attempts,
    latest_refresh,
    latest_snapshot,
    provider_payloads,
    queue_all_providers,
    queue_data_refresh,
    queue_provider,
    refresh_payload,
)

from .board import (
    DEFAULT_MIN_SOURCES,
    MARKET_PICK_OPTIONS,
    MIN_SOURCE_CHOICES,
    SORT_CHOICES,
    SPORT_CHOICES,
    attach_consensus,
    consensus_label,
    fetch_board_rows,
    filter_rows_by_min_sources,
    parse_board_date,
    sort_board_rows,
    summarize_rows,
)
from .models import (
    ConsensusPrediction,
    GameAnalysisSnapshot,
    ModelAnalysisAttempt,
    MyView,
    MyViewTennis,
    MyViewTotal,
    VsinPick,
)
from .vsin import load_vsin_markdown_stream, merge_vsin_picks, summarize_vsin_rows

today_ = datetime.now()
strdate = today_.strftime("%Y-%m-%d")


@login_required
def board(request):
    selected_date = parse_board_date(request.GET.get("date"))
    selected_sport = (request.GET.get("sport") or "ALL").upper()
    if selected_sport not in SPORT_CHOICES:
        selected_sport = "ALL"
    selected_sort = (request.GET.get("sort") or "time").lower()
    if selected_sort not in dict(SORT_CHOICES):
        selected_sort = "time"
    try:
        selected_min_sources = int(request.GET.get("min_sources", DEFAULT_MIN_SOURCES))
    except (TypeError, ValueError):
        selected_min_sources = DEFAULT_MIN_SOURCES
    if selected_min_sources not in MIN_SOURCE_CHOICES:
        selected_min_sources = DEFAULT_MIN_SOURCES

    rows = []
    db_error = ""
    consensus_warning = ""
    try:
        rows = fetch_board_rows(selected_date, selected_sport)
        rows = filter_rows_by_min_sources(rows, selected_min_sources)
        rows = sort_board_rows(rows, selected_sort)
        user_predictions, count_lookup, consensus_warning = load_consensus(rows, request.user)
        attach_consensus(rows, user_predictions, count_lookup)
    except DatabaseError as exc:
        db_error = f"Database unavailable: {exc}"

    context = {
        "rows": rows,
        "summary": summarize_rows(rows),
        "selected_date": selected_date.isoformat(),
        "selected_sport": selected_sport,
        "sport_choices": SPORT_CHOICES,
        "selected_sort": selected_sort,
        "sort_choices": SORT_CHOICES,
        "selected_min_sources": selected_min_sources,
        "min_source_choices": MIN_SOURCE_CHOICES,
        "db_error": db_error,
        "consensus_warning": consensus_warning,
    }
    return render(request, "sports/board.html", context)


@login_required
def vsin_picks(request):
    limit = clamp_int(request.GET.get("limit", 200), 25, 500)
    markdown_rows, source_path, file_warning = load_vsin_markdown_stream(limit=limit)
    db_rows = []
    db_warning = ""

    try:
        db_rows = list(VsinPick.objects.order_by("-created_at", "-mid")[:limit])
    except DatabaseError as exc:
        db_warning = f"VSiN pick table unavailable: {exc}"

    rows = merge_vsin_picks(markdown_rows, db_rows)
    context = {
        "rows": rows[:limit],
        "summary": summarize_vsin_rows(rows[:limit], source_path),
        "limit": limit,
        "limit_options": [50, 100, 200, 500],
        "vsin_source_path": source_path,
        "file_warning": file_warning,
        "db_warning": db_warning,
    }
    return render(request, "sports/vsin_picks.html", context)


@login_required
def analysis_queue(request):
    snapshots = GameAnalysisSnapshot.objects.prefetch_related(
        Prefetch(
            'attempts',
            queryset=ModelAnalysisAttempt.objects.order_by('provider', '-attempt_number')
        )
    ).order_by('-created_at')[:50]
    
    queue_rows = []
    has_active = False
    
    for snapshot in snapshots:
        # Group attempts by provider to find the latest attempt status
        attempts_by_provider = {}
        for attempt in snapshot.attempts.all():
            if attempt.provider not in attempts_by_provider:
                attempts_by_provider[attempt.provider] = attempt
        
        # Determine status of each model
        providers_status = {}
        completed_count = 0
        total_score = 0.0
        scored_count = 0
        
        for provider in ['openai', 'gemini', 'claude']:
            attempt = attempts_by_provider.get(provider)
            if attempt:
                status = attempt.status
                score = attempt.score
                if status in ['pending', 'running']:
                    has_active = True
                if status == 'complete':
                    completed_count += 1
                    if score is not None:
                        total_score += score
                        scored_count += 1
            else:
                status = 'not_started'
            
            providers_status[provider] = {
                'status': status,
                'status_label': status.replace('_', ' ').title() if status != 'not_started' else 'Not Started',
                'score': score,
            }
            
        avg_score = round(total_score / scored_count, 1) if scored_count > 0 else None
        
        # Extract readable sport prefix and matchup from snapshot.raw_data
        game = snapshot.raw_data.get('game') or {}
        sport_prefix = game.get('sport_prefix') or 'MAJ'
        date_label = game.get('date_label') or ''
        
        queue_rows.append({
            'snapshot': snapshot,
            'sport_prefix': sport_prefix,
            'date_label': date_label,
            'providers': providers_status,
            'completed_count': completed_count,
            'avg_score': avg_score,
        })
        
    context = {
        'rows': queue_rows,
        'has_active': has_active,
    }
    return render(request, 'sports/analysis_queue.html', context)


@login_required
def my_view_list(request):
    data = MyView.objects.all()
    return render(request, 'sports/table.html', {'data': data})


@login_required
def my_view_list_total(request):
    data = MyViewTotal.objects.all()
    return render(request, 'sports/table_total.html', {'data': data})


@login_required
def my_view_tennis(request):
    data = MyViewTennis.objects.all()
    return render(request, "sports/tennis-" + strdate + ".html", {'data': data})


def load_consensus(rows, user):
    ids = [row["id"] for row in rows if row.get("id")]
    if not ids:
        return {}, {}, ""

    try:
        user_predictions = {
            (prediction.sports_data_id, prediction.market): prediction
            for prediction in ConsensusPrediction.objects.filter(
                sports_data_id__in=ids,
                created_by=user,
            )
        }
        count_lookup = {}
        aggregates = (
            ConsensusPrediction.objects.filter(sports_data_id__in=ids)
            .values("sports_data_id", "market", "pick")
            .annotate(total=Count("id"))
        )
        for item in aggregates:
            key = (item["sports_data_id"], item["market"])
            count_lookup.setdefault(key, Counter())
            count_lookup[key][item["pick"]] = item["total"]
        return user_predictions, count_lookup, ""
    except DatabaseError:
        return {}, {}, "Consensus table unavailable. Run migrations to enable pick buttons."


@login_required
@require_POST
def update_consensus(request):
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid JSON payload."}, status=400)

    try:
        sports_data_id = int(payload.get("sports_data_id"))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "Invalid game id."}, status=400)

    market = payload.get("market")
    pick = payload.get("pick")
    if market not in MARKET_PICK_OPTIONS:
        return JsonResponse({"ok": False, "error": "Invalid market."}, status=400)
    if pick not in MARKET_PICK_OPTIONS[market]:
        return JsonResponse({"ok": False, "error": "Invalid pick."}, status=400)
    if not sports_data_exists(sports_data_id):
        return JsonResponse({"ok": False, "error": "Board row not found."}, status=404)

    confidence = clamp_int(payload.get("confidence", 50), 0, 100)
    note = str(payload.get("note") or "")[:240]

    try:
        prediction, _created = ConsensusPrediction.objects.update_or_create(
            sports_data_id=sports_data_id,
            market=market,
            created_by=request.user,
            defaults={"pick": pick, "confidence": confidence, "note": note},
        )
        counts = consensus_counts(sports_data_id, market)
    except DatabaseError as exc:
        return JsonResponse({"ok": False, "error": f"Consensus unavailable: {exc}"}, status=503)

    response = {
        "ok": True,
        "sports_data_id": sports_data_id,
        "market": market,
        "pick": prediction.pick,
        "summary": consensus_label(counts),
        "counts": dict(counts),
    }
    if pick != "pass":
        try:
            get_or_create_shared_snapshot(sports_data_id, market, pick, request.user)
            response["detail_url"] = reverse(
                "game_analysis_detail",
                args=[sports_data_id, market, pick],
            )
        except (DatabaseError, ValueError) as exc:
            response["analysis_error"] = str(exc)
    return JsonResponse(response)


def validate_analysis_selection(market, pick):
    return market in MARKET_PICK_OPTIONS and pick in MARKET_PICK_OPTIONS[market] and pick != "pass"


def analysis_history(snapshot, limit=8):
    history = []
    snapshots = GameAnalysisSnapshot.objects.filter(
        sports_data_id=snapshot.sports_data_id,
        market=snapshot.market,
        pick=snapshot.pick,
    ).order_by("-created_at")[:limit]
    for item in snapshots:
        attempts = latest_attempts(item)
        completed = sum(
            1 for attempt in attempts.values() if attempt.status == attempt.STATUS_COMPLETE
        )
        history.append(
            {
                "snapshot": item,
                "completed": completed,
                "average_score": average_latest_score(item),
                "is_current": item.pk == snapshot.pk,
            }
        )
    return history


@login_required
def game_analysis_detail(request, sports_data_id, market, pick):
    if not validate_analysis_selection(market, pick):
        return render(request, "sports/analysis_invalid.html", status=404)
    try:
        snapshot = latest_snapshot(sports_data_id, market, pick)
        if not snapshot:
            snapshot = create_snapshot(sports_data_id, market, pick, request.user)
    except (DatabaseError, ValueError) as exc:
        return render(
            request,
            "sports/analysis_invalid.html",
            {"analysis_error": str(exc)},
            status=404,
        )

    return render_analysis_snapshot(request, snapshot, follow_latest=True)


@login_required
def analysis_snapshot_detail(request, snapshot_id):
    snapshot = get_object_or_404(GameAnalysisSnapshot, pk=snapshot_id)
    return render_analysis_snapshot(request, snapshot, follow_latest=False)


def render_analysis_snapshot(request, snapshot, follow_latest):
    payloads = provider_payloads(snapshot)
    provider_cards = [payloads[provider] for provider in PROVIDERS]
    game = snapshot.raw_data.get("game") or {}
    selected_market = next(
        (item for item in game.get("markets", []) if item.get("key") == snapshot.market),
        {},
    )
    context = {
        "snapshot": snapshot,
        "game": game,
        "selected_market": selected_market,
        "provider_cards": provider_cards,
        "average_score": average_latest_score(snapshot),
        "history": analysis_history(snapshot),
        "refresh": refresh_payload(latest_refresh(snapshot)),
        "follow_latest": follow_latest,
    }
    return render(request, "sports/game_analysis.html", context)


@login_required
def analysis_status(request, snapshot_id):
    snapshot = get_object_or_404(GameAnalysisSnapshot, pk=snapshot_id)
    current = latest_snapshot(snapshot.sports_data_id, snapshot.market, snapshot.pick)
    return JsonResponse(
        {
            "ok": True,
            "snapshot_id": str(snapshot.pk),
            "latest_snapshot_id": str(current.pk) if current else str(snapshot.pk),
            "providers": provider_payloads(snapshot),
            "average_score": average_latest_score(snapshot),
            "refresh": refresh_payload(latest_refresh(snapshot)),
        }
    )


@login_required
@require_POST
def run_all_analysis(request, snapshot_id):
    snapshot = get_object_or_404(GameAnalysisSnapshot, pk=snapshot_id)
    attempt_ids = queue_all_providers(snapshot, request.user)
    return JsonResponse({"ok": True, "queued": len(attempt_ids)})


@login_required
@require_POST
def retry_provider_analysis(request, snapshot_id, provider):
    snapshot = get_object_or_404(GameAnalysisSnapshot, pk=snapshot_id)
    if provider not in PROVIDERS:
        return JsonResponse({"ok": False, "error": "Unknown provider."}, status=400)
    attempt, created = queue_provider(snapshot, provider, request.user)
    return JsonResponse({"ok": True, "queued": created, "attempt_id": attempt.pk})


@login_required
@require_POST
def refresh_game_data(request, snapshot_id):
    snapshot = get_object_or_404(GameAnalysisSnapshot, pk=snapshot_id)
    refresh, created = queue_data_refresh(snapshot, request.user)
    return JsonResponse({"ok": True, "queued": created, "refresh_id": refresh.pk})


def sports_data_exists(sports_data_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM sports.data WHERE id = %s", [sports_data_id])
        return cursor.fetchone() is not None


def consensus_counts(sports_data_id, market):
    counts = Counter()
    rows = (
        ConsensusPrediction.objects.filter(sports_data_id=sports_data_id, market=market)
        .values("pick")
        .annotate(total=Count("id"))
    )
    for row in rows:
        counts[row["pick"]] = row["total"]
    return counts


def clamp_int(value, minimum, maximum):
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = minimum
    return max(minimum, min(maximum, value))
