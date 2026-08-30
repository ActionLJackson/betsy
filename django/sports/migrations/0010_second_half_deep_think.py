from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):

    dependencies = [
        ("sports", "0009_healthgrade_gameanalysissnapshot_ai_summary_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="second_half_deep_think_text",
            field=models.TextField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="second_half_deep_think_status",
            field=models.CharField(
                blank=True,
                choices=[
                    ("running", "Running"),
                    ("complete", "Complete"),
                    ("failed", "Failed"),
                ],
                max_length=16,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="second_half_deep_think_error",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="second_half_deep_think_profile",
            field=models.CharField(blank=True, default="", max_length=80),
        ),
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="second_half_deep_think_chat_url",
            field=models.URLField(blank=True, default="", max_length=500),
        ),
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="second_half_deep_think_started_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="second_half_deep_think_detected_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="second_half_deep_think_completed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="second_half_deep_think_slack_ts",
            field=models.CharField(blank=True, default="", max_length=40),
        ),
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="second_half_deep_think_slack_skipped_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddConstraint(
            model_name="gameanalysissnapshot",
            constraint=models.UniqueConstraint(
                condition=Q(second_half_deep_think_status__isnull=False),
                fields=("sports_data_id",),
                name="unique_second_half_deep_think_per_game",
            ),
        ),
        migrations.RunSQL(
            sql=(
                "DO $$ BEGIN "
                "IF to_regclass('sports.data') IS NOT NULL THEN "
                "EXECUTE 'ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS status text'; "
                "EXECUTE 'ALTER TABLE sports.data ADD COLUMN IF NOT EXISTS "
                "status_updated_at timestamp with time zone'; "
                "EXECUTE 'CREATE INDEX IF NOT EXISTS sports_data_halftime_status_idx "
                "ON sports.data (status, date) WHERE is_final IS NOT TRUE'; "
                "END IF; END $$;"
            ),
            reverse_sql=(
                "DO $$ BEGIN "
                "IF to_regclass('sports.data') IS NOT NULL THEN "
                "EXECUTE 'DROP INDEX IF EXISTS sports.sports_data_halftime_status_idx'; "
                "EXECUTE 'ALTER TABLE sports.data DROP COLUMN IF EXISTS status_updated_at'; "
                "END IF; END $$;"
            ),
        ),
    ]
