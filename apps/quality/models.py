from django.db import models
from apps.common.models import TimeStampedModel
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
    duplicate_ratio = models.FloatField(default=0)
    stale_ratio = models.FloatField(default=0)
    incomplete_ratio = models.FloatField(default=0)
    invalid_ratio = models.FloatField(default=0)
    conflict_ratio = models.FloatField(default=0)
    volume_score = models.FloatField(default=1)
    redundancy_score = models.FloatField(default=1)
    relevance_score = models.FloatField(default=1)
    quality_score = models.FloatField(default=1)
    ecology_index = models.FloatField(default=1)
    projected_freed_bytes = models.PositiveBigIntegerField(default=0)
    recommendations = models.JSONField(default=list)
