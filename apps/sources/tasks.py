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
    return process_batch(batch_id)
