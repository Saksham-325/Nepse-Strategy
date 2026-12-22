from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("market", "0004_portfolioholding_holdingpurchase")]
    operations = [
        migrations.CreateModel(
            name="MarketEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("title", models.CharField(max_length=255)),
                ("category", models.CharField(choices=[("monetary_policy", "Monetary Policy"), ("budget", "Budget / Economic Speech"), ("agm", "AGM"), ("dividend", "Dividend / Book Closure"), ("results", "Quarterly / Annual Results"), ("rights", "Rights / Bonus Issue"), ("company", "Company News"), ("macro", "Macro / Policy"), ("sector", "Sector News")], max_length=30)),
                ("event_date", models.DateField()),
                ("sector", models.CharField(blank=True, max_length=100)),
                ("impact", models.CharField(choices=[("positive", "Positive"), ("negative", "Negative"), ("neutral", "Neutral"), ("uncertain", "Uncertain")], default="uncertain", max_length=20)),
                ("verified", models.BooleanField(default=False, help_text="True only when checked against an official/reliable source.")),
                ("source_name", models.CharField(blank=True, max_length=150)),
                ("source_url", models.URLField(blank=True)),
                ("summary", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("company", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="events", to="market.company")),
            ],
            options={"ordering": ["event_date", "-created_at"]},
        ),
        migrations.AddIndex(model_name="marketevent", index=models.Index(fields=["event_date"], name="market_mark_event_d_bf71be_idx")),
        migrations.AddIndex(model_name="marketevent", index=models.Index(fields=["category", "event_date"], name="market_mark_categor_805a04_idx")),
    ]
