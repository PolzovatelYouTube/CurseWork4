from django.contrib import admin
from .models import AuditEvent
from apps.common.admin import ReadOnlyRoleAdmin
from apps.common.permissions import has_role
@admin.register(AuditEvent)
class AuditEventAdmin(ReadOnlyRoleAdmin):
    list_display = ("created_at", "actor", "action", "entity_type", "entity_id", "event_hash")
    readonly_fields = tuple(field.name for field in AuditEvent._meta.fields)
    def has_add_permission(self, request): return False
    def has_change_permission(self, request, obj=None): return False
    def has_delete_permission(self, request, obj=None): return False

    def has_view_permission(self, request, obj=None):
        return has_role(request.user, "Аудитор", "Администратор")

    def has_module_permission(self, request):
        return self.has_view_permission(request)

from . import user_admin
