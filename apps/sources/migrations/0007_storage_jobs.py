import uuid
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("sources", "0006_file_deletion"), ("quality", "0005_deleted_files"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [migrations.CreateModel(name="StorageJob", fields=[
        ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
        ("created_at", models.DateTimeField(auto_now_add=True)), ("updated_at", models.DateTimeField(auto_now=True)),
        ("operation", models.CharField(choices=[("full", "Полная копия"), ("incremental", "Инкрементальная копия"), ("restore", "Восстановление")], max_length=16)),
        ("state", models.CharField(choices=[("queued", "В очереди"), ("running", "Исполняется"), ("done", "Завершён"), ("failed", "Ошибка")], default="queued", max_length=16)),
        ("started_at", models.DateTimeField(blank=True, null=True)), ("finished_at", models.DateTimeField(blank=True, null=True)),
        ("manifest_sha256", models.CharField(blank=True, max_length=64)), ("report", models.JSONField(default=dict)), ("error_message", models.CharField(blank=True, max_length=500)),
        ("parent", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="children", to="sources.storagejob")),
        ("requested_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
    ], options={"abstract": False})]
