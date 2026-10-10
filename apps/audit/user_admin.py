from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin, GroupAdmin
from django.contrib.auth.models import Group
from .services import append_event
from apps.common.permissions import has_role


class AdministratorOnlyMixin:
    def has_module_permission(self, request):
        return has_role(request.user, "Администратор")

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        before = None
        if change:
            previous = type(obj).objects.get(pk=obj.pk)
            before = {"name": str(previous), "groups": list(previous.groups.values_list("name", flat=True)), "active": previous.is_active, "staff": previous.is_staff} if hasattr(previous, "groups") else {"name": previous.name, "permissions": list(previous.permissions.values_list("pk", flat=True))}
        super().save_model(request, obj, form, change)
        form._role_audit_before = before

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        obj = form.instance
        after = {"name": str(obj), "groups": list(obj.groups.values_list("name", flat=True)), "active": obj.is_active, "staff": obj.is_staff} if hasattr(obj, "groups") else {"name": obj.name, "permissions": list(obj.permissions.values_list("pk", flat=True))}
        append_event(actor=request.user, action="USER_ROLES_UPDATED" if hasattr(obj, "groups") else "ROLE_UPDATED", entity_type=type(obj).__name__, entity_id=obj.pk, before=getattr(form, "_role_audit_before", None), after=after)


class RoleUserAdmin(AdministratorOnlyMixin, UserAdmin):
    def get_readonly_fields(self, request, obj=None):
        return () if request.user.is_superuser else ("is_superuser", "user_permissions")


class RoleGroupAdmin(AdministratorOnlyMixin, GroupAdmin):
    pass


for model, model_admin in ((get_user_model(), RoleUserAdmin), (Group, RoleGroupAdmin)):
    if admin.site.is_registered(model):
        admin.site.unregister(model)
    admin.site.register(model, model_admin)
