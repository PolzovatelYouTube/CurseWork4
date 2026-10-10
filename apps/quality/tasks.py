from celery import shared_task
from .services import calculate_snapshot
from apps.sources.models import DataSource
from django.contrib.auth import get_user_model
@shared_task
def refresh_metrics():
    from apps.sources.storage_guard import operation
    with operation():
        return _refresh_metrics()


def _refresh_metrics():
    snapshot = calculate_snapshot()
    for owner in get_user_model().objects.filter(pk__in=DataSource.objects.values_list("owner_id", flat=True)).iterator():
        calculate_snapshot(owner=owner)
    return snapshot.pk
