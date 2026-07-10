#!/usr/bin/env python3
from django.conf import settings
from django.db import models


class MyView(models.Model):
    date = models.DateField(max_length=100)
    away_team = models.CharField(max_length=100)
    home_team = models.CharField(max_length=100)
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

    PICK_AWAY = "away"
    PICK_HOME = "home"
    PICK_OVER = "over"
    PICK_UNDER = "under"
    PICK_PASS = "pass"

    MARKET_CHOICES = [
        (MARKET_SPREAD, "Spread"),
        (MARKET_MONEYLINE, "Moneyline"),
        (MARKET_TOTAL, "Total"),
    ]
    PICK_CHOICES = [
        (PICK_AWAY, "Away"),
        (PICK_HOME, "Home"),
        (PICK_OVER, "Over"),
        (PICK_UNDER, "Under"),
        (PICK_PASS, "Pass"),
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
            models.Index(fields=["sports_data_id", "market"]),
            models.Index(fields=["created_by", "updated_at"]),
        ]

    def __str__(self):
        return f"{self.sports_data_id} {self.market}: {self.pick}"


class VsinPick(models.Model):
    mid = models.IntegerField(primary_key=True)
    vsingameid = models.TextField(null=True, blank=True)
    sport = models.CharField(max_length=3, null=True, blank=True)
    expert_name = models.TextField(null=True, blank=True)
    prop = models.BooleanField(null=True, blank=True)
    result = models.BooleanField(null=True, blank=True)
    created_at = models.DateTimeField(null=True, blank=True)
    modified_at = models.DateTimeField(null=True, blank=True)
    score_openai = models.FloatField(null=True, blank=True)
    score_gemini = models.FloatField(null=True, blank=True)
    score_claude = models.FloatField(null=True, blank=True)
    average_score = models.FloatField(null=True, blank=True)
    slack_message_id = models.FloatField(null=True, blank=True)
    pick_text = models.TextField(null=True, blank=True)
    prediction_openai_text = models.TextField(null=True, blank=True)
    prediction_gemini_text = models.TextField(null=True, blank=True)
    prediction_claude_text = models.TextField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = '"temp"."picks"'
        app_label = 'sports'

    def __str__(self):
        return f"{self.mid}: {self.expert_name or 'VSiN'}"
