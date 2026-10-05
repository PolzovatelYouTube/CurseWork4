from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from apps.sources.models import DataSource, ImportBatch, SourceRecord

from .models import MergeCandidate
from .services import find_merge_candidates


@override_settings(MATCH_MAX_CANDIDATES_PER_RECORD=50)
class CandidateBlockingTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="steward", password="test-password")
        self.source = DataSource.objects.create(
            name="ERP",
            code="erp",
            kind=DataSource.Kind.CSV,
            owner=self.user,
        )
        self.old_batch = self._batch("old.csv", "a" * 64)
        self.new_batch = self._batch("new.csv", "b" * 64)

    def _batch(self, name, checksum):
        return ImportBatch.objects.create(
            source=self.source,
            uploaded_by=self.user,
            original_name=name,
            checksum_sha256=checksum,
            status=ImportBatch.Status.COMPLETED,
        )

    def _record(self, batch, name, inn):
        normalized = {
            "name": name,
            "inn": inn,
            "email": "",
            "phone": "",
            "address": "МОСКВА ТВЕРСКАЯ 1",
        }
        return SourceRecord.objects.create(
            batch=batch,
            source=self.source,
            name=name,
            inn=inn,
            normalized=normalized,
            raw_payload=normalized,
            fingerprint=(str(batch.pk) + inn).ljust(64, "0")[:64],
            is_valid=True,
        )

    def test_new_batch_is_matched_with_older_record(self):
        old_record = self._record(self.old_batch, "АЛЬФА СТАЛЬ", "7707083893")
        new_record = self._record(self.new_batch, "АЛЬФА-СТАЛЬ", "7707083893")

        matched = find_merge_candidates(self.new_batch.pk)

        self.assertEqual(matched, 1)
        candidate = MergeCandidate.objects.get()
        self.assertEqual(candidate.left_record_id, old_record.pk)
        self.assertEqual(candidate.right_record_id, new_record.pk)
        self.assertIn("inn", candidate.exact_reasons)

    def test_invalid_record_is_not_proposed_for_merge(self):
        self._record(self.old_batch, "АЛЬФА СТАЛЬ", "7707083893")
        invalid = self._record(self.new_batch, "АЛЬФА СТАЛЬ", "7707083893")
        invalid.is_valid = False
        invalid.save(update_fields=["is_valid"])

        matched = find_merge_candidates(self.new_batch.pk)

        self.assertEqual(matched, 0)
        self.assertFalse(MergeCandidate.objects.exists())
