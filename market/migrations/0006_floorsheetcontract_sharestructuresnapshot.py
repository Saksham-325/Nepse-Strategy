from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("market", "0005_marketevent")]
    operations = [
        migrations.CreateModel(
            name="FloorsheetContract",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("date", models.DateField()),
                ("contract_id", models.CharField(blank=True, max_length=80)),
                ("quantity", models.BigIntegerField()),
                ("rate", models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True)),
                ("amount", models.DecimalField(blank=True, decimal_places=2, max_digits=18, null=True)),
                ("source", models.CharField(blank=True, max_length=100)),
                ("buyer_broker", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="contracts_bought", to="market.broker")),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="floorsheet_contracts", to="market.company")),
                ("seller_broker", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="contracts_sold", to="market.broker")),
            ],
            options={"ordering": ["-date", "-quantity"]},
        ),
        migrations.CreateModel(
            name="ShareStructureSnapshot",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("as_of", models.DateField()),
                ("listed_shares", models.BigIntegerField(blank=True, null=True)),
                ("promoter_shares", models.BigIntegerField(blank=True, null=True)),
                ("public_shares", models.BigIntegerField(blank=True, null=True)),
                ("tradable_float_shares", models.BigIntegerField(blank=True, null=True)),
                ("promoter_lockin_until", models.DateField(blank=True, null=True)),
                ("source_name", models.CharField(max_length=150)),
                ("source_url", models.URLField(blank=True)),
                ("verified", models.BooleanField(default=False)),
                ("company", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="share_structures", to="market.company")),
            ],
            options={"ordering": ["-as_of"]},
        ),
        migrations.AddIndex(model_name="floorsheetcontract", index=models.Index(fields=["company", "-date"], name="market_floo_company_34601d_idx")),
        migrations.AddIndex(model_name="floorsheetcontract", index=models.Index(fields=["date"], name="market_floo_date_0dca1c_idx")),
        migrations.AddConstraint(model_name="floorsheetcontract", constraint=models.UniqueConstraint(condition=models.Q(contract_id__gt=""), fields=("date", "contract_id"), name="unique_floorsheet_contract_id_per_date")),
        migrations.AddConstraint(model_name="sharestructuresnapshot", constraint=models.UniqueConstraint(fields=("company", "as_of", "source_name"), name="unique_share_structure_snapshot")),
    ]
