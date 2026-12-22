from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import models
from django.utils import timezone


class AuditQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise PermissionDenied("События аудита неизменяемы.")

    def delete(self):
        raise PermissionDenied("События аудита нельзя удалять.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise PermissionDenied("События аудита неизменяемы.")

    def bulk_create(self, objs, **kwargs):
        raise PermissionDenied("Создавайте события через append_event.")


class AuditEvent(models.Model):
    objects = AuditQuerySet.as_manager()
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    hash_version = models.PositiveSmallIntegerField(default=2, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=64, db_index=True)
    entity_type = models.CharField(max_length=128)
    entity_id = models.CharField(max_length=128)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    previous_hash = models.CharField(max_length=64, blank=True)
    event_hash = models.CharField(max_length=64, unique=True)
    class Meta:
        ordering = ["-created_at", "-id"]
        permissions = [("export_audit", "Can export audit log")]
    def save(self, *args, **kwargs):
        if self.pk:
            raise PermissionDenied("События аудита неизменяемы.")
        return super().save(*args, **kwargs)
    def delete(self, *args, **kwargs):
        raise PermissionDenied("События аудита нельзя удалять.")
