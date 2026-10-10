from django.contrib import admin
from apps.common.permissions import has_role, ROLES, can_view_all, visible_sources, visible_imports, visible_suppliers


class ReadOnlyRoleAdmin(admin.ModelAdmin):
    actions = None

    def has_module_permission(self, request):
        if self.model._meta.model_name == "storagejob":
            return has_role(request.user, "Администратор")
        return has_role(request.user, *ROLES)

    def has_view_permission(self, request, obj=None):
        if self.model._meta.model_name == "storagejob":
            return has_role(request.user, "Администратор")
        if not has_role(request.user, *ROLES):
            return False
        return obj is None or self.get_queryset(request).filter(pk=obj.pk).exists()

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_readonly_fields(self, request, obj=None):
        return tuple(field.name for field in self.model._meta.fields)

    def get_queryset(self, request):
        rows = super().get_queryset(request)
        name = self.model._meta.model_name
        if name == "storagejob":
            return rows if has_role(request.user, "Администратор") else rows.none()
        if name == "deletionrequest" and not can_view_all(request.user):
            from django.db.models import Q
            return rows.filter(Q(batch__source__owner=request.user) | Q(asset__batch__source__owner=request.user)) if has_role(request.user, "Владелец данных") else rows.none()
        if name == "datasource":
            return visible_sources(request.user, rows)
        if name == "importbatch":
            return visible_imports(request.user, rows)
        if name == "goldensupplier":
            return visible_suppliers(request.user, rows)
        if can_view_all(request.user):
            return rows
        if not has_role(request.user, "Владелец данных"):
            return rows.none()
        if name == "sourcerecord":
            return rows.filter(source__owner=request.user)
        if name == "qualityissue":
            return rows.filter(record__source__owner=request.user)
        return rows.none()
