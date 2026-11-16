#!/usr/bin/env python3
import uuid

from django.conf import settings
from django.db import models


class MyView(models.Model):
    date = models.DateField(max_length=100)
    away_team = models.CharField(max_length=100)
    home_team = models.CharField(max_length=100)
    line = models.FloatField(null=True, blank=True)
    cash = models.IntegerField()
    tickets = models.IntegerField()
    diff = models.IntegerField()
    cash_dk = models.IntegerField()
    tickets_dk = models.IntegerField()
    diff_dk = models.IntegerField()
    cash_circa = models.IntegerField()
    tickets_circa = models.IntegerField()
    diff_circa = models.IntegerField()
    diff_all = models.IntegerField()

    class Meta:
        managed = False
        db_table = 'main_view'
        app_label = 'sports'


class MyViewTotal(models.Model):
    date = models.DateField(max_length=100)
    away_team = models.CharField(max_length=100)
    home_team = models.CharField(max_length=100)
    line = models.FloatField(null=True, blank=True)
    cash_t = models.IntegerField()
    tickets_t = models.IntegerField()
    diff_t = models.IntegerField()
    cash_dk_t = models.IntegerField()
    tickets_dk_t = models.IntegerField()
    diff_dk_t = models.IntegerField()
    cash_circa_t = models.IntegerField()
    tickets_circa_t = models.IntegerField()
    diff_circa_t = models.IntegerField()
    diff_all_t = models.IntegerField()

    class Meta:
        managed = False
        db_table = 'main_view_total'
        app_label = 'sports'


class MyViewTennis(models.Model):
    date = models.DateField(max_length=100)
    away_team = models.CharField(max_length=100)
    home_team = models.CharField(max_length=100)
    cash = models.IntegerField()
    tickets = models.IntegerField()
    diff = models.IntegerField()

    class Meta:
        managed = False
        db_table = 'tennis_view'
        app_label = 'sports'


class ConsensusPrediction(models.Model):
    MARKET_SPREAD = "spread"
    MARKET_MONEYLINE = "moneyline"
    MARKET_TOTAL = "total"
    MARKET_TEAM_TOTAL = "team_total"

    PICK_AWAY = "away"
    PICK_HOME = "home"
    PICK_OVER = "over"
    PICK_UNDER = "under"
    PICK_PASS = "pass"

    MARKET_CHOICES = [
        (MARKET_SPREAD, "Spread"),
        (MARKET_MONEYLINE, "Moneyline"),
        (MARKET_TOTAL, "Total"),
        (MARKET_TEAM_TOTAL, "Team Total"),
    ]
    PICK_CHOICES = [
        (PICK_AWAY, "Away"),
        (PICK_HOME, "Home"),
        (PICK_OVER, "Over"),
        (PICK_UNDER, "Under"),
        (PICK_PASS, "Pass"),
        ("away_over", "Away Over"),
        ("away_under", "Away Under"),
        ("home_over", "Home Over"),
        ("home_under", "Home Under"),
    ]

    sports_data_id = models.IntegerField(db_index=True)
    market = models.CharField(max_length=16, choices=MARKET_CHOICES)
    pick = models.CharField(max_length=16, choices=PICK_CHOICES)
    confidence = models.PositiveSmallIntegerField(default=50)
    note = models.CharField(max_length=240, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["sports_data_id", "market", "created_by"],
                name="unique_consensus_prediction_per_user_market",
            )
        ]
        indexes = [
            models.Index(
                fields=["sports_data_id", "market"],
                name="sports_cons_sports__1f71e0_idx",
            ),
            models.Index(
                fields=["created_by", "updated_at"],
                name="sports_cons_created_785dd1_idx",
            ),
        ]

    def __str__(self):
        return f"{self.sports_data_id} {self.market}: {self.pick}"


