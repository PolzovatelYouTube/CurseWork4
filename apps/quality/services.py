from collections import Counter, defaultdict
from datetime import datetime, timedelta
import hashlib
import json
from types import SimpleNamespace
import zlib
from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.db.models import Q, Sum
from apps.sources.models import ImportBatch, SourceRecord, DataSource, DeletionRequest
from apps.suppliers.models import GoldenSupplier, MergeCandidate
from .models import EcologySnapshot, MetricConfiguration, FileAsset
from .normalizers import normalize_record
from .validators import valid_inn

METHOD = "files-records-v1"


def ratio(value, total):
    return value / total if total else None


def configuration_values(config):
    return {"version": config.pk, "name": config.name, "weights": config.weights,
            "created_by": config.created_by_id, "created_at": config.created_at.isoformat() if config.created_at else None,
            "quality_weights": config.quality_weights, "volume_budget_bytes": config.volume_budget_bytes,
            "stale_days": config.stale_days, "unused_days": config.unused_days,
            "price_per_gb": config.price_per_gb, "energy_per_gb": config.energy_per_gb,
            "coefficient_source": config.coefficient_source, "gb_bytes": 1000000000,
            "period_days": 30, "currency": "RUB", "energy_unit": "kWh", "rules_version": "supplier-v1"}


def get_configuration():
    return MetricConfiguration.objects.order_by("-pk").first() or MetricConfiguration(
        name="Начальная гипотеза проекта", stale_days=settings.STALE_DAYS,
        unused_days=settings.STALE_DAYS, volume_budget_bytes=settings.DATA_VOLUME_BUDGET_BYTES)


def index_components(total, total_bytes, counts, config):
    scores = {"volume": max(0., 1 - min(total_bytes / config.volume_budget_bytes, 1)),
              "redundancy": 1 - counts["duplicate"] / total if total else None,
              "relevance": counts["current"] / total if total else None,
              "quality": 1 - sum(config.quality_weights[k] * counts[k] / total for k in config.quality_weights) if total else None}
    contributions = {k: 100 * config.weights[k] * v if v is not None else None for k, v in scores.items()}
    index = sum(contributions.values()) if total else None
    return scores, contributions, index


def estimate(byte_count, config):
    gb = byte_count / 1000000000
    return {"bytes": byte_count, "cost_rub": gb * config.price_per_gb if config.price_per_gb is not None else None,
            "energy_kwh": gb * config.energy_per_gb if config.energy_per_gb is not None else None}


def measure_file(field):
    """Local storage only: no network storage calls or persistent compressed copies."""
    from django.core.files.storage import FileSystemStorage
    if not field or not isinstance(field.storage, FileSystemStorage):
        return None
    compressor = zlib.compressobj(6, zlib.DEFLATED, 31)
    original = compressed = 0
    try:
        with field.open("rb") as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                original += len(chunk)
                compressed += len(compressor.compress(chunk))
            compressed += len(compressor.flush())
    except (OSError, ValueError):
        return None
    return original, compressed


