from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sources", "0002_initial")]
    operations = [
        migrations.AddField(model_name="datasource", name="last_verified_at", field=models.DateTimeField(null=True, blank=True)),
        migrations.AddField(model_name="importbatch", name="source_created_at", field=models.DateTimeField(null=True, blank=True)),
        migrations.AddField(model_name="importbatch", name="source_modified_at", field=models.DateTimeField(null=True, blank=True)),
        migrations.AddField(model_name="importbatch", name="last_verified_at", field=models.DateTimeField(null=True, blank=True)),
        migrations.AddField(model_name="importbatch", name="last_accessed_at", field=models.DateTimeField(null=True, blank=True)),
    ]
