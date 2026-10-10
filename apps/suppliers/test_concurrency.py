from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connections
from django.test import TransactionTestCase, skipUnlessDBFeature
from apps.sources.models import DataSource, ImportBatch, SourceRecord
from .models import GoldenSupplier, GoldenSupplierVersion, MergeCandidate
from .services import approve_candidate


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentMergeTests(TransactionTestCase):
    def test_simultaneous_decisions_create_one_version(self):
        self.assert_concurrent_merge(False)

    def test_simultaneous_merge_of_two_goldens_transfers_links_once(self):
        self.assert_concurrent_merge(True)

    def assert_concurrent_merge(self, existing):
        user = get_user_model().objects.create_user("synthetic-steward")
        source = DataSource.objects.create(name="Synthetic", code="synthetic", kind="csv", owner=user)
        batch = ImportBatch.objects.create(source=source, uploaded_by=user, original_name="synthetic.csv", checksum_sha256="synthetic")
        left = SourceRecord.objects.create(source=source, batch=batch, name="Alpha", inn="7707083893", raw_payload={})
        right = SourceRecord.objects.create(source=source, batch=batch, name="Alpha", inn="7707083893", raw_payload={})
        if existing:
            for record, inn in ((left, "7707083893"), (right, "500100732259")):
                record.inn = inn
                record.golden_record = GoldenSupplier.objects.create(name="Alpha", inn=inn, created_by=user, updated_by=user)
                record.save(update_fields=["inn", "golden_record"])
        candidate = MergeCandidate.objects.create(left_record=left, right_record=right, confidence=1)
        barrier = Barrier(2)

        def decide():
            close_old_connections()
            try:
                actor = get_user_model().objects.get(pk=user.pk)
                barrier.wait(timeout=10)
                try:
                    approve_candidate(candidate.pk, actor, choices={"inn": "left"} if existing else None)
                    return "approved"
                except MergeCandidate.DoesNotExist:
                    return "already-decided"
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: decide(), range(2)))
        self.assertCountEqual(results, ["approved", "already-decided"])
        self.assertEqual(GoldenSupplier.objects.filter(merged_into__isnull=True).count(), 1)
        self.assertEqual(GoldenSupplier.objects.count(), 2 if existing else 1)
        self.assertEqual(SourceRecord.objects.values("golden_record_id").distinct().count(), 1)
        self.assertEqual(GoldenSupplierVersion.objects.count(), 1)