def inventory(batches, now, config):
    from apps.sources.lifecycle import retention_basis, expiration
    objects = []
    seen = set()
    for batch in batches.order_by("pk"):
        if not batch.file or batch.file_deleted_at:
            continue
        source = batch.source
        objects.append({"id": f"batch:{batch.pk}", "storage_key": batch.file.name, "file": batch.file,
                        "name": batch.original_name, "bytes": batch.size_bytes, "sha256": batch.checksum_sha256,
                        "role": "original", "kind": source.kind, "category": source.category or "Не классифицировано",
                        "department": source.department or "Не классифицировано", "created": batch.source_created_at,
                        "modified": batch.source_modified_at.isoformat() if batch.source_modified_at else None,
                        "verified": batch.last_verified_at.isoformat() if batch.last_verified_at else None,
                        "accessed": batch.last_accessed_at, "retention_days": retention_basis(source)["days"],
                        "lifecycle": "archive" if batch.archived_at else "active"})
    for asset in FileAsset.objects.filter(batch__in=batches, file_deleted_at__isnull=True).select_related("batch__source").order_by("pk"):
        source = asset.batch.source
        objects.append({"id": f"asset:{asset.pk}", "storage_key": asset.file.name, "file": asset.file,
                        "name": asset.name, "bytes": asset.size_bytes, "sha256": asset.checksum_sha256,
                        "role": asset.role, "kind": source.kind, "category": source.category or "Не классифицировано",
                        "department": source.department or "Не классифицировано", "created": asset.source_created_at,
                        "modified": asset.source_modified_at.isoformat() if asset.source_modified_at else None,
                        "verified": asset.last_verified_at.isoformat() if asset.last_verified_at else None,
                        "accessed": asset.last_accessed_at, "retention_days": retention_basis(source, asset.retention_days)["days"],
                        "lifecycle": "archive" if asset.archived_at else "active"})
    unique = []
    for obj in objects:
        if obj["storage_key"] in seen:
            continue
        seen.add(obj["storage_key"])
        unique.append(obj)
    objects = unique
    hashes = set()
    distributions = {k: Counter() for k in ("kind", "category", "department", "role", "lifecycle")}
    ages = []
    counts = Counter()
    problematic = Counter()
    original_bytes = compressed_bytes = 0
    for obj in objects:
        for key in distributions:
            distributions[key][obj[key]] += obj["bytes"]
        checksum = obj["sha256"]
        duplicate = bool(checksum and (checksum, obj["bytes"]) in hashes)
        if checksum:
            hashes.add((checksum, obj["bytes"]))
        else:
            counts["unknown_checksum"] += 1
        accessed = obj["accessed"]
        old_access = bool(accessed and accessed <= now and accessed < now - timedelta(days=config.unused_days))
        counts["unused"] += old_access
        counts["unknown_access"] += accessed is None
        counts["future_access"] += bool(accessed and accessed > now)
        created = obj["created"]
        expired = False
        if created and created <= now:
            age = (now - created).total_seconds() / 86400
            ages.append(age)
            if obj["retention_days"] is not None:
                expired = expiration(created, obj["retention_days"], now)[0] == "expired"
            else:
                counts["unknown_retention"] += 1
        else:
            counts["unknown_retention"] += 1
            counts["unknown_created"] += created is None
            counts["future_created"] += bool(created and created > now)
        counts["expired"] += expired
        counts["duplicate_files"] += duplicate
        # Backups are recorded, but never automatically recommended for deletion.
        redundant = duplicate and obj["role"] != "backup"
        stale = old_access or expired
        bucket = "both" if redundant and stale else "redundant_only" if redundant else "stale_only" if stale else "other"
        problematic[bucket] += obj["bytes"]
        obj["duplicate"] = duplicate
        obj["stale"] = stale
        obj["deletion_candidate"] = redundant
        measured = measure_file(obj.pop("file"))
        if measured and measured[0] == obj["bytes"]:
            counts["compression_measured"] += 1
            original_bytes += measured[0]
            compressed_bytes += measured[1]
        else:
            counts["compression_unknown"] += 1
        obj["created"] = created.isoformat() if created else None
        obj["accessed"] = accessed.isoformat() if accessed else None
    total_bytes = sum(obj["bytes"] for obj in objects)
    return objects, {"file_count": len(objects), "total_bytes": total_bytes,
        "distributions": {k: dict(v) for k, v in distributions.items()}, "file_counts": dict(counts),
        "distribution_shares": {k: {label: ratio(value, total_bytes) for label, value in values.items()} for k, values in distributions.items()},
        "duplicate_file_ratio": ratio(counts["duplicate_files"], len(objects)),
        "unused_file_ratio": ratio(counts["unused"], len(objects)),
        "retention_ratio": ratio(counts["expired"], len(objects)),
        "backup_file_ratio": ratio(sum(x["role"] == "backup" for x in objects), len(objects)),
        "backup_bytes_ratio": ratio(distributions["role"]["backup"], total_bytes),
        "derived_file_ratio": ratio(sum(x["role"] == "derived" for x in objects), len(objects)),
        "derived_bytes_ratio": ratio(distributions["role"]["derived"], total_bytes),
        "age_mean_days": sum(ages) / len(ages) if ages else None, "age_max_days": max(ages) if ages else None,
        "age_coverage": ratio(len(ages), len(objects)), "compression_ratio": ratio(original_bytes, compressed_bytes),
        "never_accessed_confirmed": None,
        "compression_original_bytes": original_bytes, "compression_bytes": compressed_bytes,
        "compression_coverage": ratio(counts["compression_measured"], len(objects)),
        "byte_buckets": {k: problematic[k] for k in ("redundant_only", "stale_only", "both", "other")}}


