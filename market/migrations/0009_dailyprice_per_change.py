from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("market", "0008_precomputedsnapshot")]

    operations = [
        migrations.AddField(
            model_name="dailyprice",
            name="per_change",
            field=models.DecimalField(
                blank=True, decimal_places=2, max_digits=8, null=True
            ),
        ),
    ]
