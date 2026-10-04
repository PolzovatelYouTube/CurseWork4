from difflib import SequenceMatcher
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from apps.audit.services import append_event
from apps.sources.models import SourceRecord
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
    current = SourceRecord.objects.filter(batch_id=batch_id)
    for left in current.iterator():
        pool = SourceRecord.objects.filter(pk__gt=left.pk)
        for right in pool.iterator():
            a, b = left.pk, right.pk
            confidence, name_similarity, reasons = match_score(left, right)
            if confidence >= settings.FUZZY_MATCH_THRESHOLD:
                MergeCandidate.objects.update_or_create(left_record_id=a, right_record_id=b, defaults={"confidence": confidence, "name_similarity": name_similarity, "exact_reasons": reasons})

def _snapshot(golden):
    return {field: getattr(golden, field) for field in ("name", "inn", "kpp", "ogrn", "address", "phone", "email", "bank_details", "status")}

@transaction.atomic
def approve_candidate(candidate_id, user, comment=""):
    candidate = MergeCandidate.objects.select_for_update().select_related("left_record", "right_record").get(pk=candidate_id, state=MergeCandidate.State.PENDING)
    left, right = candidate.left_record, candidate.right_record
    values = {}
    for field in ("name", "inn", "kpp", "ogrn", "address", "phone", "email", "status"):
        values[field] = getattr(left, field) or getattr(right, field)
    values["bank_details"] = left.bank_details or right.bank_details
    golden = left.golden_record or right.golden_record
    before = _snapshot(golden) if golden else None
    if golden:
        for key, value in values.items(): setattr(golden, key, value)
        golden.updated_by = user
        golden.save()
    else:
        golden = GoldenSupplier.objects.create(**values, created_by=user, updated_by=user, last_verified_at=timezone.now())
    left.golden_record = right.golden_record = golden
    left.save(update_fields=["golden_record"]); right.save(update_fields=["golden_record"])
    version = golden.versions.count() + 1
    GoldenSupplierVersion.objects.create(golden=golden, version=version, snapshot=_snapshot(golden), changed_by=user, reason=comment or "Подтверждение кандидата на слияние")
    candidate.state, candidate.decided_by, candidate.decided_at, candidate.comment = MergeCandidate.State.APPROVED, user, timezone.now(), comment
    candidate.save()
    append_event(actor=user, action="MERGE_APPROVED", entity_type="GoldenSupplier", entity_id=golden.id, before=before, after=_snapshot(golden), metadata={"candidate_id": candidate.id, "source_records": [left.id, right.id]})
    return golden

@transaction.atomic
def reject_candidate(candidate_id, user, comment=""):
    candidate = MergeCandidate.objects.select_for_update().get(pk=candidate_id, state=MergeCandidate.State.PENDING)
    candidate.state, candidate.decided_by, candidate.decided_at, candidate.comment = MergeCandidate.State.REJECTED, user, timezone.now(), comment
    candidate.save()
    append_event(actor=user, action="MERGE_REJECTED", entity_type="MergeCandidate", entity_id=candidate.id, after={"comment": comment})