def record_metrics(records, now, config):
    from apps.sources.services import validate, projected_row
    counts = Counter()
    fingerprints = Counter()
    inn_groups = defaultdict(list)
    ids = []
    for record in records:
        ids.append(record.pk)
        original = {k: getattr(record, k) for k in ("name", "inn", "kpp", "ogrn", "address", "phone", "email", "status")}
        # An overlong input is kept outside bounded display columns. Re-check
        # that original input instead of treating its empty projection as fixed.
        _, length_errors = projected_row(record.raw_payload)
        for _, field, _ in length_errors:
            if field in original:
                original[field] = record.raw_payload[field]
        values = normalize_record(original)
        values["bank_details"] = json.dumps(record.bank_details, ensure_ascii=False, sort_keys=True) if record.bank_details else ""
        counts["incomplete"] += not values["name"] or not values["inn"]
        counts["invalid"] += bool(validate(values) or length_errors)
        date = record.source_updated_at
        current = bool(date and now - timedelta(days=config.stale_days) <= date <= now)
        counts["current"] += current
        counts["stale"] += bool(date and date < now - timedelta(days=config.stale_days))
        counts["unknown_date"] += date is None
        counts["future_date"] += bool(date and date > now)
        zero_identifier = any(value and set(value) == {"0"} for value in (values["inn"], values["ogrn"]))
        counts["zero_identifier_anomaly"] += bool(zero_identifier)
        counts["anomaly"] += bool(zero_identifier or (date and date > now))
        if record.fingerprint.strip():
            fingerprints[record.fingerprint.strip()] += 1
        else:
            counts["unknown_fingerprint"] += 1
        if valid_inn(values["inn"]):
            inn_groups[values["inn"]].append(values)
    counts["duplicate"] = sum(max(0, n - 1) for n in fingerprints.values())
    fields = ("name", "kpp", "ogrn", "address", "email", "phone", "bank_details")
    counts["conflict"] = sum(len(group) for group in inn_groups.values()
        if any(len({row[field] for row in group if row[field]}) > 1 for field in fields))
    return ids, {key: counts[key] for key in ("duplicate", "current", "stale", "unknown_date", "future_date",
        "incomplete", "invalid", "conflict", "anomaly", "unknown_fingerprint", "zero_identifier_anomaly")}


