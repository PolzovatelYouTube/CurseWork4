from difflib import SequenceMatcher
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.core.exceptions import ValidationError
from django.utils import timezone
from apps.audit.services import append_event
from apps.sources.models import SourceRecord, ImportBatch
from apps.quality.normalizers import normalize_record
from apps.quality.validators import valid_inn
from .models import GoldenSupplier, GoldenSupplierVersion, MergeCandidate

def match_score(left, right):
    ln, rn = left.normalized, right.normalized
    reasons = []
    name_similarity = SequenceMatcher(None, ln.get("name", ""), rn.get("name", "")).ratio()
    address_similarity = SequenceMatcher(None, ln.get("address", ""), rn.get("address", "")).ratio()
    if ln.get("inn") and ln["inn"] == rn.get("inn"):
        reasons.append("inn")
        confidence = 0.90 + 0.10 * name_similarity
    elif ln.get("email") and ln["email"] == rn.get("email"):
        reasons.append("email")
        confidence = 0.75 + 0.25 * name_similarity
    elif ln.get("phone") and ln["phone"] == rn.get("phone"):
        reasons.append("phone")
        confidence = 0.65 + 0.25 * name_similarity + 0.10 * address_similarity
    else:
        confidence = 0.80 * name_similarity + 0.20 * address_similarity
        if name_similarity >= 0.80:
            reasons.append("similar_name")
    return min(1.0, confidence), name_similarity, reasons

def find_merge_candidates(batch_id):
    current = SourceRecord.objects.filter(batch_id=batch_id, batch__archived_at__isnull=True)
    for left in current.iterator():
        pool = SourceRecord.objects.filter(~Q(batch_id=batch_id) | Q(pk__gt=left.pk), batch__archived_at__isnull=True)
        for right in pool.iterator():
            a, b = sorted((left.pk, right.pk))
            confidence, name_similarity, reasons = match_score(left, right)
            if confidence >= settings.FUZZY_MATCH_THRESHOLD:
                MergeCandidate.objects.get_or_create(left_record_id=a, right_record_id=b, defaults={"confidence": confidence, "name_similarity": name_similarity, "exact_reasons": reasons})

def _snapshot(golden):
    return {field: getattr(golden, field) for field in ("name", "inn", "kpp", "ogrn", "address", "phone", "email", "bank_details", "status")}

MERGE_FIELDS = ("name", "inn", "kpp", "ogrn", "address", "phone", "email", "bank_details", "status")

def merge_fields(candidate):
    return [{"name": field, "left": getattr(candidate.left_record, field), "right": getattr(candidate.right_record, field),
             "conflict": bool(getattr(candidate.left_record, field) and getattr(candidate.right_record, field) and getattr(candidate.left_record, field) != getattr(candidate.right_record, field))}
            for field in MERGE_FIELDS]

