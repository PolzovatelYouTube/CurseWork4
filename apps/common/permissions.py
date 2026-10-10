from functools import wraps
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

ROLES = ("Владелец данных", "Data Steward", "Администратор", "Аудитор")

def has_role(user, *roles):
    return user.is_authenticated and (user.is_superuser or user.groups.filter(name__in=roles).exists())

def can_manage_data(user):
    return has_role(user, "Data Steward", "Администратор")

def can_view_all(user):
    return has_role(user, "Data Steward", "Администратор", "Аудитор")

def visible_sources(user, queryset):
    if can_view_all(user):
        return queryset
    return queryset.filter(owner=user) if has_role(user, "Владелец данных") else queryset.none()

def visible_imports(user, queryset):
    if can_view_all(user):
        return queryset
    return queryset.filter(source__owner=user) if has_role(user, "Владелец данных") else queryset.none()

def visible_suppliers(user, queryset):
    if can_view_all(user):
        return queryset
    return queryset.filter(source_records__source__owner=user).distinct() if has_role(user, "Владелец данных") else queryset.none()

def role_required(*roles):
    def decorator(view):
        @login_required
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if has_role(request.user, *roles):
                return view(request, *args, **kwargs)
            raise PermissionDenied("Недостаточно прав для выполнения операции.")
        return wrapped
    return decorator
