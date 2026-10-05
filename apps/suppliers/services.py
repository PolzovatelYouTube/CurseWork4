import logging
from difflib import SequenceMatcher

from django.conf import settings
from django.contrib.postgres.search import TrigramSimilarity
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.services import append_event
from apps.sources.models import SourceRecord

from .models import GoldenSupplier, GoldenSupplierVersion, MergeCandidate

logger = logging.getLogger(__name__)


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


def _exact_block(normalized):
    query = Q()
    for field in ("inn", "email", "phone"):
        value = normalized.get(field)
        if value:
            query |= Q(normalized__contains={field: value})
    return query


def _postgres_candidate_ids(left, limit):
    base = SourceRecord.objects.filter(is_valid=True).exclude(pk=left.pk)
    exact_query = _exact_block(left.normalized)
    exact_ids = []
    if exact_query:
        exact_ids = list(base.filter(exact_query).order_by("pk").values_list("pk", flat=True)[:limit])

    remaining = limit - len(exact_ids)
    if remaining <= 0 or not left.name:
        return exact_ids

    fuzzy_ids = list(
        base.exclude(pk__in=exact_ids)
        .annotate(block_similarity=TrigramSimilarity("name", left.name))
        .filter(block_similarity__gte=settings.MATCH_BLOCK_NAME_THRESHOLD)
        .order_by("-block_similarity", "pk")
        .values_list("pk", flat=True)[:remaining]
    )
    return exact_ids + fuzzy_ids


def _fallback_candidate_ids(left, limit):
    # SQLite is supported only for local development and tests. Production uses
    # PostgreSQL blocking backed by GIN indexes created in migration 0003.
    return list(
        SourceRecord.objects.filter(is_valid=True)
        .exclude(pk=left.pk)
        .order_by("pk")
        .values_list("pk", flat=True)[:limit]
    )


def _candidate_ids(left):
    limit = settings.MATCH_MAX_CANDIDATES_PER_RECORD
    if connection.vendor == "postgresql":
        return _postgres_candidate_ids(left, limit)
    return _fallback_candidate_ids(left, limit)


def _flush_candidates(candidates):
    if not candidates:
        return
    MergeCandidate.objects.bulk_create(
        candidates,
        batch_size=500,
        update_conflicts=True,
        update_fields=["confidence", "name_similarity", "exact_reasons"],
        unique_fields=["left_record", "right_record"],
    )
    candidates.clear()


def find_merge_candidates(batch_id):
    """Build candidates for a batch without scanning every possible pair.

    PostgreSQL first blocks by normalized exact identifiers and pg_trgm name
    similarity. The final score remains deterministic and backend-independent.
    """
    current = SourceRecord.objects.filter(batch_id=batch_id, is_valid=True).order_by("pk")
    seen_pairs = set()
    pending = []
    matched = 0

    for left in current.iterator(chunk_size=500):
        right_ids = _candidate_ids(left)
        rights = SourceRecord.objects.filter(pk__in=right_ids).iterator(chunk_size=500)
        for right in rights:
            first, second = (left, right) if left.pk < right.pk else (right, left)
            pair = (first.pk, second.pk)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            if first.golden_record_id and first.golden_record_id == second.golden_record_id:
                continue

            confidence, name_similarity, reasons = match_score(first, second)
            if confidence < settings.FUZZY_MATCH_THRESHOLD:
                continue

            pending.append(
                MergeCandidate(
                    left_record=first,
                    right_record=second,
                    confidence=confidence,
                    name_similarity=name_similarity,
                    exact_reasons=reasons,
                )
            )
            matched += 1
            if len(pending) >= 500:
                _flush_candidates(pending)

    _flush_candidates(pending)
    logger.info("Matching batch %s completed: %s candidate pairs", batch_id, matched)
    return matched


def _snapshot(golden):
    return {
        field: getattr(golden, field)
        for field in ("name", "inn", "kpp", "ogrn", "address", "phone", "email", "bank_details", "status")
    }


@transaction.atomic
def approve_candidate(candidate_id, user, comment=""):
    candidate = (
        MergeCandidate.objects.select_for_update()
        .select_related("left_record", "right_record")
        .get(pk=candidate_id, state=MergeCandidate.State.PENDING)
    )
    left, right = candidate.left_record, candidate.right_record
    values = {}
    for field in ("name", "inn", "kpp", "ogrn", "address", "phone", "email", "status"):
        values[field] = getattr(left, field) or getattr(right, field)
    values["bank_details"] = left.bank_details or right.bank_details
    golden = left.golden_record or right.golden_record
    before = _snapshot(golden) if golden else None
    if golden:
        for key, value in values.items():
            setattr(golden, key, value)
        golden.updated_by = user
        golden.save()
    else:
        golden = GoldenSupplier.objects.create(
            **values,
            created_by=user,
            updated_by=user,
            last_verified_at=timezone.now(),
        )
    left.golden_record = right.golden_record = golden
    left.save(update_fields=["golden_record"])
    right.save(update_fields=["golden_record"])
    version = golden.versions.count() + 1
    GoldenSupplierVersion.objects.create(
        golden=golden,
        version=version,
        snapshot=_snapshot(golden),
        changed_by=user,
        reason=comment or "Подтверждение кандидата на слияние",
    )
    candidate.state = MergeCandidate.State.APPROVED
    candidate.decided_by = user
    candidate.decided_at = timezone.now()
    candidate.comment = comment
    candidate.save()
    append_event(
        actor=user,
        action="MERGE_APPROVED",
        entity_type="GoldenSupplier",
        entity_id=golden.id,
        before=before,
        after=_snapshot(golden),
        metadata={"candidate_id": candidate.id, "source_records": [left.id, right.id]},
    )
    return golden


@transaction.atomic
def reject_candidate(candidate_id, user, comment=""):
    candidate = MergeCandidate.objects.select_for_update().get(
        pk=candidate_id,
        state=MergeCandidate.State.PENDING,
    )
    candidate.state = MergeCandidate.State.REJECTED
    candidate.decided_by = user
    candidate.decided_at = timezone.now()
    candidate.comment = comment
    candidate.save()
    append_event(
        actor=user,
        action="MERGE_REJECTED",
        entity_type="MergeCandidate",
        entity_id=candidate.id,
        after={"comment": comment},
    )
