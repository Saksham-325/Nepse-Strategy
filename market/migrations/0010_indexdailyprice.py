from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("market", "0009_dailyprice_per_change")]
    operations = [
        migrations.CreateModel(
            name="IndexDailyPrice",
            fields=[
                ("id", models.BigAutoField(auto_created=True,
                                           primary_key=True, serialize=False,
                                           verbose_name="ID")),
                ("slug", models.CharField(db_index=True, max_length=40)),
                ("exchange_index_id", models.IntegerField(blank=True, null=True)),
                ("date", models.DateField()),
                ("open", models.DecimalField(decimal_places=2, max_digits=12)),
                ("high", models.DecimalField(decimal_places=2, max_digits=12)),
                ("low", models.DecimalField(decimal_places=2, max_digits=12)),
                ("close", models.DecimalField(decimal_places=2, max_digits=12)),
                ("volume", models.BigIntegerField(default=0)),
                ("turnover", models.DecimalField(blank=True, decimal_places=2,
                                                 max_digits=18, null=True)),
                ("transactions", models.IntegerField(default=0)),
                ("change", models.DecimalField(blank=True, decimal_places=2,
                                               max_digits=12, null=True)),
                ("per_change", models.DecimalField(blank=True, decimal_places=2,
                                                   max_digits=8, null=True)),
            ],
            options={
                "ordering": ["slug", "-date"],
                "constraints": [models.UniqueConstraint(
                    fields=["slug", "date"], name="unique_index_slug_date")],
                "indexes": [models.Index(fields=["slug", "-date"], name="idx_slug_date")],
            },
        ),
    ]
