import hashlib
import shutil
from pathlib import Path
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError, SuspiciousFileOperation
from django.core.files.storage import FileSystemStorage
from django.db import transaction
from django.utils import timezone
from apps.audit.services import append_event
from apps.common.permissions import can_manage_data, has_role
from apps.quality.models import FileAsset
from .models import ImportBatch, DataSource, DeletionRequest
from .lifecycle import retention_basis, expiration


def _object(request):
    batch_id = request.batch_id or request.asset.batch_id
    batch = ImportBatch.objects.select_for_update().get(pk=batch_id)
    obj = FileAsset.objects.select_for_update().get(pk=request.asset_id) if request.asset_id else batch
    source = DataSource.objects.select_for_update().get(pk=batch.source_id)
    return obj, batch, source


def deletion_basis(obj, batch, source):
    if not obj.archived_at or obj.file_deleted_at:
        raise ValidationError("Удаление доступно только для архивного файла, который ещё не удалён.")
    if isinstance(obj, FileAsset) and obj.role == FileAsset.Role.BACKUP:
        raise ValidationError("Резервные копии исключены из очистки файлов наборов.")
    rule = retention_basis(source, obj.retention_days if isinstance(obj, FileAsset) else None)
    result, deadline = expiration(obj.source_created_at, rule["days"], timezone.now())
    if result != "expired":
        raise ValidationError("Срок хранения не истёк или его нельзя определить.")
    if not obj.file:
        raise ValidationError("У объекта нет учтённого файла.")
    shared = ImportBatch.objects.filter(file=obj.file.name, file_deleted_at__isnull=True)
    copies = FileAsset.objects.filter(file=obj.file.name, file_deleted_at__isnull=True)
    if isinstance(obj, FileAsset):
        copies = copies.exclude(pk=obj.pk)
    else:
        shared = shared.exclude(pk=obj.pk)
    if shared.exists() or copies.exists():
        raise ValidationError("Физический путь используется другими объектами; удаление запрещено.")
    return {**rule, "owner_id": source.owner_id, "source_id": source.pk, "batch_id": batch.pk,
            "archived_at": obj.archived_at.isoformat(), "generation": obj.archive_generation,
            "created": obj.source_created_at.isoformat(), "deadline": deadline.isoformat(),
            "path": obj.file.name, "name": obj.name if isinstance(obj, FileAsset) else obj.original_name,
            "bytes": obj.size_bytes, "sha256": obj.checksum_sha256}


def local_path(field):
    if not isinstance(field.storage, FileSystemStorage):
        raise ValidationError("Удаление поддерживает только локальное хранилище.")
    root = Path(settings.MEDIA_ROOT).resolve()
    try:
        raw = Path(field.path)
    except (SuspiciousFileOperation, ValueError):
        raise ValidationError("Небезопасный путь файла; удаление запрещено.")
    path = raw.resolve()
    if path == root or root not in path.parents:
        raise ValidationError("Путь вне каталога данных.")
    for parent in (raw, *raw.parents):
        if parent.is_symlink():
            raise ValidationError("Символические ссылки не допускаются.")
        if parent == root:
            break
    return path


def fingerprint_file(path):
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            size += len(chunk); digest.update(chunk)
    return size, digest.hexdigest()


@transaction.atomic
def request_deletion(object_id, user, reason, *, asset=False):
    if not has_role(user, "Владелец данных", "Data Steward", "Администратор"):
        raise PermissionDenied
    if not reason.strip() or len(reason) > 500:
        raise ValidationError("Укажите основание удаления (до 500 символов).")
    provisional = DeletionRequest(asset_id=object_id) if asset else DeletionRequest(batch_id=object_id)
    obj, batch, source = _object(provisional)
    if not can_manage_data(user) and source.owner_id != user.pk:
        raise PermissionDenied
    basis = deletion_basis(obj, batch, source)
    request = DeletionRequest.objects.create(asset=obj if asset else None, batch=None if asset else batch,
                                            requested_by=user, reason=reason.strip(), basis=basis)
    append_event(actor=user, action="DELETION_REQUESTED", entity_type="DeletionRequest", entity_id=request.pk,
                 after={"basis": basis, "reason": request.reason})
    return request


@transaction.atomic
def decide_deletion(request_id, user, *, confirm):
    if not can_manage_data(user):
        raise PermissionDenied
    request = DeletionRequest.objects.select_for_update().get(pk=request_id)
    if request.state != DeletionRequest.State.PENDING:
        raise ValidationError("Запрос уже рассмотрен.")
    if confirm and request.requested_by_id == user.pk:
        raise PermissionDenied("Нельзя подтверждать собственный запрос, включая совмещённые роли.")
    obj, batch, source = _object(request)
    if confirm and deletion_basis(obj, batch, source) != request.basis:
        raise ValidationError("Основание изменилось: отклоните запрос и создайте новый.")
    request.state = DeletionRequest.State.CONFIRMED if confirm else DeletionRequest.State.REJECTED
    request.confirmed_by, request.confirmed_at = user, timezone.now()
    request.save(update_fields=["state", "confirmed_by", "confirmed_at", "updated_at"])
    append_event(actor=user, action="DELETION_CONFIRMED" if confirm else "DELETION_REJECTED",
                 entity_type="DeletionRequest", entity_id=request.pk, after={"state": request.state})


