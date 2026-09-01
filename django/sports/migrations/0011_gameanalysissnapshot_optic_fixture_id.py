from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sports", "0010_second_half_deep_think"),
    ]

    operations = [
        migrations.AddField(
            model_name="gameanalysissnapshot",
            name="optic_fixture_id",
            field=models.CharField(blank=True, max_length=80, null=True),
        ),
    ]