class GameAnalysisSnapshot(models.Model):
    SECOND_HALF_STATUS_RUNNING = "running"
    SECOND_HALF_STATUS_COMPLETE = "complete"
    SECOND_HALF_STATUS_FAILED = "failed"
    SECOND_HALF_STATUS_CHOICES = [
        (SECOND_HALF_STATUS_RUNNING, "Running"),
        (SECOND_HALF_STATUS_COMPLETE, "Complete"),
        (SECOND_HALF_STATUS_FAILED, "Failed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sports_data_id = models.IntegerField(db_index=True)
    market = models.CharField(max_length=16, choices=ConsensusPrediction.MARKET_CHOICES)
    pick = models.CharField(max_length=16, choices=ConsensusPrediction.PICK_CHOICES)
    selection_text = models.TextField()
    context_hash = models.CharField(max_length=64, db_index=True)
    context_markdown = models.TextField()
    raw_data = models.JSONField(default=dict)
    ai_summary = models.TextField(blank=True, default="")
    super_grok_fable_avg_score = models.FloatField(null=True, blank=True)
    super_grok_fable_summary_text = models.TextField(null=True, blank=True)
    full_summary_text = models.TextField(null=True, blank=True)
    second_half_deep_think_text = models.TextField(null=True, blank=True)
    second_half_deep_think_status = models.CharField(
        max_length=16,
        choices=SECOND_HALF_STATUS_CHOICES,
        null=True,
        blank=True,
    )
    second_half_deep_think_error = models.TextField(blank=True, default="")
    optic_fixture_id = models.CharField(max_length=80, null=True, blank=True)
    second_half_deep_think_profile = models.CharField(max_length=80, blank=True, default="")
    second_half_deep_think_chat_url = models.URLField(max_length=500, blank=True, default="")
    second_half_deep_think_started_at = models.DateTimeField(null=True, blank=True)
    second_half_deep_think_detected_at = models.DateTimeField(null=True, blank=True)
    second_half_deep_think_completed_at = models.DateTimeField(null=True, blank=True)
    second_half_deep_think_slack_ts = models.CharField(max_length=40, blank=True, default="")
    second_half_deep_think_slack_skipped_at = models.DateTimeField(null=True, blank=True)
    conversation_id = models.CharField(max_length=128, blank=True, default="")
    discussion_history = models.JSONField(default=list, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="requested_game_analysis_snapshots",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["sports_data_id"],
                condition=models.Q(second_half_deep_think_status__isnull=False),
                name="unique_second_half_deep_think_per_game",
            )
        ]
        indexes = [
            models.Index(fields=["sports_data_id", "market", "pick", "-created_at"]),
        ]

    def __str__(self):
        return f"{self.sports_data_id} {self.market} {self.pick} @ {self.created_at}"


class LiveInPlayAnalysis(models.Model):
    PROVIDER_CLAUDE_FABLE = "claude_fable"
    PROVIDER_GEMINI_38 = "gemini_38"
    PROVIDER_GEMINI_4 = "gemini_4"
    PROVIDER_GPT_SOL_56 = "gpt_sol_56"
    PROVIDER_GROK_46 = "grok_46"
    PROVIDER_GPT_OSS_120B = "gpt_oss_120b"
    PROVIDER_DEEP_THINK = "deep_think"

    PROVIDER_CHOICES = [
        (PROVIDER_CLAUDE_FABLE, "Claude Fable 5.1"),
        (PROVIDER_GEMINI_38, "Gemini 3.8"),
        (PROVIDER_GEMINI_4, "Gemini 4 (AGY)"),
        (PROVIDER_GPT_SOL_56, "GPT Sol 5.6"),
        (PROVIDER_GROK_46, "Grok 4.6"),
        (PROVIDER_GPT_OSS_120B, "GPT-OSS 120B"),
        (PROVIDER_DEEP_THINK, "Gemini Deep Think"),
    ]

    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_COMPLETE = "complete"
    STATUS_FAILED = "failed"
    STATUS_TIMED_OUT = "timed_out"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_RUNNING, "Running"),
        (STATUS_COMPLETE, "Complete"),
        (STATUS_FAILED, "Failed"),
        (STATUS_TIMED_OUT, "Timed Out"),
    ]

    snapshot = models.ForeignKey(
        GameAnalysisSnapshot,
        on_delete=models.CASCADE,
        related_name="live_in_play_analyses",
        null=True,
        blank=True,
    )
    sports_data_id = models.IntegerField(db_index=True)
    provider = models.CharField(max_length=32, choices=PROVIDER_CHOICES, default=PROVIDER_CLAUDE_FABLE)
    provider_label = models.CharField(max_length=64, blank=True, default="")
    live_score = models.CharField(max_length=80, blank=True, default="")
    away_score = models.IntegerField(null=True, blank=True)
    home_score = models.IntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    analysis_text = models.TextField(null=True, blank=True)
    error_message = models.TextField(blank=True, default="")
    chat_url = models.URLField(max_length=500, blank=True, default="")
    score = models.FloatField(null=True, blank=True)
    conversation_id = models.CharField(max_length=128, blank=True, default="")
    discussion_history = models.JSONField(default=list, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="requested_live_in_play_analyses",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["sports_data_id", "-created_at"]),
        ]

    def __str__(self):
        return f"Live In-Play {self.provider} for {self.sports_data_id} ({self.live_score}) - {self.status}"


