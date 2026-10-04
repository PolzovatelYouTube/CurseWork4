from celery import shared_task
from .services import process_batch
@shared_task(autoretry_for=(OSError,), retry_backoff=True, max_retries=3)
def process_import(batch_id):
    return process_batch(batch_id)
