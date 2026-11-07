from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sports", "0014_alter_liveinplayanalysis_provider_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="conversation_id",
            field=models.CharField(blank=True, default="", max_length=128),
        ),
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="discussion_history",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="modelanalysisattempt",
            name="conversation_id",
            field=models.CharField(blank=True, default="", max_length=128),
        ),
        migrations.AddField(
            model_name="liveinplayanalysis",
            name="conversation_id",
            field=models.CharField(blank=True, default="", max_length=128),
        ),
        migrations.AddField(
            model_name="liveinplayanalysis",
            name="discussion_history",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="liveinplayanalysis",
            name="score",
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="liveinplayanalysis",
            name="provider",
            field=models.CharField(
                choices=[
                    ("claude_fable", "Claude Fable 5.1"),
                    ("gemini_38", "Gemini 3.8"),
                    ("gemini_4", "Gemini 4 (AGY)"),
                    ("gpt_sol_56", "GPT Sol 5.6"),
                    ("grok_46", "Grok 4.6"),
                    ("gpt_oss_120b", "GPT-OSS 120B"),
                    ("deep_think", "Gemini Deep Think"),
                ],
                default="claude_fable",
                max_length=32,
            ),
        ),
    ]
