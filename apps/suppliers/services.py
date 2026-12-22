from difflib import SequenceMatcher
from collections import defaultdict, Counter
import json
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.core.exceptions import ValidationError, PermissionDenied
from django.utils import timezone
from apps.audit.services import append_event
from apps.sources.models import SourceRecord, ImportBatch
from apps.quality.normalizers import normalize_record
from apps.quality.validators import valid_inn, valid_ogrn, valid_email, valid_phone
from .models import GoldenSupplier, GoldenSupplierVersion, MergeCandidate

MATCH_EXHAUSTIVE_LIMIT = 200
MATCHING_RULES_VERSION = "supplier-match-v3"


def _record_order(record):
    pk = getattr(record, "pk", getattr(record, "id", None))
    # Persisted SourceRecord IDs are the canonical key. The value fallback only
    # supports pure comparators/tests without DB objects and is deterministic.
    return (0, int(pk)) if pk is not None else (1, json.dumps(record.normalized, sort_keys=True, ensure_ascii=False))


def text_similarity(a, b):
    """Maximum of character-order and token-sorted comparisons; empty is zero."""
    a, b = (a or "").strip(), (b or "").strip()
    if not a or not b:
        return 0.0
    direct = SequenceMatcher(None, a, b, autojunk=False).ratio()
    token_sorted = SequenceMatcher(None, " ".join(sorted(a.split())),
                                  " ".join(sorted(b.split())), autojunk=False).ratio()
    return max(direct, token_sorted)


def match_score(left, right):
    left, right = sorted((left, right), key=_record_order)
    ln, rn = left.normalized, right.normalized
    reasons = []
    name_similarity = text_similarity(ln.get("name"), rn.get("name"))
    address_similarity = text_similarity(ln.get("address"), rn.get("address"))
    left_inn, right_inn = ln.get("inn", ""), rn.get("inn", "")
    # A supplier denotes a legal entity; a shared contact never overrides two INNs.
    if valid_inn(left_inn) and valid_inn(right_inn) and left_inn != right_inn:
        return 0.0, name_similarity, ["conflicting_valid_inn"]
    if valid_inn(left_inn) and left_inn == right_inn:
        reasons.append("inn")
        confidence = 0.90 + 0.10 * name_similarity
    elif valid_ogrn(ln.get("ogrn", "")) and ln["ogrn"] == rn.get("ogrn"):
        reasons.append("ogrn")
        confidence = 0.90 + 0.10 * name_similarity
    elif name_similarity >= 0.80 and valid_email(ln.get("email", "")) and ln["email"] == rn.get("email"):
        reasons.append("email")
        confidence = 0.75 + 0.25 * name_similarity
    elif name_similarity >= 0.80 and valid_phone(ln.get("phone", "")) and ln["phone"] == rn.get("phone"):
        reasons.append("phone")
        confidence = 0.65 + 0.25 * name_similarity + 0.10 * address_similarity
    elif name_similarity >= 0.80 and address_similarity >= 0.80:
        confidence = 0.80 * name_similarity + 0.20 * address_similarity
        reasons.extend(("similar_name", "supporting_address"))
    else:
        confidence = 0.0
    return min(1.0, confidence), name_similarity, reasons


def blocking_keys(record):
    """Union of exact valid identifiers/contacts and lexical name passes.

    No block is silently capped. Common keys can still cause quadratic work;
    the report exposes the largest block and the actual comparison count.
    """
    values, keys = record.normalized, set()
    for field, validator in (("inn", valid_inn), ("ogrn", valid_ogrn),
                             ("email", valid_email), ("phone", valid_phone)):
        value = values.get(field, "")
        if validator(value):
            keys.add((field, value))
    for token in values.get("name", "").split():
        keys.add(("name_token", token))
        size = 2 if len(token) < 7 else 3
        for i in range(len(token) - size + 1):
            keys.add(("name_qgram", token[i:i+size]))
    return keys


def matching_pair_selection(records, *, current_ids=None, exhaustive_limit=MATCH_EXHAUSTIVE_LIMIT, force_exhaustive=False):
    """Return a lazy unique canonical pair stream and an incremented report.

    current_ids restricts comparisons to pairs touching the current import.
    The index is built in memory over active source rows; no industrial-scale
    or worst-case subquadratic guarantee is implied.
    """
    records = sorted(records, key=_record_order)
    by_id = {record.pk: record for record in records}
    current = set(by_id) if current_ids is None else set(current_ids) & set(by_id)
    n, m = len(records), len(current)
    exhaustive = force_exhaustive or n <= exhaustive_limit
    keys = {record.pk: blocking_keys(record) for record in records}
    index = defaultdict(set)
    if not exhaustive:
        for pk, values in keys.items():
            for key in values:
                index[key].add(pk)
    report = {"rules_version": MATCHING_RULES_VERSION, "mode": "exhaustive" if exhaustive else "blocking",
              "total_records": n, "current_records": m, "eligible_pairs": m*(n-m)+m*(m-1)//2,
              "compared_pairs": 0, "pass_pair_hits": {}, "largest_block": max(map(len,index.values()),default=0),
              "passes": ["inn", "ogrn", "email", "phone", "name_token", "name_qgram"],
              "exhaustive_limit": exhaustive_limit}
    pass_hits = Counter()
    def pairs():
        for pk in sorted(current):
            pool = set(by_id) if exhaustive else set().union(*(index[key] for key in keys[pk]))
            for other in sorted(pool):
                if pk == other or (other in current and other < pk):
                    continue
                a, b = sorted((pk, other))
                report["compared_pairs"] += 1
                if not exhaustive:
                    pass_hits.update({key[0] for key in keys[pk] & keys[other]})
                    report["pass_pair_hits"] = dict(pass_hits)
                yield by_id[a], by_id[b]
    return pairs(), report


