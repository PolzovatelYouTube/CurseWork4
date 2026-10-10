from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("quality", "0003_metrics"), ("sources", "0005_retention_archives")]
    operations = [
        migrations.AddField("fileasset", "archived_at", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("fileasset", "archive_generation", models.PositiveIntegerField(default=0)),
    ]
