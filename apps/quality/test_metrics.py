from datetime import timedelta
from unittest.mock import patch
import csv
import io
import tempfile
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from apps.audit.models import AuditEvent
from apps.sources.models import DataSource, ImportBatch, SourceRecord
from .models import MetricConfiguration, EcologySnapshot, FileAsset
from .services import calculate_snapshot, index_components, measure_file
from .views import safe_csv


class ArithmeticTests(SimpleTestCase):
    def test_control_example_and_weight_sensitivity(self):
        config = MetricConfiguration(name="Контроль", volume_budget_bytes=2000000000)
        counts = dict(duplicate=1, current=2, incomplete=1, invalid=1, conflict=2, anomaly=1)
        scores, contributions, index = index_components(4, 1000000000, counts, config)
        self.assertEqual(scores["redundancy"], .75)
        self.assertAlmostEqual(scores["quality"], .70)
        self.assertAlmostEqual(index, 64.25)
        self.assertAlmostEqual(sum(contributions.values()), index)
        config.weights = dict.fromkeys(config.weights, .25)
        self.assertAlmostEqual(index_components(4, 1000000000, counts, config)[2], 61.25)

    def test_invalid_configuration_inputs(self):
        cases = [{"weights": {"volume": 1}}, {"weights": dict(volume=.5, redundancy=.5, relevance=.5, quality=.5)},
                 {"weights": dict(volume=-.1, redundancy=.3, relevance=.3, quality=.5)},
                 {"quality_weights": dict(incomplete=float("nan"), invalid=.3, conflict=.2, anomaly=.1)},
                 {"volume_budget_bytes": 0}, {"stale_days": 0}, {"unused_days": 0},
                 {"price_per_gb": -1}, {"energy_per_gb": float("inf")}, {"price_per_gb": 10}]
        for values in cases:
            with self.subTest(values=values), self.assertRaises(ValidationError):
                MetricConfiguration(name="Bad", **values).clean()

    def test_csv_formula_prefixes_and_numbers(self):
        for text in ("=1+1", " +SUM(A1)", "\t@cmd", "\r-1+1", "\x00=cmd", "\ufeff=cmd", "\u2003=cmd"):
            self.assertTrue(safe_csv(text).startswith("'"))
        self.assertEqual(safe_csv(-2), -2)
        self.assertEqual(safe_csv("Организация"), "Организация")


class MetricsTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        setting = override_settings(MEDIA_ROOT=directory.name, LANGUAGE_CODE="ru")
        setting.enable()
        self.addCleanup(setting.disable)
        self.owner = self.user("owner", "Владелец данных")
        self.other = self.user("other", "Владелец данных")
        self.auditor = self.user("auditor", "Аудитор")
        self.steward = self.user("steward", "Data Steward")
        self.source = DataSource.objects.create(name="Наш набор", code="ours", kind="csv", owner=self.owner)
        self.foreign_source = DataSource.objects.create(name="Чужой набор", code="foreign", kind="excel", owner=self.other)
        self.batch = self.make_batch(self.source, "ours", 1000000000)
        self.config = MetricConfiguration.objects.create(name="Контроль", volume_budget_bytes=2000000000,
            price_per_gb=10, energy_per_gb=.2, coefficient_source="Пользовательский пример")
        self.now = timezone.now()

    def user(self, name, role):
        user = get_user_model().objects.create_user(name)
        user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    def make_batch(self, source, name, size, checksum=None):
        return ImportBatch.objects.create(source=source, uploaded_by=source.owner, original_name=name,
            file=SimpleUploadedFile(name+".csv", b"a,b\n"), size_bytes=size, checksum_sha256=checksum or name, status="completed")

    def record(self, name, inn, fingerprint, date, **kwargs):
        return SourceRecord.objects.create(batch=self.batch, source=self.source, name=name, inn=inn,
            fingerprint=fingerprint, source_updated_at=date, raw_payload={}, **kwargs)

    def control_records(self):
        self.record("Alpha", "7707083893", "shared", self.now-timedelta(days=1))
        self.record("Beta", "7707083893", "shared", self.now-timedelta(days=1))
        self.record("Gamma", "0000000000", "third", self.now-timedelta(days=800))
        self.record(" ", "7707083894", "fourth", None)

    @patch("apps.quality.services.measure_file", return_value=(1000000000, 500000000))
    def test_actual_control_records_and_saved_configuration(self, measured):
        self.control_records()
        snapshot = calculate_snapshot(owner=self.owner)
        # Both the zero identifier and the wrong checksum are invalid.
        self.assertAlmostEqual(snapshot.ecology_index, 61.25)
        self.assertEqual(snapshot.metrics["record_counts"]["conflict"], 2)
        self.assertEqual(snapshot.metrics["record_counts"]["anomaly"], 1)
        self.assertEqual(snapshot.metrics["record_counts"]["invalid"], 2)
        self.assertEqual(snapshot.metrics["compression_ratio"], 2)
        self.assertEqual(snapshot.metrics["storage_estimate"]["cost_rub"], 10)
        self.assertAlmostEqual(snapshot.metrics["storage_estimate"]["energy_kwh"], .2)
        self.assertEqual(snapshot.configuration_id, self.config.pk)
        self.assertEqual(snapshot.configuration_values["weights"], self.config.weights)
        self.assertIsNone(snapshot.metrics["actually_freed_bytes"])
        actuality = next(item for item in snapshot.recommendations if item["action"] == "Актуализация")
        self.assertAlmostEqual(actuality["forecast_index"], 71.25)
        self.assertEqual(actuality["forecast_bytes"], snapshot.total_bytes)
        for rec in snapshot.recommendations:
            self.assertIsNone(rec["actual_freed_bytes"])
        self.assertFalse(snapshot.metrics["files"][0]["created"])
        self.assertEqual(snapshot.metrics["file_counts"]["unknown_retention"], 1)

    @patch("apps.quality.services.measure_file", return_value=None)
    def test_empty_and_unknown_values_are_not_perfect(self, measured):
        snapshot = calculate_snapshot(owner=self.other)
        self.assertIsNone(snapshot.ecology_index)
        self.assertIsNone(snapshot.quality_score)
        self.assertIsNone(snapshot.duplicate_ratio)
        self.assertIsNone(snapshot.metrics["compression_ratio"])
        self.assertIsNone(snapshot.metrics["duplicate_file_ratio"])
        self.record("Alpha", "7707083893", "", None)
        snapshot = calculate_snapshot(owner=self.owner)
        self.assertEqual(snapshot.relevance_score, 0)
        self.assertEqual(snapshot.metrics["record_counts"]["unknown_fingerprint"], 1)
        self.assertEqual(snapshot.metrics["file_counts"]["unknown_access"], 1)

    def test_compression_is_local_streaming_and_preserves_file(self):
        batch = self.make_batch(self.source, "compressed", 20000)
        batch.file.save("compress.csv", SimpleUploadedFile("compress.csv", b"a"*20000), save=True)
        original, compressed = measure_file(batch.file)
        self.assertEqual(original, 20000)
        self.assertLess(compressed, original)
        with batch.file.open("rb") as stream:
            self.assertEqual(stream.read(), b"a"*20000)
        batch.file.delete(save=False)
        self.assertIsNone(measure_file(batch.file))

    def test_configuration_is_versioned_not_updated(self):
        with self.assertRaises(ValidationError):
            self.config.save()
        old = calculate_snapshot(owner=self.owner)
        new = MetricConfiguration.objects.create(name="Другие веса", weights=dict.fromkeys(self.config.weights, .25))
        old.refresh_from_db()
        self.assertEqual(old.configuration_id, self.config.pk)
        self.assertEqual(old.configuration_values["weights"], self.config.weights)
        self.assertNotEqual(new.pk, old.configuration_id)

    @patch("apps.quality.services.measure_file", return_value=None)
    def test_overlap_and_backup_policy(self, measured):
        self.batch.size_bytes = 300000000
        self.batch.checksum_sha256 = "A"
        self.batch.save()
        stale = self.now - timedelta(days=800)
        specifications = [(200000000, "B", stale), (100000000, "C", self.now),
                          (200000000, "B", self.now), (100000000, "C", stale), (100000000, "D", stale)]
        for i, (size, checksum, accessed) in enumerate(specifications):
            FileAsset.objects.create(batch=self.batch, file=SimpleUploadedFile(f"copy{i}.csv", b"x"), name=f"copy{i}",
                size_bytes=size, checksum_sha256=checksum, role="derived", last_accessed_at=accessed, created_by=self.steward)
        snapshot = calculate_snapshot(owner=self.owner)
        buckets = snapshot.metrics["byte_buckets"]
        self.assertEqual(buckets["redundant_only"], 200000000)
        self.assertEqual(buckets["stale_only"], 300000000)
        self.assertEqual(buckets["both"], 100000000)
        self.assertEqual(sum(buckets.values()), 1000000000)
        self.assertAlmostEqual(sum(snapshot.metrics["bucket_estimates"][k]["cost_rub"] for k in ("redundant_only", "stale_only", "both")), 6)
        self.assertAlmostEqual(sum(snapshot.metrics["bucket_estimates"][k]["energy_kwh"] for k in ("redundant_only", "stale_only", "both")), .12)
        self.assertEqual(snapshot.projected_freed_bytes, 300000000)
        FileAsset.objects.create(batch=self.batch, file=SimpleUploadedFile("backup.csv", b"x"), name="backup",
            size_bytes=300000000, checksum_sha256="A", role="backup", created_by=self.steward)
        result = calculate_snapshot(owner=self.owner)
        self.assertEqual(result.projected_freed_bytes, 300000000)
        self.assertEqual(result.metrics["file_counts"]["duplicate_files"], 3)

    @patch("apps.quality.services.measure_file", return_value=None)
    def test_distributions_retention_and_duplicate_path(self, measured):
        self.source.category = "Поставщики"
        self.source.department = "Снабжение"
        self.source.retention_days = 30
        self.source.save()
        self.batch.source_created_at = self.now - timedelta(days=40)
        self.batch.last_accessed_at = self.now - timedelta(days=800)
        self.batch.save()
        FileAsset.objects.create(batch=self.batch, file=self.batch.file.name, name="same physical object",
            size_bytes=1000000000, checksum_sha256="ours", role="backup", created_by=self.steward)
        snapshot = calculate_snapshot(owner=self.owner)
        self.assertEqual(snapshot.metrics["file_count"], 1)
        self.assertEqual(snapshot.metrics["retention_ratio"], 1)
        self.assertEqual(snapshot.metrics["unused_file_ratio"], 1)
        for dimension in snapshot.metrics["distributions"].values():
            self.assertEqual(sum(dimension.values()), snapshot.total_bytes)
        self.assertEqual(snapshot.metrics["distributions"]["department"], {"Снабжение": 1000000000})

    def test_auditor_is_read_only_owner_cannot_export_global(self):
        self.control_records()
        foreign = self.make_batch(self.foreign_source, "foreign", 10)
        own = calculate_snapshot(owner=self.owner)
        global_snapshot = calculate_snapshot()
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("report_csv"), {"snapshot": global_snapshot.pk}).status_code, 404)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["snapshot"].pk, own.pk)
        self.assertNotIn(foreign.pk, response.context["snapshot"].metrics["batch_ids"])
        self.client.force_login(self.auditor)
        before = EcologySnapshot.objects.count()
        self.assertEqual(self.client.get(reverse("dashboard")).context["snapshot"].pk, global_snapshot.pk)
        self.assertEqual(self.client.get(reverse("report_csv")).status_code, 200)
        for name in ("refresh_snapshot", "configuration_create", "asset_create"):
            self.assertEqual(self.client.post(reverse(name), {}).status_code, 403)
        self.assertEqual(EcologySnapshot.objects.count(), before)
        self.assertFalse(AuditEvent.objects.exists())

    def test_owner_transfer_hides_old_snapshot(self):
        old = calculate_snapshot(owner=self.owner)
        self.source.owner = self.other
        self.source.save()
        self.client.force_login(self.owner)
        self.assertIsNone(self.client.get(reverse("dashboard")).context["snapshot"])
        self.assertEqual(self.client.get(reverse("report_csv"), {"snapshot": old.pk}).status_code, 404)
        new = calculate_snapshot(owner=self.owner)
        self.assertIsNone(new.metrics["volume_delta_bytes"])

    def test_future_dates_are_anomalies_and_forecasts_are_consistent(self):
        self.record("Alpha", "7707083893", "first", self.now + timedelta(days=1))
        snapshot = calculate_snapshot(owner=self.owner)
        self.assertEqual(snapshot.metrics["record_counts"]["future_date"], 1)
        self.assertEqual(snapshot.metrics["record_counts"]["anomaly"], 1)
        actuality = next(item for item in snapshot.recommendations if item["action"] == "Актуализация")
        content = next(item for item in snapshot.recommendations if item["action"] == "Исправление качества")
        self.assertAlmostEqual(actuality["forecast_index_delta"], 24)
        self.assertAlmostEqual(content["forecast_index_delta"], 0)

    def test_russian_charts_csv_and_newest_history(self):
        self.control_records()
        self.batch.original_name = " \t=1+1"
        self.batch.save()
        for i in range(32):
            calculate_snapshot(owner=self.owner)
        self.client.force_login(self.owner)
        response = self.client.get(reverse("dashboard"))
        chart = response.context["chart"]
        self.assertEqual(len(chart["history"]), 30)
        self.assertIsInstance(chart["contributions"][0], float)
        self.assertEqual(chart["contributions"], [response.context["snapshot"].metrics["contributions"][key]
                                               for key in ("volume","redundancy","relevance","quality")])
        self.assertContains(response, 'id="metrics-chart" type="application/json"')
        self.assertContains(response, "61.25")
        self.assertEqual(chart["history"][-1]["date"], response.context["snapshot"].metrics["measured_at"])
        report = self.client.get(reverse("report_csv"))
        rows = list(csv.reader(io.StringIO(report.content.decode("utf-8-sig")), delimiter=";"))
        file_row = next(row for row in rows if row[0] == f"batch:{self.batch.pk}")
        self.assertTrue(file_row[1].startswith("'"))

    def test_explicit_refresh_and_configuration_permissions(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("refresh_snapshot")).status_code, 405)
        self.assertEqual(self.client.post(reverse("refresh_snapshot")).status_code, 302)
        self.assertEqual(EcologySnapshot.objects.get().owner, self.owner)
        self.assertEqual(self.client.get(reverse("configuration_create")).status_code, 403)
        self.client.force_login(self.steward)
        data = {"name": "Version 2", "volume_budget_bytes": 1000,
                "stale_days": 365, "unused_days": 365, "price_per_gb": 10, "energy_per_gb": .2, "coefficient_source": "Example"}
        data.update({key + "_weight": .25 for key in self.config.weights})
        data.update({key + "_weight": value for key, value in self.config.quality_weights.items()})
        self.assertEqual(self.client.post(reverse("configuration_create"), data).status_code, 302)
        self.assertTrue(AuditEvent.objects.filter(action="METRIC_CONFIGURATION_CREATED").exists())
        data["price_per_gb"] = "nan"
        self.assertEqual(self.client.post(reverse("configuration_create"), data).status_code, 200)
        self.assertEqual(MetricConfiguration.objects.count(), 2)
        data["price_per_gb"] = 10
        data["volume_weight"] = .9
        response = self.client.post(reverse("configuration_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].non_field_errors())
        self.assertEqual(MetricConfiguration.objects.count(), 2)

    def test_register_copy_validates_and_audits(self):
        self.client.force_login(self.steward)
        response = self.client.post(reverse("asset_create"), {"batch": self.batch.pk, "role": "backup",
            "file": SimpleUploadedFile("backup.csv", b"name,inn\n"), "retention_days": 10})
        self.assertEqual(response.status_code, 302)
        asset = FileAsset.objects.get()
        self.assertEqual(asset.size_bytes, 9)
        self.assertEqual(len(asset.checksum_sha256), 64)
        self.assertIsNone(asset.source_created_at)
        self.assertIsNone(asset.source_modified_at)
        self.assertIsNotNone(asset.last_verified_at)
        self.assertTrue(AuditEvent.objects.filter(action="FILE_ASSET_REGISTERED").exists())
