from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.core.validators


class Migration(migrations.Migration):
    dependencies = [("sources", "0004_classification"), ("quality", "0003_metrics"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.AddField("importbatch", "archived_at", models.DateTimeField(blank=True, null=True)),
        migrations.AddField("importbatch", "archive_generation", models.PositiveIntegerField(default=0)),
        migrations.CreateModel(name="RetentionRule", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("created_at", models.DateTimeField(auto_now_add=True)), ("updated_at", models.DateTimeField(auto_now=True)),
            ("category", models.CharField(max_length=120)),
            ("version", models.PositiveIntegerField(validators=[django.core.validators.MinValueValidator(1)])),
            ("retention_days", models.PositiveIntegerField(validators=[django.core.validators.MinValueValidator(1)])),
            ("enabled", models.BooleanField(default=True)), ("reason", models.CharField(max_length=500)),
            ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
        ], options={"constraints": [models.UniqueConstraint(fields=("category", "version"), name="unique_retention_version")]}),
        migrations.CreateModel(name="ArchiveAction", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("generation", models.PositiveIntegerField()), ("checked_at", models.DateTimeField()), ("basis", models.JSONField()),
            ("batch", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="archive_actions", to="sources.importbatch")),
            ("asset", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="archive_actions", to="quality.fileasset")),
        ], options={"constraints": [
            models.CheckConstraint(condition=(models.Q(batch__isnull=False, asset__isnull=True) | models.Q(batch__isnull=True, asset__isnull=False)), name="archive_one_object"),
            models.UniqueConstraint(fields=("batch", "generation"), name="unique_batch_archive"),
            models.UniqueConstraint(fields=("asset", "generation"), name="unique_asset_archive"),
        ]}),
    ]
