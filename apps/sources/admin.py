from django.contrib import admin
from .models import DataSource, ImportBatch, SourceRecord, RetentionRule, ArchiveAction, DeletionRequest, StorageJob
from .forms import DataSourceForm
from .metadata import save_source
from apps.common.admin import ReadOnlyRoleAdmin
from apps.common.permissions import can_manage_data

@admin.register(DataSource)
class DataSourceAdmin(ReadOnlyRoleAdmin):
    form = DataSourceForm
    readonly_fields = ("created_at", "updated_at", "last_accessed_at", "last_verified_at")

    def get_readonly_fields(self, request, obj=None):
        return self.readonly_fields if can_manage_data(request.user) else super().get_readonly_fields(request, obj)

    def has_add_permission(self, request):
        return can_manage_data(request.user)

    def has_change_permission(self, request, obj=None):
        return can_manage_data(request.user)

    def save_model(self, request, obj, form, change):
        save_source(form, request.user)

admin.site.register(ImportBatch, ReadOnlyRoleAdmin)
admin.site.register(SourceRecord, ReadOnlyRoleAdmin)
admin.site.register(RetentionRule, ReadOnlyRoleAdmin)
admin.site.register(ArchiveAction, ReadOnlyRoleAdmin)
admin.site.register(DeletionRequest, ReadOnlyRoleAdmin)
admin.site.register(StorageJob, ReadOnlyRoleAdmin)
