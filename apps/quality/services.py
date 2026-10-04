from datetime import timedelta
from django.conf import settings
from django.db.models import Count
from django.utils import timezone
from apps.sources.models import ImportBatch, SourceRecord
from apps.suppliers.models import MergeCandidate
from .models import EcologySnapshot

def ratio(value, total):
    return value / total if total else 0.0

def calculate_snapshot():
    records = SourceRecord.objects.all()
    total = records.count()
    total_bytes = ImportBatch.objects.filter(status=ImportBatch.Status.COMPLETED).aggregate(v=models.Sum("size_bytes"))["v"] or 0
    duplicate_groups = list(records.values("fingerprint").annotate(c=Count("id")).filter(c__gt=1))
    duplicate_count = sum(group["c"] - 1 for group in duplicate_groups)
    stale = records.filter(source_updated_at__lt=timezone.now() - timedelta(days=settings.STALE_DAYS)).count()
    incomplete = records.filter(Q(name="") | Q(inn="")).count()
    invalid = records.filter(is_valid=False).count()
    conflict = MergeCandidate.objects.filter(state=MergeCandidate.State.PENDING).count()
    volume_score = max(0.0, 1 - min(total_bytes / max(settings.DATA_VOLUME_BUDGET_BYTES, 1), 1))
    redundancy_score = 1 - ratio(duplicate_count, total)
    relevance_score = 1 - ratio(stale, total)
    quality_score = 1 - min(1.0, 0.45 * ratio(incomplete, total) + 0.35 * ratio(invalid, total) + 0.20 * ratio(conflict, total))
    ecology_index = 100 * (0.15 * volume_score + 0.25 * redundancy_score + 0.20 * relevance_score + 0.40 * quality_score)
    recommendations = []
    if duplicate_count: recommendations.append({"action": "Дедупликация", "effect": f"Удалить до {duplicate_count} избыточных записей"})
    if stale: recommendations.append({"action": "Актуализация", "effect": f"Проверить {stale} устаревших записей"})
    if invalid: recommendations.append({"action": "Очистка", "effect": f"Исправить {invalid} невалидных записей"})
    return EcologySnapshot.objects.create(total_records=total, total_bytes=total_bytes, duplicate_ratio=ratio(duplicate_count, total), stale_ratio=ratio(stale, total), incomplete_ratio=ratio(incomplete, total), invalid_ratio=ratio(invalid, total), conflict_ratio=min(1.0, ratio(conflict, total)), volume_score=volume_score, redundancy_score=redundancy_score, relevance_score=relevance_score, quality_score=quality_score, ecology_index=ecology_index, projected_freed_bytes=int(total_bytes * ratio(duplicate_count, total)), recommendations=recommendations)

from django.db import models
from django.db.models import Q
