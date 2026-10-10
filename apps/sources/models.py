from django.conf import settings
from django.db import models
from apps.common.models import TimeStampedModel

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
    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "checksum_sha256"], name="unique_source_checksum")]
        permissions = [("run_import", "Can run data import")]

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
