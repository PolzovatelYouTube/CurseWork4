from django.db import models
from apps.common.models import TimeStampedModel
from django.conf import settings
from django.core.exceptions import ValidationError
import math


def default_weights():
    return {"volume": .15, "redundancy": .25, "relevance": .20, "quality": .40}


def default_quality_weights():
    return {"incomplete": .40, "invalid": .30, "conflict": .20, "anomaly": .10}


class MetricConfiguration(TimeStampedModel):
    name = models.CharField(max_length=120)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    weights = models.JSONField(default=default_weights)
    quality_weights = models.JSONField(default=default_quality_weights)
    volume_budget_bytes = models.PositiveBigIntegerField(default=1000000000)
    stale_days = models.PositiveIntegerField(default=365)
    unused_days = models.PositiveIntegerField(default=365)
    price_per_gb = models.FloatField(null=True, blank=True)
    energy_per_gb = models.FloatField(null=True, blank=True)
    coefficient_source = models.CharField(max_length=500, blank=True)

    def clean(self):
        super().clean()
        errors = {}
        for field, keys in (("weights", default_weights()), ("quality_weights", default_quality_weights())):
            value = getattr(self, field)
            valid = isinstance(value, dict) and set(value) == set(keys)
            if valid:
                valid = all(type(x) in (int, float) and math.isfinite(x) and 0 <= x <= 1 for x in value.values())
            if not valid or not math.isclose(sum(value.values()) if valid else 0, 1, rel_tol=0, abs_tol=1e-9):
                errors[field] = "Задайте все разрешённые веса в [0, 1] с суммой 1."
        for field in ("volume_budget_bytes", "stale_days", "unused_days"):
            if type(getattr(self, field)) is not int or getattr(self, field) <= 0:
                errors[field] = "Требуется положительное целое число."
        for field in ("price_per_gb", "energy_per_gb"):
            value = getattr(self, field)
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0 or value > 1e12):
                errors[field] = "Требуется конечный коэффициент в диапазоне от 0 до 10¹²."
        if (self.price_per_gb is not None or self.energy_per_gb is not None) and not (self.coefficient_source or "").strip():
            errors["coefficient_source"] = "Укажите происхождение оценочных коэффициентов."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Конфигурация неизменяема: создайте новую версию.")
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} (версия {self.pk or 'новая'})"


class FileAsset(TimeStampedModel):
    """Отдельный учтённый объект хранения, связанный с исходным импортом."""
    class Role(models.TextChoices):
        BACKUP = "backup", "Резервная копия"
        DERIVED = "derived", "Производная копия"

    batch = models.ForeignKey("sources.ImportBatch", on_delete=models.PROTECT, related_name="file_assets")
    file = models.FileField(upload_to="inventory/%Y/%m/")
    name = models.CharField(max_length=255)
    role = models.CharField(max_length=16, choices=Role.choices)
    size_bytes = models.PositiveBigIntegerField()
    checksum_sha256 = models.CharField(max_length=64)
    source_created_at = models.DateTimeField(null=True, blank=True)
    source_modified_at = models.DateTimeField(null=True, blank=True)
    last_verified_at = models.DateTimeField(null=True, blank=True)
    last_accessed_at = models.DateTimeField(null=True, blank=True)
    retention_days = models.PositiveIntegerField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    archive_generation = models.PositiveIntegerField(default=0)
    file_deleted_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
class QualityIssue(TimeStampedModel):
    class Severity(models.TextChoices):
        INFO = "info", "Информация"
        WARNING = "warning", "Предупреждение"
        ERROR = "error", "Ошибка"
    record = models.ForeignKey("sources.SourceRecord", on_delete=models.PROTECT, related_name="quality_issues")
    rule_code = models.CharField(max_length=64, db_index=True)
    field_name = models.CharField(max_length=64, blank=True)
    severity = models.CharField(max_length=16, choices=Severity.choices)
    message = models.CharField(max_length=500)
    resolved = models.BooleanField(default=False)

class EcologySnapshot(TimeStampedModel):
    total_records = models.PositiveIntegerField(default=0)
    total_bytes = models.PositiveBigIntegerField(default=0)
    duplicate_ratio = models.FloatField(default=None, null=True)
    stale_ratio = models.FloatField(default=None, null=True)
    incomplete_ratio = models.FloatField(default=None, null=True)
    invalid_ratio = models.FloatField(default=None, null=True)
    conflict_ratio = models.FloatField(default=None, null=True)
    volume_score = models.FloatField(default=None, null=True)
    redundancy_score = models.FloatField(default=None, null=True)
    relevance_score = models.FloatField(default=None, null=True)
    quality_score = models.FloatField(default=None, null=True)
    ecology_index = models.FloatField(null=True, default=None)
    projected_freed_bytes = models.PositiveBigIntegerField(default=0)
    recommendations = models.JSONField(default=list)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    configuration = models.ForeignKey(MetricConfiguration, null=True, blank=True, on_delete=models.PROTECT)
    configuration_values = models.JSONField(default=dict)
    metrics = models.JSONField(default=dict)
    methodology_version = models.CharField(max_length=32, default="legacy")
