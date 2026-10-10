from django.contrib import admin
from .models import GoldenSupplier, GoldenSupplierVersion, MergeCandidate
from .forms import GoldenSupplierForm
from .services import save_supplier
from apps.common.admin import ReadOnlyRoleAdmin
from apps.common.permissions import can_manage_data

@admin.register(GoldenSupplier)
class GoldenSupplierAdmin(ReadOnlyRoleAdmin):
    form = GoldenSupplierForm
    readonly_fields = ("id", "created_at", "updated_at", "created_by", "updated_by", "last_verified_at", "merged_into")

    def get_readonly_fields(self, request, obj=None):
        return self.readonly_fields if self.has_change_permission(request, obj) else super().get_readonly_fields(request, obj)

    def has_add_permission(self, request):
        return can_manage_data(request.user)

    def has_change_permission(self, request, obj=None):
        return can_manage_data(request.user) and (obj is None or obj.merged_into_id is None)

    def save_model(self, request, obj, form, change):
        save_supplier(form, request.user, reason="Изменение через административный интерфейс")

admin.site.register(GoldenSupplierVersion, ReadOnlyRoleAdmin)
admin.site.register(MergeCandidate, ReadOnlyRoleAdmin)