class ModelAnalysisAttempt(models.Model):
    PROVIDER_OPENAI = "openai"
    PROVIDER_GEMINI = "gemini"
    PROVIDER_CLAUDE = "claude"
    PROVIDER_GROK = "grok"
    PROVIDER_KIMI = "kimi"
    PROVIDER_CHOICES = [
        (PROVIDER_OPENAI, "OpenAI"),
        (PROVIDER_GEMINI, "Gemini"),
        (PROVIDER_CLAUDE, "Claude"),
        (PROVIDER_GROK, "Grok"),
        (PROVIDER_KIMI, "Kimi"),
    ]

    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_COMPLETE = "complete"
    STATUS_FAILED = "failed"
    STATUS_TIMED_OUT = "timed_out"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_RUNNING, "Running"),
        (STATUS_COMPLETE, "Complete"),
        (STATUS_FAILED, "Failed"),
        (STATUS_TIMED_OUT, "Timed out"),
    ]

    snapshot = models.ForeignKey(
        GameAnalysisSnapshot,
        on_delete=models.CASCADE,
        related_name="attempts",
    )
    provider = models.CharField(max_length=16, choices=PROVIDER_CHOICES)
    attempt_number = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    score = models.FloatField(null=True, blank=True)
    analysis_text = models.TextField(blank=True)
    error_message = models.TextField(blank=True)
    conversation_id = models.CharField(max_length=128, blank=True, default="")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="requested_model_analysis_attempts",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "provider", "attempt_number"],
                name="unique_model_attempt_per_snapshot_provider",
            )
        ]
        indexes = [
            models.Index(fields=["snapshot", "provider", "-attempt_number"]),
            models.Index(fields=["status", "created_at"]),
        ]

    def __str__(self):
        return f"{self.provider} attempt {self.attempt_number}: {self.status}"


class GameDataRefresh(models.Model):
    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_COMPLETE = "complete"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_RUNNING, "Running"),
        (STATUS_COMPLETE, "Complete"),
        (STATUS_FAILED, "Failed"),
    ]

    sports_data_id = models.IntegerField(db_index=True)
    market = models.CharField(max_length=16, choices=ConsensusPrediction.MARKET_CHOICES)
    pick = models.CharField(max_length=16, choices=ConsensusPrediction.PICK_CHOICES)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    error_message = models.TextField(blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="requested_game_data_refreshes",
    )
    result_snapshot = models.ForeignKey(
        GameAnalysisSnapshot,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="source_refreshes",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["sports_data_id", "market", "pick", "-created_at"]),
            models.Index(fields=["status", "created_at"]),
        ]

    def __str__(self):
        return f"Refresh {self.sports_data_id}: {self.status}"


