from django.db import transaction
from apps.audit.services import append_event
from .models import DataSource
from apps.common.permissions import can_manage_data, has_role
from django.core.exceptions import PermissionDenied

SOURCE_FIELDS = ("name", "code", "kind", "owner_id", "endpoint_url", "active", "retention_days", "category", "department")

def source_snapshot(source):
    return {field: getattr(source, field) for field in SOURCE_FIELDS}

@transaction.atomic
def save_source(form, user):
    source = form.save(commit=False)
    stored = DataSource.objects.select_for_update().get(pk=source.pk) if source.pk else None
    before = source_snapshot(stored) if stored else None
    if not can_manage_data(user):
        if not has_role(user, "Владелец данных") or (stored and stored.owner_id != user.pk):
            raise PermissionDenied("Источник больше не принадлежит вам.")
        source.owner = user
        source.retention_days = stored.retention_days if stored else 1095
    source.full_clean()
    source.save()
    append_event(actor=user, action="SOURCE_UPDATED" if before else "SOURCE_CREATED", entity_type="DataSource", entity_id=source.pk, before=before, after=source_snapshot(source))
    return source
