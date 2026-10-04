from celery import shared_task
from .services import calculate_snapshot
@shared_task
def refresh_metrics():
    return calculate_snapshot().pk