class AutomatedPickAlert(models.Model):
    STATUS_REFRESHING = "refreshing"
    STATUS_ANALYZING = "analyzing"
    STATUS_NO_LONGER_QUALIFIES = "no_longer_qualifies"
    STATUS_BELOW_THRESHOLD = "below_threshold"
    STATUS_POSTED = "posted"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_REFRESHING, "Refreshing sources"),
        (STATUS_ANALYZING, "Analyzing"),
        (STATUS_NO_LONGER_QUALIFIES, "No longer qualifies"),
        (STATUS_BELOW_THRESHOLD, "Below score threshold"),
        (STATUS_POSTED, "Posted"),
        (STATUS_FAILED, "Failed"),
    ]

    sports_data_id = models.IntegerField(db_index=True)
    market = models.CharField(max_length=16, choices=ConsensusPrediction.MARKET_CHOICES)
    pick = models.CharField(max_length=16, choices=ConsensusPrediction.PICK_CHOICES)
    game_start = models.DateTimeField()
    detected_combined_gap = models.FloatField(null=True, blank=True)
    combined_gap = models.FloatField()
    source_count = models.PositiveSmallIntegerField()
    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default=STATUS_REFRESHING,
    )
    snapshot = models.ForeignKey(
        GameAnalysisSnapshot,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="automated_alerts",
    )
    average_score = models.FloatField(null=True, blank=True)
    successful_models = models.PositiveSmallIntegerField(default=0)
    slack_channel = models.CharField(max_length=80, default="betsy")
    slack_message_ts = models.CharField(max_length=40, blank=True)
    detail_url = models.URLField(max_length=500, blank=True)
    refresh_log = models.TextField(blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    refreshed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["sports_data_id", "market"],
                name="unique_automated_alert_per_game_market",
            )
        ]
        indexes = [
            models.Index(fields=["status", "game_start"]),
        ]

    def __str__(self):
        return f"Auto alert {self.sports_data_id} {self.market}: {self.status}"


class VsinPick(models.Model):
    mid = models.IntegerField(primary_key=True)
    vsingameid = models.TextField(null=True, blank=True)
    sport = models.TextField(null=True, blank=True)
    expert_name = models.TextField(null=True, blank=True)
    prop = models.BooleanField(null=True, blank=True)
    result = models.BooleanField(null=True, blank=True)
    created_at = models.DateTimeField(null=True, blank=True)
    modified_at = models.DateTimeField(null=True, blank=True)
    score_openai = models.FloatField(null=True, blank=True)
    score_gemini = models.FloatField(null=True, blank=True)
    score_claude = models.FloatField(null=True, blank=True)
    score_grok = models.FloatField(null=True, blank=True)
    score_kimi = models.FloatField(null=True, blank=True)
    score_gpt_oss = models.FloatField(null=True, blank=True)
    gpt_oss_score = models.FloatField(null=True, blank=True)
    average_score = models.FloatField(null=True, blank=True)
    slack_message_id = models.FloatField(null=True, blank=True)
    pick_text = models.TextField(null=True, blank=True)
    prediction_openai_text = models.TextField(null=True, blank=True)
    prediction_gemini_text = models.TextField(null=True, blank=True)
    prediction_claude_text = models.TextField(null=True, blank=True)
    prediction_grok_text = models.TextField(null=True, blank=True)
    prediction_kimi_text = models.TextField(null=True, blank=True)
    prediction_gpt_oss_text = models.TextField(null=True, blank=True)
    gpt_oss_text = models.TextField(null=True, blank=True)
    sports_data_id = models.IntegerField(null=True, blank=True)
    ai_summary = models.TextField(null=True, blank=True)
    prop_source = models.TextField(null=True, blank=True)
    player_name = models.TextField(null=True, blank=True)
    prop_stat_type = models.TextField(null=True, blank=True)
    prop_direction = models.CharField(max_length=12, null=True, blank=True)
    prop_line = models.FloatField(null=True, blank=True)
    pk_prop_market_id = models.IntegerField(null=True, blank=True)
    pk_prop_line = models.FloatField(null=True, blank=True)
    pk_over_picks = models.IntegerField(null=True, blank=True)
    pk_under_picks = models.IntegerField(null=True, blank=True)
    pk_total_picks = models.IntegerField(null=True, blank=True)
    pk_over_pct = models.FloatField(null=True, blank=True)
    pk_under_pct = models.FloatField(null=True, blank=True)
    pk_crowd_delta = models.FloatField(null=True, blank=True)
    pk_over_odds = models.IntegerField(null=True, blank=True)
    pk_under_odds = models.IntegerField(null=True, blank=True)
    dk_prop_line = models.FloatField(null=True, blank=True)
    dk_prop_odds = models.IntegerField(null=True, blank=True)
    dk_consensus_line = models.FloatField(null=True, blank=True)
    dk_line_diff = models.FloatField(null=True, blank=True)
    dk_edge_pct = models.FloatField(null=True, blank=True)
    score_50_50 = models.FloatField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = '"temp"."picks"'
        app_label = 'sports'

    def __str__(self):
        return f"{self.mid}: {self.expert_name or 'VSiN'}"


