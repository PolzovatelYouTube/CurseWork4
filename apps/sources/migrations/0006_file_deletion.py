from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("sources", "0005_retention_archives"), ("quality", "0004_archive_state"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.AddField("importbatch", "file_deleted_at", models.DateTimeField(blank=True, null=True)),
        migrations.CreateModel(name="DeletionRequest", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("created_at", models.DateTimeField(auto_now_add=True)), ("updated_at", models.DateTimeField(auto_now=True)),
            ("confirmed_at", models.DateTimeField(blank=True, null=True)), ("finished_at", models.DateTimeField(blank=True, null=True)),
            ("state", models.CharField(choices=[("pending", "Ожидает подтверждения"), ("confirmed", "Подтверждён"), ("executing", "Исполняется"), ("done", "Исполнен"), ("rejected", "Отклонён"), ("cancelled", "Отменён"), ("failed", "Ошибка")], default="pending", max_length=16)),
            ("reason", models.CharField(max_length=500)), ("basis", models.JSONField()),
            ("error_message", models.CharField(blank=True, max_length=500)),
            ("removed_bytes", models.PositiveBigIntegerField(blank=True, null=True)), ("intent", models.JSONField(default=dict)),
            ("batch", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to="sources.importbatch")),
            ("asset", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to="quality.fileasset")),
            ("requested_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="deletions_requested", to=settings.AUTH_USER_MODEL)),
            ("confirmed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="deletions_confirmed", to=settings.AUTH_USER_MODEL)),
            ("executed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="deletions_executed", to=settings.AUTH_USER_MODEL)),
        ], options={"constraints": [
            models.CheckConstraint(condition=(models.Q(batch__isnull=False, asset__isnull=True) | models.Q(batch__isnull=True, asset__isnull=False)), name="deletion_one_object"),
            models.UniqueConstraint(fields=("batch",), condition=models.Q(state__in=["pending", "confirmed", "executing", "failed"]), name="one_open_batch_deletion"),
            models.UniqueConstraint(fields=("asset",), condition=models.Q(state__in=["pending", "confirmed", "executing", "failed"]), name="one_open_asset_deletion"),
        ]}),
    ]
