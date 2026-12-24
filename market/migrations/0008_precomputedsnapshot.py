from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("market", "0007_broker_summary_covering_index")]
    operations = [
        migrations.CreateModel(
            name="PrecomputedSnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.CharField(max_length=80, unique=True)),
                ("fingerprint", models.CharField(max_length=120)),
                ("payload", models.JSONField(default=dict)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.AddIndex(
            model_name="dailyprice",
            index=models.Index(fields=["company", "low", "high"], name="price_company_low_high_idx"),
        ),
    ]
