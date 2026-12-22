from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("quality", "0005_deleted_files")]

    operations = [
        migrations.AlterField(
            model_name="metricconfiguration",
            name="volume_budget_bytes",
            field=models.PositiveBigIntegerField(default=104857600),
        ),
    ]
