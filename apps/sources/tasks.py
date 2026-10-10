from celery import shared_task
from kombu.exceptions import OperationalError
from django.db import transaction
from django.utils import timezone
from apps.audit.services import append_event
from .models import ImportBatch
from .services import process_batch

def enqueue_import(batch_id, user, retry=False):
    with transaction.atomic():
        batch = ImportBatch.objects.select_for_update().get(pk=batch_id)
        if batch.archived_at:
            return False
        if retry and batch.status != ImportBatch.Status.FAILED:
            return False
        if batch.status not in (ImportBatch.Status.QUEUED, ImportBatch.Status.FAILED):
            return False
        batch.status = ImportBatch.Status.QUEUED
        batch.error_message = ""
        batch.finished_at = None
        batch.save(update_fields=["status", "error_message", "finished_at"])
        try:
            process_import.delay(batch.pk)
        except (OperationalError, OSError):
            batch.status = ImportBatch.Status.FAILED
            batch.error_message = "Очередь недоступна. Повторите отправку сохранённой партии позже."
            batch.finished_at = timezone.now()
            batch.save(update_fields=["status", "error_message", "finished_at"])
            append_event(actor=user, action="IMPORT_QUEUE_FAILED", entity_type="ImportBatch", entity_id=batch.pk, after={"error": batch.error_message})
            return False
        append_event(actor=user, action="IMPORT_QUEUED", entity_type="ImportBatch", entity_id=batch.pk)
        return True

@shared_task(autoretry_for=(OSError,), retry_backoff=True, max_retries=3)
def process_import(batch_id):
    from .storage_guard import operation
    with operation():
        return process_batch(batch_id)


@shared_task
def archive_expired():
    from .storage_guard import operation
    with operation():
        return _archive_expired()


def _archive_expired():
    from collections import Counter
    from apps.quality.models import FileAsset
    from .lifecycle import archive_object
    now = timezone.now()
    results = Counter()
    for model, asset in ((ImportBatch, False), (FileAsset, True)):
        for pk in model.objects.filter(archived_at__isnull=True).values_list("pk", flat=True).iterator():
            results[archive_object(pk, asset=asset, now=now)] += 1
    return dict(results)


@shared_task
def process_storage_job(job_id):
    from .backups import run_storage_job
    return run_storage_job(job_id)
