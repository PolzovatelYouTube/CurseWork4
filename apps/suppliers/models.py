import uuid
from django.conf import settings
from django.db import models
from apps.common.models import TimeStampedModel

class GoldenSupplier(TimeStampedModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    inn = models.CharField(max_length=12, db_index=True)
    merged_into = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="merged_predecessors")
    kpp = models.CharField(max_length=9, blank=True)
    ogrn = models.CharField(max_length=15, blank=True)
    address = models.TextField(blank=True)
    phone = models.CharField(max_length=32, blank=True)
    email = models.EmailField(blank=True)
    bank_details = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=32, default="active")
    last_verified_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="golden_created")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="golden_updated")
    class Meta:
        constraints = [models.UniqueConstraint(fields=["inn"], condition=models.Q(merged_into__isnull=True), name="unique_live_supplier_inn")]
        permissions = [("merge_golden_supplier", "Can merge supplier records"), ("verify_golden_supplier", "Can verify golden supplier")]
    def __str__(self):
        return f"{self.name} ({self.inn})"

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk, merged_into__isnull=False).exists():
            from django.core.exceptions import ValidationError
            raise ValidationError("Исторический эталон доступен только для чтения.")
        return super().save(*args, **kwargs)

class GoldenSupplierVersion(models.Model):
    golden = models.ForeignKey(GoldenSupplier, on_delete=models.PROTECT, related_name="versions")
    version = models.PositiveIntegerField()
    snapshot = models.JSONField()
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    changed_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["golden", "version"], name="unique_golden_version")]

class MergeCandidate(TimeStampedModel):
    class State(models.TextChoices):
        PENDING = "pending", "Ожидает"
        APPROVED = "approved", "Подтверждено"
        REJECTED = "rejected", "Отклонено"
    left_record = models.ForeignKey("sources.SourceRecord", on_delete=models.PROTECT, related_name="merge_left")
    right_record = models.ForeignKey("sources.SourceRecord", on_delete=models.PROTECT, related_name="merge_right")
    exact_reasons = models.JSONField(default=list)
    name_similarity = models.FloatField(default=0)
    confidence = models.FloatField()
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    decided_at = models.DateTimeField(null=True, blank=True)
    comment = models.TextField(blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["left_record", "right_record"], name="unique_merge_pair")]
