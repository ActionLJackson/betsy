#!/usr/bin/env python3
import json
from collections import Counter
from datetime import datetime

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, connection
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from .board import (
    MARKET_PICK_OPTIONS,
    SORT_CHOICES,
    SPORT_CHOICES,
    attach_consensus,
    consensus_label,
    fetch_board_rows,
    parse_board_date,
    sort_board_rows,
    summarize_rows,
)
from .models import ConsensusPrediction, MyView, MyViewTennis, MyViewTotal, VsinPick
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

    rows = []
    db_error = ""
    consensus_warning = ""
    try:
        rows = fetch_board_rows(selected_date, selected_sport)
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

    return JsonResponse(
        {
            "ok": True,
            "sports_data_id": sports_data_id,
            "market": market,
            "pick": prediction.pick,
            "summary": consensus_label(counts),
            "counts": dict(counts),
        }
    )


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