def calculate_reference_view(records, *, total_bytes, configuration=None, now=None):
    """Compare representations of one explicit source-record domain.

    The raw index still describes the unchanged source rows. The reference
    index is defined only when every row is linked to an active golden and no
    such golden also represents a source row outside the supplied domain.
    Source files and budget stay fixed; the two denominators intentionally
    count source representations and golden cards, respectively.

    Freshness is conservative: the oldest of all linked source dates, provided
    that every date is known and not in the future. Otherwise it is unknown.
    Source-date anomalies remain in separate provenance counters, never hidden
    behind GoldenSupplier.updated_at or silently treated as current.
    """
    from django.core.exceptions import ValidationError
    config = configuration or get_configuration()
    config.full_clean()
    moment = now or timezone.now()
    if type(total_bytes) is not int or total_bytes < 0:
        raise ValidationError("Объём витрины должен быть неотрицательным целым числом байт.")
    rows = list(records.select_related("golden_record") if hasattr(records, "select_related") else records)
    ids = [row.pk for row in rows]
    if len(set(ids)) != len(ids) or None in ids:
        raise ValidationError("Область витрины должна содержать уникальные сохранённые исходные записи.")
    _, raw_counts = record_metrics(rows, moment, config)
    raw_scores, raw_contributions, raw_index = index_components(len(rows), total_bytes, raw_counts, config)
    groups = defaultdict(list)
    for row in rows:
        golden = row.golden_record
        if golden is not None and golden.merged_into_id is None:
            groups[str(golden.pk)].append(row)
    external = Counter(str(value) for value in SourceRecord.objects.filter(
        golden_record_id__in=groups).exclude(pk__in=ids).values_list("golden_record_id", flat=True))
    cards = []
    date_provenance = []
    linked_dates = Counter()
    for golden_id, members in sorted(groups.items()):
        golden = members[0].golden_record
        dates = [row.source_updated_at for row in members]
        unknown = sum(date is None for date in dates)
        future = sum(bool(date and date > moment) for date in dates)
        linked_dates["unknown_source_dates"] += unknown
        linked_dates["future_source_dates"] += future
        effective_date = min(dates) if dates and not unknown and not future else None
        values = {key: getattr(golden, key) for key in (
            "name", "inn", "kpp", "ogrn", "address", "phone", "email", "status")}
        fingerprint = hashlib.sha256(json.dumps(normalize_record(values), ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        cards.append(SimpleNamespace(pk=golden_id, **values, bank_details=golden.bank_details,
            source_updated_at=effective_date, fingerprint=fingerprint, raw_payload={}))
        date_provenance.append({"golden_id": golden_id,
            "source_record_ids": sorted(row.pk for row in members),
            "source_updated_at": [{"record_id": row.pk,
                "date": row.source_updated_at.isoformat() if row.source_updated_at else None} for row in members],
            "effective_date": effective_date.isoformat() if effective_date else None,
            "unknown_source_dates": unknown, "future_source_dates": future,
            "external_source_rows": external[golden_id]})
    _, reference_counts = record_metrics(cards, moment, config)
    reference_scores, reference_contributions, diagnostic_index = index_components(
        len(cards), total_bytes, reference_counts, config)
    linked = sum(map(len, groups.values()))
    complete = bool(rows) and linked == len(rows) and not external
    return {
        "methodology_version": "files-reference-v1", "measured_at": moment.isoformat(),
        "configuration_values": configuration_values(config), "domain_record_ids": sorted(ids),
        "file_bytes_fixed": total_bytes,
        "coverage": {"source_rows": len(rows), "linked_rows": linked,
            "unlinked_rows": len(rows)-linked, "source_row_ratio": ratio(linked, len(rows)),
            "goldens_with_external_sources": len(external),
            "external_source_rows": sum(external.values()), "complete_closed_domain": complete},
        "consolidation": {"active_goldens": len(cards), "linked_rows": linked,
            "extra_representations": linked-len(cards),
            "extra_representation_ratio": ratio(linked-len(cards), linked)},
        "raw": {"records": len(rows), "counts": raw_counts, "scores": raw_scores,
            "contributions": raw_contributions, "index": raw_index},
        "reference": {"records": len(cards), "counts": reference_counts,
            "scores": reference_scores, "contributions": reference_contributions,
            "index": diagnostic_index if complete else None,
            "index_unavailable_reason": None if complete else "incomplete_or_open_domain"},
        "date_provenance": date_provenance,
        "source_date_diagnostics": {"unknown_source_dates": linked_dates["unknown_source_dates"],
            "future_source_dates": linked_dates["future_source_dates"],
            "unknown_effective_dates": reference_counts["unknown_date"]},
        "freshness_policy": "oldest_linked_source_date_only_if_all_known_and_not_future; otherwise_unknown",
        "delta_reference_minus_raw_points": diagnostic_index-raw_index if complete and raw_index is not None else None,
        "limitations": [
            "Iraw и Iэтал оценивают разные представления одного явно заданного домена; знаменатели показаны отдельно.",
            "Неполное покрытие либо связи за границу домена исключают выдачу Iэтал; компоненты остаются диагностическими.",
            "Дата эталона не берётся из даты слияния. Будущие и неизвестные даты источников раскрыты отдельно; L эталона относится к его значениям, A не увеличивается при неизвестной производной дате.",
            "Расхождение реквизитов филиалов не доказывает ошибку; исчезновение K после выбора карточки характеризует согласованность представления, а не достоверность адреса или банка.",
            "Исходные строки и файлы сохраняются; Nсв−G не является числом удалённых записей или освобождённых байтов."]}


def calculate_snapshot(records=None, batches=None, candidates=None, persist=True, owner=None, configuration=None):
    config = configuration or get_configuration()
    config.full_clean()
    if persist and not config.pk:
        config.save()
        from apps.audit.services import append_event
        append_event(actor=config.created_by, action="METRIC_CONFIGURATION_CREATED", entity_type="MetricConfiguration",
                     entity_id=config.pk, after=configuration_values(config))
    now = timezone.now()
    batches = ImportBatch.objects.select_related("source") if batches is None else batches.select_related("source")
    if owner is not None:
        batches = batches.filter(source__owner=owner)
    records = SourceRecord.objects.filter(batch__in=batches) if records is None else records.filter(batch__in=batches)
    record_ids, counts = record_metrics(records, now, config)
    total = len(record_ids)
    objects, metrics = inventory(batches, now, config)
    scores, contributions, index = index_components(total, metrics["total_bytes"], counts, config)
    metrics.update({"measured_at": now.isoformat(), "record_ids": record_ids, "files": objects,
        "batch_ids": list(batches.values_list("pk", flat=True)), "record_counts": counts,
        "scores": scores, "contributions": contributions, "date_coverage": ratio(total - counts["unknown_date"] - counts["future_date"], total),
        "record_ratios": {key: ratio(value, total) for key, value in counts.items()},
        "users": 1 if owner else get_user_model().objects.count(),
        "sources": DataSource.objects.filter(owner=owner).count() if owner else DataSource.objects.count(),
        "imports": batches.count(),
        "goldens": GoldenSupplier.objects.filter(merged_into__isnull=True, source_records__pk__in=record_ids).distinct().count() if owner else GoldenSupplier.objects.filter(merged_into__isnull=True).count(),
        "pending": MergeCandidate.objects.filter(state="pending", left_record_id__in=record_ids, right_record_id__in=record_ids).count(),
        "storage_estimate": estimate(metrics["total_bytes"], config),
        "bucket_estimates": {key: estimate(value, config) for key, value in metrics["byte_buckets"].items()},
        "physical_storage_bytes": None, "actually_freed_bytes": None,
        "limitations": ["Учтённые файлы, не физический объём PostgreSQL/Redis.",
            "Неизвестные даты не подменяются временем импорта.", "Стоимость и энергия — оценки на 30 суток. Удалённые файловые байты и изменение свободного места диска показываются отдельно в протоколе очистки.",
            "Файлы без доступного локального замера остаются в инвентаризации; сжимаемость известна лишь для измеренных объектов.",
            "Нет полной истории обращений: неизвестная дата не доказывает, что к файлу никогда не обращались."]})
    metrics["reference_view"] = calculate_reference_view(records, total_bytes=metrics["total_bytes"],
        configuration=config, now=now)
    deletions = DeletionRequest.objects.filter(state="done").filter(Q(batch__in=batches) | Q(asset__batch__in=batches))
    metrics["deleted_file_bytes_known"] = deletions.aggregate(v=Sum("removed_bytes"))["v"] or 0
    metrics["deletion_unknown_results"] = deletions.filter(removed_bytes__isnull=True).count()
    previous_rows = EcologySnapshot.objects.filter(owner=owner, methodology_version=METHOD).order_by("-created_at", "-pk")
    allowed = set(metrics["batch_ids"])
    previous = next((row for row in previous_rows if owner is None or set(row.metrics.get("batch_ids", [])).issubset(allowed)), None)
    metrics["volume_delta_bytes"] = metrics["total_bytes"] - previous.total_bytes if previous else None
    elapsed_days = (now - datetime.fromisoformat(previous.metrics["measured_at"])).total_seconds() / 86400 if previous else None
    metrics["volume_delta_period_days"] = elapsed_days
    metrics["volume_growth_bytes_per_day"] = metrics["volume_delta_bytes"] / elapsed_days if elapsed_days and elapsed_days > 0 else None
    recommendations = []
    def recommend(action, effect, projected_counts, freed=0):
        _, _, projected_index = index_components(total, metrics["total_bytes"] - freed, projected_counts, config)
        future = estimate(metrics["total_bytes"] - freed, config)
        recommendations.append({"action": action, "effect": effect, "forecast_index": projected_index,
            "forecast_index_delta": projected_index - index if index is not None else None,
            "forecast_bytes": future["bytes"], "forecast_cost_rub": future["cost_rub"],
            "forecast_energy_kwh": future["energy_kwh"], "forecast_freed_bytes": freed, "actual_freed_bytes": None,
            "assumption": "Гипотетический сценарий; операция не выполнена."})
    if total - counts["current"]:
        recommend("Актуализация", "Подтвердить даты всех записей как актуальные без изменения остальных полей.",
                  {**counts, "current": total, "anomaly": counts["zero_identifier_anomaly"]})
    if any(counts[key] for key in config.quality_weights):
        recommend("Исправление качества", "Устранить ошибки содержимого при сохранении объёма, дат и групп дубликатов. Аномалии будущих дат сохраняются.",
            {**counts, "incomplete": 0, "invalid": 0, "conflict": 0, "anomaly": counts["future_date"]})
    if counts["duplicate"]:
        recommend("Проверка семантических дубликатов", "Подтвердить совпадения и связать с эталоном. Исходные записи сохраняются: индекс и файловый объём от одного слияния не меняются.", counts)
    freed = sum(obj["bytes"] for obj in objects if obj["deletion_candidate"])
    if freed:
        recommend("Проверка файловых копий", "После подтверждения удалить избыточные нерезервные копии; исходные записи сохраняются.", counts, freed)
    if metrics["file_counts"].get("expired") or metrics["file_counts"].get("unused"):
        recommend("Проверка retention и обращений", "Проверить неактуальные объекты; без утверждённого удаления прогноз объёма остаётся неизменным.", counts)
    snapshot = EcologySnapshot(owner=owner, configuration=config if config.pk else None, configuration_values=configuration_values(config),
        methodology_version=METHOD, total_records=total, total_bytes=metrics["total_bytes"],
        duplicate_ratio=ratio(counts["duplicate"], total), stale_ratio=ratio(counts["stale"], total),
        incomplete_ratio=ratio(counts["incomplete"], total), invalid_ratio=ratio(counts["invalid"], total),
        conflict_ratio=ratio(counts["conflict"], total),
        volume_score=scores["volume"], redundancy_score=scores["redundancy"],
        relevance_score=scores["relevance"], quality_score=scores["quality"],
        ecology_index=index, projected_freed_bytes=freed, recommendations=recommendations, metrics=metrics)
    if persist:
        snapshot.save()
    return snapshot