def find_merge_candidates(batch_id, *, force_exhaustive=False, exhaustive_limit=MATCH_EXHAUSTIVE_LIMIT):
    records = list(SourceRecord.objects.filter(batch__archived_at__isnull=True).order_by("pk"))
    current_ids = {record.pk for record in records if record.batch_id == batch_id}
    pairs, report = matching_pair_selection(records, current_ids=current_ids,
        exhaustive_limit=exhaustive_limit, force_exhaustive=force_exhaustive)
    proposed = created_count = 0
    for left, right in pairs:
        confidence, name_similarity, reasons = match_score(left, right)
        if confidence >= settings.FUZZY_MATCH_THRESHOLD:
            proposed += 1
            _, created = MergeCandidate.objects.get_or_create(left_record_id=left.pk, right_record_id=right.pk,
                defaults={"confidence": confidence, "name_similarity": name_similarity, "exact_reasons": reasons})
            created_count += created
    report.update(proposed_pairs=proposed, created_candidates=created_count)
    return report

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


@transaction.atomic
def promote_source_record(record_id, user, comment=""):
    """Register one checked source row without correcting its original values.

    Promotion does not infer missing/invalid identifiers from a truth label and
    does not resolve a pending duplicate candidate. Each field keeps lineage.
    """
    from apps.common.permissions import can_manage_data
    from apps.sources.services import validate, projected_row
    from .forms import GoldenSupplierForm
    if not can_manage_data(user):
        raise PermissionDenied("Создание эталона из исходной записи доступно дата-стюарду и администратору.")
    batch_id = SourceRecord.objects.values_list("batch_id", flat=True).get(pk=record_id)
    batch = ImportBatch.objects.select_for_update().get(pk=batch_id)
    record = SourceRecord.objects.select_for_update().get(pk=record_id)
    if record.batch_id != batch.pk or batch.archived_at or batch.file_deleted_at:
        raise ValidationError("Промоция недоступна: исходный набор изменён, архивирован либо его файл удалён.")
    if batch.status != ImportBatch.Status.COMPLETED:
        raise ValidationError("Промоция доступна после успешного завершения импорта.")
    if record.golden_record_id:
        if record.golden_record.merged_into_id:
            raise ValidationError("Исходная запись связана с историческим эталоном; проверьте связи.")
        return record.golden_record
    if MergeCandidate.objects.filter(Q(left_record=record) | Q(right_record=record), state=MergeCandidate.State.PENDING).exists():
        raise ValidationError("Сначала рассмотрите ожидающие решения кандидаты этой записи.")
    values = {field: getattr(record, field) for field in MERGE_FIELDS}
    _, length_errors = projected_row(record.raw_payload)
    for _, field, _ in length_errors:
        if field in values:
            values[field] = record.raw_payload[field]
    normalized = normalize_record(values)
    errors = validate(normalized) + length_errors
    if errors:
        raise ValidationError([message for _, _, message in errors])
    values["inn"] = normalized["inn"]
    values["status"] = values["status"] or "active"
    if GoldenSupplier.objects.filter(inn=values["inn"], merged_into__isnull=True).exists():
        raise ValidationError("Действующий эталон с этим ИНН уже существует; проверьте и согласуйте связи.")
    form = GoldenSupplierForm(data=values)
    if not form.is_valid():
        raise ValidationError([f"{field}: {message}" for field, messages in form.errors.items() for message in messages])
    golden = form.save(commit=False)
    golden.bank_details = values["bank_details"] or {}
    golden.created_by = golden.updated_by = user
    golden.last_verified_at = timezone.now()
    golden.full_clean()
    golden.save()
    record.golden_record = golden
    record.save(update_fields=["golden_record"])
    reason = (comment or "Проверка и создание эталона из одиночной исходной записи")[:500]
    GoldenSupplierVersion.objects.create(golden=golden, version=1, snapshot=_snapshot(golden), changed_by=user, reason=reason)
    append_event(actor=user, action="SOURCE_PROMOTED", entity_type="GoldenSupplier", entity_id=golden.pk,
        after=_snapshot(golden), metadata={"source_records": [record.pk], "source_id": record.source_id,
        "field_sources": {field: {"record_id": record.pk, "source_id": record.source_id} for field in MERGE_FIELDS},
        "source_updated_at": record.source_updated_at.isoformat() if record.source_updated_at else None,
        "reason": reason, "validation": "local format/checksum checks; not external register verification"})
    return golden