@transaction.atomic
def approve_candidate(candidate_id, user, comment="", choices=None, survivor_id=None):
    candidate = MergeCandidate.objects.select_for_update().get(pk=candidate_id, state=MergeCandidate.State.PENDING)
    pair_ids = (candidate.left_record_id, candidate.right_record_id)
    observed = dict(SourceRecord.objects.filter(pk__in=pair_ids).values_list("pk", "golden_record_id"))
    golden_ids = {value for value in observed.values() if value}
    related_batches = SourceRecord.objects.filter(Q(pk__in=pair_ids) | Q(golden_record_id__in=golden_ids)).values_list("batch_id", flat=True)
    locked_batches = list(ImportBatch.objects.select_for_update().filter(pk__in=related_batches).order_by("pk"))
    if any(batch.archived_at for batch in locked_batches):
        raise ValidationError("Решение заблокировано: связанные исходные записи находятся в архиве.")
    goldens = list(GoldenSupplier.objects.select_for_update().filter(pk__in=golden_ids).order_by("pk"))
    if any(golden.merged_into_id for golden in goldens):
        raise ValidationError("Связи эталонов изменились. Обновите список кандидатов.")
    records = {record.pk: record for record in SourceRecord.objects.select_for_update().filter(Q(pk__in=pair_ids) | Q(golden_record_id__in=golden_ids)).order_by("pk")}
    if {record.batch_id for record in records.values()} - {batch.pk for batch in locked_batches}:
        raise ValidationError("Состав связанных наборов изменился. Обновите список кандидатов.")
    left, right = records[candidate.left_record_id], records[candidate.right_record_id]
    if any(records[pk].golden_record_id != observed[pk] for pk in pair_ids):
        raise ValidationError("Связи записей изменились. Повторите решение после обновления страницы.")
    candidate.left_record, candidate.right_record = left, right
    goldens.sort(key=lambda golden: (golden.created_at, str(golden.pk)))
    golden = goldens[0] if goldens else None
    if survivor_id:
        selected = [item for item in goldens if str(item.pk) == str(survivor_id)]
        if not selected:
            raise ValidationError("Сохраняемый эталон не относится к этой паре.")
        golden = selected[0]
    donor = next((item for item in goldens if item != golden), None)
    choices = choices or {}
    if set(choices) - set(MERGE_FIELDS) or any(side not in ("left", "right") for side in choices.values()):
        raise ValidationError("Недопустимый выбор значения поля.")
    values = {}
    provenance = {}
    for item in merge_fields(candidate):
        field = item["name"]
        if item["conflict"] and field not in choices:
            raise ValidationError(f"Выберите источник значения для поля {field}.")
        record = (left if choices[field] == "left" else right) if field in choices else (left if item["left"] else right)
        values[field] = getattr(record, field)
        provenance[field] = {"record_id": record.pk, "source_id": record.source_id}
    values["inn"] = normalize_record(values)["inn"]
    values["status"] = values["status"] or "active"
    if not valid_inn(values["inn"]):
        raise ValidationError("Некорректный ИНН: проверьте длину и контрольную сумму.")
    before = _snapshot(golden) if golden else None
    donor_before = _snapshot(donor) if donor else None
    if donor:
        transferred_ids = [record.pk for record in records.values() if record.golden_record_id == donor.pk]
        donor.merged_into = golden
        donor.save(update_fields=["merged_into"])
        SourceRecord.objects.filter(golden_record=donor).update(golden_record=golden)
    if golden:
        for key, value in values.items(): setattr(golden, key, value)
        golden.updated_by = user
        golden.full_clean()
        golden.save()
    else:
        golden = GoldenSupplier(**values, created_by=user, updated_by=user, last_verified_at=timezone.now())
        golden.full_clean()
        golden.save()
    left.golden_record = right.golden_record = golden
    left.save(update_fields=["golden_record"]); right.save(update_fields=["golden_record"])
    from django.db.models import Max
    version = (golden.versions.aggregate(v=Max("version"))["v"] or 0) + 1
    GoldenSupplierVersion.objects.create(golden=golden, version=version, snapshot=_snapshot(golden), changed_by=user, reason=(comment or "Подтверждение кандидата на слияние")[:500])
    candidate.state, candidate.decided_by, candidate.decided_at, candidate.comment = MergeCandidate.State.APPROVED, user, timezone.now(), comment
    candidate.save()
    append_event(actor=user, action="MERGE_APPROVED", entity_type="GoldenSupplier", entity_id=golden.id, before=before, after=_snapshot(golden), metadata={"candidate_id": candidate.id, "source_records": [left.id, right.id], "field_sources": provenance, "survivor_id": str(golden.pk), "donor_id": str(donor.pk) if donor else None, "donor_snapshot": donor_before, "transferred_records": transferred_ids if donor else []})
    return golden

@transaction.atomic
def save_supplier(form, user, reason="Редактирование эталона"):
    golden = form.save(commit=False)
    before = None
    if not form.instance._state.adding:
        stored = GoldenSupplier.objects.select_for_update().get(pk=golden.pk)
        if stored.merged_into_id:
            raise ValidationError("Исторический эталон доступен только для чтения.")
        before = _snapshot(stored)
        golden.created_by = stored.created_by
    else:
        golden.created_by = user
    golden.updated_by = user
    golden.last_verified_at = timezone.now()
    golden.full_clean()
    golden.save()
    from django.db.models import Max
    version = (golden.versions.aggregate(v=Max("version"))["v"] or 0) + 1
    GoldenSupplierVersion.objects.create(golden=golden, version=version, snapshot=_snapshot(golden), changed_by=user, reason=reason[:500])
    append_event(actor=user, action="SUPPLIER_UPDATED" if before else "SUPPLIER_CREATED", entity_type="GoldenSupplier", entity_id=golden.pk, before=before, after=_snapshot(golden))
    return golden

@transaction.atomic
def reject_candidate(candidate_id, user, comment=""):
    candidate = MergeCandidate.objects.select_for_update().get(pk=candidate_id, state=MergeCandidate.State.PENDING)
    batches = list(ImportBatch.objects.select_for_update().filter(pk__in=[candidate.left_record.batch_id, candidate.right_record.batch_id]).order_by("pk"))
    if any(batch.archived_at for batch in batches):
        raise ValidationError("Решение заблокировано: исходный набор находится в архиве.")
    candidate.state, candidate.decided_by, candidate.decided_at, candidate.comment = MergeCandidate.State.REJECTED, user, timezone.now(), comment
    candidate.save()
    append_event(actor=user, action="MERGE_REJECTED", entity_type="MergeCandidate", entity_id=candidate.id, after={"comment": comment})