class UserProfile(models.Model):
    ROLE_CHOICES = [
        ('FREE', 'Free'),
        ('PUBLIC_PAID', 'Public-Paid'),
        ('VIP', 'VIP'),
        ('ADMIN', 'Admin'),
    ]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='profile')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='FREE')
    phone_number = models.CharField(max_length=20, blank=True, null=True)
    phone_carrier = models.CharField(max_length=50, blank=True, null=True, default='google_voice')
    last_activity = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.user.username} - {self.role}"


class PasswordResetCode(models.Model):
    DELIVERY_CHOICES = [
        ('email', 'Email'),
        ('sms', 'SMS Text'),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reset_codes')
    code = models.CharField(max_length=10)
    delivery_method = models.CharField(max_length=10, choices=DELIVERY_CHOICES, default='email')
    destination = models.CharField(max_length=255)
    carrier = models.CharField(max_length=50, blank=True, null=True, default='google_voice')
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    is_used = models.BooleanField(default=False)

    def is_valid(self):
        from django.utils import timezone
        return not self.is_used and timezone.now() < self.expires_at

    def __str__(self):
        return f"{self.user.username} - {self.code} ({self.delivery_method})"


class HealthGrade(models.Model):
    sports_data_id = models.IntegerField(null=True, blank=True)
    season = models.IntegerField()
    week = models.IntegerField()
    team = models.CharField(max_length=10)
    team_overall = models.FloatField(null=True, blank=True)
    offense = models.FloatField(null=True, blank=True)
    defense = models.FloatField(null=True, blank=True)
    run_offense = models.FloatField(null=True, blank=True)
    pass_catchers = models.FloatField(null=True, blank=True)
    pass_offense = models.FloatField(null=True, blank=True)
    oline_run = models.FloatField(null=True, blank=True)
    oline_pass = models.FloatField(null=True, blank=True)
    pass_defense = models.FloatField(null=True, blank=True)
    run_defense = models.FloatField(null=True, blank=True)
    dline_run = models.FloatField(null=True, blank=True)
    dline_pass = models.FloatField(null=True, blank=True)
    linebackers_run = models.FloatField(null=True, blank=True)
    linebackers_pass = models.FloatField(null=True, blank=True)
    secondary_pass = models.FloatField(null=True, blank=True)
    cornerbacks = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = '"sports"."health_grades"'
        app_label = 'sports'
        unique_together = (('season', 'week', 'team'),)

    def __str__(self):
        return f"{self.season} W{self.week} {self.team} ({self.team_overall})"


from django.db.models.signals import post_save
from django.dispatch import receiver

@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_or_update_user_profile(sender, instance, created, **kwargs):
    if created:
        is_joe = instance.username.lower() == 'joe'
        role = 'ADMIN' if (instance.is_superuser or instance.is_staff or is_joe) else 'FREE'
        UserProfile.objects.get_or_create(user=instance, defaults={'role': role})
