"""Reproducible synthetic experiment; all data stays in Django's test database."""
import hashlib
import json
import tempfile
from datetime import datetime, timezone as datetime_timezone
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from apps.audit.services import verify_chain
from apps.sources.models import DataSource, ImportBatch, SourceRecord
from apps.sources.services import process_batch
from apps.suppliers.models import MergeCandidate, GoldenSupplier
from apps.suppliers.services import approve_candidate, reject_candidate, find_merge_candidates, MERGE_FIELDS
from .models import MetricConfiguration
from .services import calculate_snapshot


class SyntheticExperimentTests(TestCase):
    def test_before_after_with_ground_truth(self):
        with tempfile.TemporaryDirectory(dir=".") as directory, override_settings(MEDIA_ROOT=directory, BACKUP_ROOT=directory, FUZZY_MATCH_THRESHOLD=.72):
            fixed_now = datetime(2026, 10, 11, 12, tzinfo=datetime_timezone.utc)
            content = (Path(settings.BASE_DIR) / "docs/fixtures/experiment-suppliers.csv").read_bytes()
            user = get_user_model().objects.create_user("synthetic-experiment-steward")
            user.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
            source = DataSource.objects.create(name="Synthetic experiment", code="synthetic-experiment", kind="csv", owner=user)
            batch = ImportBatch.objects.create(source=source, uploaded_by=user, original_name="experiment.csv", file=SimpleUploadedFile("experiment.csv", content), checksum_sha256=hashlib.sha256(content).hexdigest(), size_bytes=len(content))
            config = MetricConfiguration(name="Synthetic fixed methodology", volume_budget_bytes=1000000, stale_days=365, unused_days=365, price_per_gb=10, energy_per_gb=.1, coefficient_source="Синтетические коэффициенты, не измерение оборудования")
            with patch("django.utils.timezone.now", return_value=fixed_now):
                started = perf_counter()
                process_batch(batch.pk)
                import_seconds = perf_counter() - started
                records = {record.source_record_id: record for record in SourceRecord.objects.all()}
                self.assertEqual(len(records), 6)
                truth = {frozenset(pair) for pair in (("A1", "A2"), ("A1", "A3"), ("A2", "A3"))}
                detected = {frozenset((candidate.left_record.source_record_id, candidate.right_record.source_record_id)) for candidate in MergeCandidate.objects.select_related("left_record", "right_record")}
                tp, fp, fn = len(truth & detected), len(detected - truth), len(truth - detected)
                self.assertEqual((tp, fp, fn), (3, 0, 0))
                candidate_count = MergeCandidate.objects.count()
                find_merge_candidates(batch.pk)
                self.assertEqual(MergeCandidate.objects.count(), candidate_count)
                before = calculate_snapshot(persist=False, configuration=config)
                expected_counts = {"duplicate": 1, "current": 3, "stale": 1, "unknown_date": 1,
                                   "future_date": 1, "incomplete": 1, "invalid": 2, "conflict": 3,
                                   "anomaly": 1, "unknown_fingerprint": 0, "zero_identifier_anomaly": 1}
                self.assertEqual(before.metrics["record_counts"], expected_counts)
                expected_index = 74.5 - 15 * len(content) / 1000000
                self.assertAlmostEqual(before.ecology_index, expected_index)
                original_payloads = dict(SourceRecord.objects.values_list("pk", "raw_payload"))
                started = perf_counter()
                for candidate in MergeCandidate.objects.select_related("left_record", "right_record").order_by("pk"):
                    pair = frozenset((candidate.left_record.source_record_id, candidate.right_record.source_record_id))
                    if pair in truth:
                        approve_candidate(candidate.pk, user, "Synthetic ground truth", choices={field: "left" for field in MERGE_FIELDS})
                    else:
                        reject_candidate(candidate.pk, user, "Synthetic shared-email false positive")
                decisions_seconds = perf_counter() - started
                after = calculate_snapshot(persist=False, configuration=config)
                self.assertEqual(after.metrics["record_counts"], expected_counts)
                self.assertEqual(after.total_bytes, before.total_bytes)
                self.assertEqual(after.ecology_index, before.ecology_index)
                self.assertEqual(dict(SourceRecord.objects.values_list("pk", "raw_payload")), original_payloads)
                self.assertEqual(GoldenSupplier.objects.filter(merged_into__isnull=True).count(), 1)
                self.assertFalse(MergeCandidate.objects.filter(state="pending").exists())
                self.assertEqual(verify_chain(), (True, None))
            result = {"dataset_sha256": hashlib.sha256(content).hexdigest(), "fixed_now": fixed_now.isoformat(),
                      "threshold": .72, "rows": 6, "tp": tp, "fp": fp, "fn": fn,
                      "precision": tp / (tp + fp), "recall": tp / (tp + fn),
                      "import_and_matching_seconds": import_seconds, "decisions_seconds": decisions_seconds,
                      "counts_before": before.metrics["record_counts"], "counts_after": after.metrics["record_counts"],
                      "index_before": before.ecology_index, "index_after": after.ecology_index,
                      "file_bytes_before": before.total_bytes, "file_bytes_after": after.total_bytes,
                      "deleted_file_bytes": 0, "physical_disk_saving": None,
                      "estimated_cost_before": before.metrics["storage_estimate"],
                      "estimated_cost_after": after.metrics["storage_estimate"]}
            print("SYNTHETIC_EXPERIMENT=" + json.dumps(result, ensure_ascii=False, sort_keys=True))
