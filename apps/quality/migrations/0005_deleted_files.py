from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("quality", "0004_archive_state"), ("sources", "0006_file_deletion")]
    operations = [migrations.AddField("fileasset", "file_deleted_at", models.DateTimeField(blank=True, null=True))]
