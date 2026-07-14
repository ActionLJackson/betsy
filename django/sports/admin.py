#!/usr/bin/env python3
from django.contrib import admin

from .models import AutomatedPickAlert


@admin.register(AutomatedPickAlert)
class AutomatedPickAlertAdmin(admin.ModelAdmin):
    list_display = (
        "sports_data_id",
        "market",
        "pick",
        "game_start",
        "detected_combined_gap",
        "combined_gap",
        "average_score",
        "successful_models",
        "status",
    )
    list_filter = ("status", "market")
    search_fields = ("sports_data_id", "snapshot__selection_text")
    readonly_fields = (
        "snapshot",
        "slack_message_ts",
        "detail_url",
        "refresh_log",
        "error_message",
        "created_at",
        "refreshed_at",
        "completed_at",
    )
