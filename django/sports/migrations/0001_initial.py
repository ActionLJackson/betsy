# Generated manually for the board consensus feature.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ConsensusPrediction",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("sports_data_id", models.IntegerField(db_index=True)),
                (
                    "market",
                    models.CharField(
                        choices=[("spread", "Spread"), ("moneyline", "Moneyline"), ("total", "Total")],
                        max_length=16,
                    ),
                ),
                (
                    "pick",
                    models.CharField(
                        choices=[
                            ("away", "Away"),
                            ("home", "Home"),
                            ("over", "Over"),
                            ("under", "Under"),
                            ("pass", "Pass"),
                        ],
                        max_length=16,
                    ),
                ),
                ("confidence", models.PositiveSmallIntegerField(default=50)),
                ("note", models.CharField(blank=True, max_length=240)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "created_by",
                    models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="consensusprediction",
            constraint=models.UniqueConstraint(
                fields=("sports_data_id", "market", "created_by"),
                name="unique_consensus_prediction_per_user_market",
            ),
        ),
        migrations.AddIndex(
            model_name="consensusprediction",
            index=models.Index(fields=["sports_data_id", "market"], name="sports_cons_sports__1f71e0_idx"),
        ),
        migrations.AddIndex(
            model_name="consensusprediction",
            index=models.Index(fields=["created_by", "updated_at"], name="sports_cons_created_785dd1_idx"),
        ),
    ]
