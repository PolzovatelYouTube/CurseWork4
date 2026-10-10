from datetime import timedelta
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from apps.audit.services import append_event
from apps.common.permissions import can_manage_data
from .models import DataSource, ImportBatch, RetentionRule, ArchiveAction

RETENTION_LABELS = {"expired": "Срок истёк", "within_term": "В пределах срока",
                    "unknown_date": "Дата создания неизвестна", "future_date": "Дата создания в будущем",
                    "unknown_rule": "Правило не задано или отключено", "invalid_date": "Некорректная дата",
                    "invalid_rule": "Срок за пределами поддерживаемых дат"}


def retention_preview(obj, source, now, *, asset=False):
    basis = retention_basis(source, obj.retention_days if asset else None)
    result, deadline = expiration(obj.source_created_at, basis["days"], now)
    return {**basis, "result": RETENTION_LABELS[result], "deadline": deadline}


def retention_basis(source, override=None):
    rule = RetentionRule.objects.filter(category=source.category.strip()).order_by("-version").first()
    basis = {"category": source.category, "rule_id": rule.pk if rule else None,
             "rule_version": rule.version if rule else None}
    if override is not None:
        days, origin = override, "file"
    elif rule:
        days, origin = (rule.retention_days if rule.enabled else None), "category"
    else:
        days, origin = source.retention_days, "source"
    basis.update(days=days if type(days) is int and days > 0 else None, origin=origin)
    return basis


def expiration(created, days, now):
    if not created:
        return "unknown_date", None
    if timezone.is_naive(created) or timezone.is_naive(now):
        return "invalid_date", None
    if created > now:
        return "future_date", None
    if type(days) is not int or days <= 0:
        return "unknown_rule", None
    try:
        deadline = created + timedelta(days=days)
    except OverflowError:
        return "invalid_rule", None
    return ("expired" if now > deadline else "within_term"), deadline


@transaction.atomic
def create_rule(form, user):
    if not can_manage_data(user):
        raise PermissionDenied
    # Serialize category version allocation, including creation of its first rule.
    list(DataSource.objects.select_for_update().order_by("pk"))
    rule = form.save(commit=False)
    rule.category = rule.category.strip()
    if not DataSource.objects.filter(category=rule.category).exists():
        raise ValidationError("Категория должна принадлежать существующему источнику.")
    rule.version = (RetentionRule.objects.filter(category=rule.category).aggregate(v=Max("version"))["v"] or 0) + 1
    rule.created_by = user
    rule.save()
    append_event(actor=user, action="RETENTION_RULE_CREATED", entity_type="RetentionRule", entity_id=rule.pk,
                 after={"category": rule.category, "version": rule.version, "days": rule.retention_days,
                        "enabled": rule.enabled, "reason": rule.reason})
    return rule


@transaction.atomic
def archive_object(object_id, *, asset=False, now=None):
    from apps.quality.models import FileAsset
    now = now or timezone.now()
    # Batch is the common lock for import, metadata, copy registration and archive.
    batch_id = FileAsset.objects.get(pk=object_id).batch_id if asset else object_id
    batch = ImportBatch.objects.select_for_update().get(pk=batch_id)
    source = DataSource.objects.select_for_update().get(pk=batch.source_id)
    obj = FileAsset.objects.select_for_update().get(pk=object_id) if asset else batch
    if obj.file_deleted_at:
        return "deleted"
    if obj.archived_at:
        return "already_archived"
    if batch.status in (ImportBatch.Status.QUEUED, ImportBatch.Status.PROCESSING):
        return "busy"
    basis = retention_basis(source, obj.retention_days if asset else None)
    result, deadline = expiration(obj.source_created_at, basis["days"], now)
    if result != "expired":
        return result
    basis.update(source_created_at=obj.source_created_at.isoformat(), deadline=deadline.isoformat(),
                 source_id=source.pk, result=result)
    action = ArchiveAction.objects.create(batch=None if asset else batch, asset=obj if asset else None,
                                         generation=obj.archive_generation, checked_at=now, basis=basis)
    obj.archived_at = now
    obj.save(update_fields=["archived_at", "updated_at"])
    append_event(actor=None, action="FILE_ARCHIVED" if asset else "IMPORT_ARCHIVED",
                 entity_type="FileAsset" if asset else "ImportBatch", entity_id=obj.pk,
                 after={"archived_at": now.isoformat()}, metadata={"archive_action": action.pk, **basis})
    return "archived"


@transaction.atomic
def restore_archive(object_id, user, *, asset=False):
    from apps.quality.models import FileAsset
    if not can_manage_data(user):
        raise PermissionDenied
    batch_id = FileAsset.objects.get(pk=object_id).batch_id if asset else object_id
    batch = ImportBatch.objects.select_for_update().get(pk=batch_id)
    obj = FileAsset.objects.select_for_update().get(pk=object_id) if asset else batch
    if obj.file_deleted_at:
        raise ValidationError("Файл удалён: архив нельзя вернуть в активное состояние.")
    if not obj.archived_at:
        return False
    before = obj.archived_at.isoformat()
    obj.archived_at = None
    obj.archive_generation += 1
    obj.save(update_fields=["archived_at", "archive_generation", "updated_at"])
    append_event(actor=user, action="ARCHIVE_REACTIVATED", entity_type="FileAsset" if asset else "ImportBatch",
                 entity_id=obj.pk, before={"archived_at": before},
                 after={"archived_at": None, "generation": obj.archive_generation})
    return True
