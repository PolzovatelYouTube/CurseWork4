from django.conf import settings
from django.db import models
from apps.common.models import TimeStampedModel
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
import uuid

class DataSource(TimeStampedModel):
    class Kind(models.TextChoices):
        CSV = "csv", "CSV"
        EXCEL = "excel", "Excel"
        API = "api", "API"
    name = models.CharField(max_length=160, unique=True)
    code = models.SlugField(max_length=64, unique=True)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="data_sources")
    endpoint_url = models.URLField(blank=True)
    active = models.BooleanField(default=True)
    last_accessed_at = models.DateTimeField(null=True, blank=True)
    last_verified_at = models.DateTimeField(null=True, blank=True)
    retention_days = models.PositiveIntegerField(default=1095)
    category = models.CharField(max_length=120, blank=True)
    department = models.CharField(max_length=120, blank=True)
    def __str__(self):
        return self.name

class ImportBatch(TimeStampedModel):
    class Status(models.TextChoices):
        QUEUED = "queued", "В очереди"
        PROCESSING = "processing", "Обрабатывается"
        COMPLETED = "completed", "Завершён"
        FAILED = "failed", "Ошибка"
    source = models.ForeignKey(DataSource, on_delete=models.PROTECT, related_name="imports")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    original_name = models.CharField(max_length=255)
    file = models.FileField(upload_to="imports/%Y/%m/", blank=True)
    checksum_sha256 = models.CharField(max_length=64, db_index=True)
    size_bytes = models.PositiveBigIntegerField(default=0)
    row_count = models.PositiveIntegerField(default=0)
    valid_count = models.PositiveIntegerField(default=0)
    invalid_count = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    error_message = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    source_created_at = models.DateTimeField(null=True, blank=True)
    source_modified_at = models.DateTimeField(null=True, blank=True)
    last_verified_at = models.DateTimeField(null=True, blank=True)
    last_accessed_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    archive_generation = models.PositiveIntegerField(default=0)
    file_deleted_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "checksum_sha256"], name="unique_source_checksum")]
        permissions = [("run_import", "Can run data import")]


class RetentionRule(TimeStampedModel):
    category = models.CharField(max_length=120)
    version = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    retention_days = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    enabled = models.BooleanField(default=True)
    reason = models.CharField(max_length=500)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["category", "version"], name="unique_retention_version")]

    def clean(self):
        super().clean()
        self.category = self.category.strip()
        if not self.category:
            raise ValidationError({"category": "Укажите категорию."})
        if not self.reason.strip():
            raise ValidationError({"reason": "Укажите основание."})

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Правило неизменяемо: создайте новую версию.")
        self.full_clean()
        return super().save(*args, **kwargs)


class ArchiveAction(models.Model):
    batch = models.ForeignKey(ImportBatch, null=True, blank=True, on_delete=models.PROTECT, related_name="archive_actions")
    asset = models.ForeignKey("quality.FileAsset", null=True, blank=True, on_delete=models.PROTECT, related_name="archive_actions")
    generation = models.PositiveIntegerField()
    checked_at = models.DateTimeField()
    basis = models.JSONField()

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(models.Q(batch__isnull=False, asset__isnull=True) | models.Q(batch__isnull=True, asset__isnull=False)), name="archive_one_object"),
            models.UniqueConstraint(fields=["batch", "generation"], name="unique_batch_archive"),
            models.UniqueConstraint(fields=["asset", "generation"], name="unique_asset_archive"),
        ]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError("Действие архивирования неизменяемо.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("История архивирования сохраняется.")


class DeletionRequest(TimeStampedModel):
    class State(models.TextChoices):
        PENDING = "pending", "Ожидает подтверждения"
        CONFIRMED = "confirmed", "Подтверждён"
        EXECUTING = "executing", "Исполняется"
        DONE = "done", "Исполнен"
        REJECTED = "rejected", "Отклонён"
        CANCELLED = "cancelled", "Отменён"
        FAILED = "failed", "Ошибка"
    batch = models.ForeignKey(ImportBatch, null=True, blank=True, on_delete=models.PROTECT)
    asset = models.ForeignKey("quality.FileAsset", null=True, blank=True, on_delete=models.PROTECT)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="deletions_requested")
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="deletions_confirmed")
    executed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="deletions_executed")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    reason = models.CharField(max_length=500)
    basis = models.JSONField()
    error_message = models.CharField(max_length=500, blank=True)
    removed_bytes = models.PositiveBigIntegerField(null=True, blank=True)
    intent = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(models.Q(batch__isnull=False, asset__isnull=True) | models.Q(batch__isnull=True, asset__isnull=False)), name="deletion_one_object"),
            models.UniqueConstraint(fields=["batch"], condition=models.Q(state__in=["pending", "confirmed", "executing", "failed"]), name="one_open_batch_deletion"),
            models.UniqueConstraint(fields=["asset"], condition=models.Q(state__in=["pending", "confirmed", "executing", "failed"]), name="one_open_asset_deletion"),
        ]


class StorageJob(TimeStampedModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operation = models.CharField(max_length=16, choices=[("full", "Полная копия"), ("incremental", "Инкрементальная копия"), ("restore", "Восстановление")])
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    state = models.CharField(max_length=16, default="queued", choices=[("queued", "В очереди"), ("running", "Исполняется"), ("done", "Завершён"), ("failed", "Ошибка")])
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    manifest_sha256 = models.CharField(max_length=64, blank=True)
    report = models.JSONField(default=dict)
    error_message = models.CharField(max_length=500, blank=True)

    def __str__(self):
        return f"{self.get_operation_display()} · {self.pk}"

class SourceRecord(TimeStampedModel):
    batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT, related_name="records")
    source = models.ForeignKey(DataSource, on_delete=models.PROTECT, related_name="records")
    source_record_id = models.CharField(max_length=128, blank=True)
    name = models.CharField(max_length=255, blank=True)
    inn = models.CharField(max_length=12, blank=True, db_index=True)
    kpp = models.CharField(max_length=9, blank=True)
    ogrn = models.CharField(max_length=15, blank=True)
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=32, blank=True)
    email = models.EmailField(blank=True, db_index=True)
    bank_details = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=32, blank=True)
    source_updated_at = models.DateTimeField(null=True, blank=True)
    normalized = models.JSONField(default=dict, blank=True)
    raw_payload = models.JSONField(default=dict)
    fingerprint = models.CharField(max_length=64, db_index=True)
    is_valid = models.BooleanField(default=False)
    validation_errors = models.JSONField(default=list)
    golden_record = models.ForeignKey("suppliers.GoldenSupplier", null=True, blank=True, on_delete=models.PROTECT, related_name="source_records")
    class Meta:
        indexes = [models.Index(fields=["source", "source_record_id"]), models.Index(fields=["inn", "email"])]
        permissions = [("view_own_sourcerecord", "Can view own source records")]
