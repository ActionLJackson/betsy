#!/usr/bin/env python3
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import User
from .models import AutomatedPickAlert, UserProfile


class UserProfileInline(admin.StackedInline):
    model = UserProfile
    can_delete = False
    verbose_name_plural = 'Betsy Profile & SMS Gateway'
    fk_name = 'user'
    fields = ('role', 'phone_number', 'phone_carrier')


class CustomUserAdmin(BaseUserAdmin):
    inlines = (UserProfileInline,)
    list_display = ('username', 'email', 'get_phone_number', 'get_phone_carrier', 'get_role', 'is_staff', 'is_active')

    def get_phone_number(self, obj):
        return getattr(obj.profile, 'phone_number', '') if hasattr(obj, 'profile') else ''
    get_phone_number.short_description = 'Phone Number'

    def get_phone_carrier(self, obj):
        return getattr(obj.profile, 'phone_carrier', '') if hasattr(obj, 'profile') else ''
    get_phone_carrier.short_description = 'Carrier'

    def get_role(self, obj):
        return getattr(obj.profile, 'role', '') if hasattr(obj, 'profile') else ''
    get_role.short_description = 'Role'


try:
    admin.site.unregister(User)
except admin.sites.NotRegistered:
    pass
admin.site.register(User, CustomUserAdmin)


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