@transaction.atomic
def cancel_deletion(request_id, user):
    if not has_role(user, "Владелец данных", "Data Steward", "Администратор"):
        raise PermissionDenied
    request = DeletionRequest.objects.select_for_update().get(pk=request_id)
    _, _, source = _object(request)
    if not can_manage_data(user) and (request.requested_by_id != user.pk or source.owner_id != user.pk):
        raise PermissionDenied
    if request.state not in (DeletionRequest.State.PENDING, DeletionRequest.State.CONFIRMED, DeletionRequest.State.FAILED):
        raise ValidationError("Отмена недоступна в этом состоянии.")
    request.state = DeletionRequest.State.CANCELLED
    request.save(update_fields=["state", "updated_at"])
    append_event(actor=user, action="DELETION_CANCELLED", entity_type="DeletionRequest", entity_id=request.pk)


def execute_deletion(request_id, user):
    if not has_role(user, "Администратор"):
        raise PermissionDenied
    # Durable intent must precede the filesystem operation. A per-request process lock
    # (provided by storage_guard) spans both commits, preventing concurrent executors.
    from .storage_guard import exclusive_operation
    with exclusive_operation():
        user.refresh_from_db(fields=["is_superuser", "is_active"])
        if not user.is_active or not has_role(user, "Администратор"):
            raise PermissionDenied
        with transaction.atomic():
            request = DeletionRequest.objects.select_for_update().get(pk=request_id)
            if request.state == DeletionRequest.State.DONE:
                return request
            if request.state not in (DeletionRequest.State.CONFIRMED, DeletionRequest.State.FAILED, DeletionRequest.State.EXECUTING):
                raise ValidationError("Сначала требуется подтверждение запроса.")
            if not request.confirmed_by_id or request.confirmed_by_id == request.requested_by_id:
                raise PermissionDenied("Нет допустимого подтверждения.")
            if not request.confirmed_by.is_active or not can_manage_data(request.confirmed_by):
                raise PermissionDenied("Подтверждающий больше не имеет полномочий.")
            obj, batch, source = _object(request)
            if deletion_basis(obj, batch, source) != request.basis:
                raise ValidationError("Основание изменилось: требуется новый запрос и подтверждение.")
            path = local_path(obj.file)
            try:
                exists = path.exists()
                measured = fingerprint_file(path) if exists else None
                if measured and measured != (request.basis["bytes"], request.basis["sha256"]):
                    raise ValidationError("Размер или SHA-256 файла изменился; удаление запрещено.")
            except OSError:
                raise ValidationError("Не удалось проверить файл; удаление не выполнено.")
            # A missing file on recovery cannot prove how much space this operation freed.
            removed = None if not exists and request.intent.get("existed") else 0 if not exists else measured[0]
            free_before = shutil.disk_usage(settings.MEDIA_ROOT).free
            request.intent = {"existed": exists or request.intent.get("existed", False), "verified_bytes": measured[0] if measured else request.intent.get("verified_bytes"), "path": str(path), "disk_free_before": free_before}
            request.state, request.executed_by = DeletionRequest.State.EXECUTING, user
            request.save(update_fields=["intent", "state", "executed_by", "updated_at"])
            append_event(actor=user, action="DELETION_INTENT", entity_type="DeletionRequest", entity_id=request.pk,
                         after={"existed": exists, "verified_bytes": measured[0] if measured else None})
        try:
            if exists:
                path.unlink()
            if path.exists():
                raise OSError("Файл остался в хранилище")
        except OSError:
            with transaction.atomic():
                DeletionRequest.objects.filter(pk=request.pk).update(state="failed", error_message="Удаление не завершено; доступен контролируемый повтор.")
                append_event(actor=user, action="DELETION_FAILED", entity_type="DeletionRequest", entity_id=request.pk)
            raise ValidationError("Не удалось удалить файл. Результат сохранён, повтор доступен администратору.")
        with transaction.atomic():
            request = DeletionRequest.objects.select_for_update().get(pk=request.pk)
            obj, _, _ = _object(request)
            obj.file_deleted_at = timezone.now()
            obj.save(update_fields=["file_deleted_at", "updated_at"])
            request.state, request.finished_at, request.removed_bytes = DeletionRequest.State.DONE, obj.file_deleted_at, removed
            request.error_message = ""
            free_after = shutil.disk_usage(settings.MEDIA_ROOT).free
            request.intent.update(disk_free_after=free_after, disk_free_delta=free_after-free_before if removed is not None else None)
            request.save(update_fields=["state", "finished_at", "removed_bytes", "error_message", "intent", "updated_at"])
            append_event(actor=user, action="DELETION_COMPLETED", entity_type="DeletionRequest", entity_id=request.pk,
                         after={"removed_file_bytes": removed, "disk_free_delta": request.intent["disk_free_delta"], "file_deleted_at": obj.file_deleted_at.isoformat()})
        return request
