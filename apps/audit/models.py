from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import models
class AuditEvent(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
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
