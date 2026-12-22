"""Reference-view domains, source-date provenance and consolidation units."""
from datetime import datetime, timedelta, timezone as dt_timezone
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from apps.sources.models import DataSource, ImportBatch, SourceRecord
from apps.suppliers.models import GoldenSupplier
from .models import MetricConfiguration
from .services import calculate_reference_view, calculate_snapshot


class ReferenceViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("reference-review")
        self.source = DataSource.objects.create(name="Reference", code="reference", owner=self.user)
        self.batch = ImportBatch.objects.create(source=self.source, uploaded_by=self.user,
            original_name="fixed.csv", size_bytes=429, checksum_sha256="fixed", status="completed")
        self.now = datetime(2026, 10, 11, 12, tzinfo=dt_timezone.utc)
        self.config = MetricConfiguration(name="Fixed", volume_budget_bytes=104857600)
        self.golden = GoldenSupplier.objects.create(name="Atlas", inn="7707083893",
            created_by=self.user, updated_by=self.user)

    def row(self, date, golden=True):
        return SourceRecord.objects.create(source=self.source, batch=self.batch, name="Atlas",
            inn="7707083893", fingerprint="same", source_updated_at=date,
            golden_record=self.golden if golden else None, raw_payload={})

    def measure(self, rows):
        return calculate_reference_view(SourceRecord.objects.filter(pk__in=[row.pk for row in rows]),
            total_bytes=429, configuration=self.config, now=self.now)

    def test_closed_domain_and_consolidation_have_distinct_denominators(self):
        rows = [self.row(self.now-timedelta(days=i+1)) for i in range(3)]
        result = self.measure(rows)
        self.assertTrue(result["coverage"]["complete_closed_domain"])
        self.assertEqual(result["raw"]["records"], 3)
        self.assertEqual(result["raw"]["counts"]["duplicate"], 2)
        self.assertEqual(result["reference"]["records"], 1)
        self.assertEqual(result["reference"]["counts"]["duplicate"], 0)
        self.assertEqual(result["consolidation"]["extra_representations"], 2)
        self.assertAlmostEqual(result["consolidation"]["extra_representation_ratio"], 2/3)
        self.assertIsNotNone(result["reference"]["index"])
        self.assertEqual(result["date_provenance"][0]["effective_date"], rows[-1].source_updated_at.isoformat())

    def test_partial_and_open_domains_do_not_publish_reference_index(self):
        linked = self.row(self.now)
        unlinked = self.row(self.now, golden=False)
        partial = self.measure([linked, unlinked])
        self.assertEqual(partial["coverage"]["source_row_ratio"], .5)
        self.assertIsNone(partial["reference"]["index"])
        outside = self.row(self.now)
        opened = self.measure([linked])
        self.assertEqual(opened["coverage"]["external_source_rows"], 1)
        self.assertFalse(opened["coverage"]["complete_closed_domain"])
        self.assertIsNone(opened["reference"]["index"])

    def test_unknown_or_future_lineage_never_uses_golden_edit_time(self):
        current = self.row(self.now-timedelta(days=3))
        unknown = self.row(None)
        result = self.measure([current, unknown])
        self.assertIsNone(result["date_provenance"][0]["effective_date"])
        self.assertEqual(result["reference"]["counts"]["current"], 0)
        self.assertEqual(result["reference"]["counts"]["unknown_date"], 1)
        unknown.source_updated_at = self.now+timedelta(days=4)
        unknown.save(update_fields=["source_updated_at"])
        result = self.measure([current, unknown])
        self.assertEqual(result["source_date_diagnostics"]["future_source_dates"], 1)
        self.assertEqual(result["raw"]["counts"]["future_date"], 1)
        self.assertIsNone(result["date_provenance"][0]["effective_date"])
        self.assertEqual(result["reference"]["counts"]["current"], 0)

    def test_new_default_does_not_replace_explicit_historical_budget(self):
        self.assertEqual(MetricConfiguration(name="New").volume_budget_bytes, 104857600)
        old = MetricConfiguration.objects.create(name="Historical", volume_budget_bytes=1000000)
        old.refresh_from_db()
        self.assertEqual(old.volume_budget_bytes, 1000000)

    def test_dashboard_distinguishes_partial_reference_from_source_index(self):
        self.user.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
        first = self.row(self.now)
        second = self.row(self.now, golden=False)
        self.client.force_login(self.user)
        calculate_snapshot(configuration=self.config)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "Исходный индекс Iraw")
        self.assertContains(response, "Эталонная витрина Iэтал")
        self.assertContains(response, "Индекс карточек не определён.")
        self.assertContains(response, "Не все исходные строки связаны")
        self.assertEqual(response.context["reference_view"]["coverage"]["linked_rows"], 1)
        self.assertEqual(response.context["reference_coverage_percent"], 50)
        second.golden_record = self.golden
        second.save(update_fields=["golden_record"])
        calculate_snapshot(configuration=self.config)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "Индекс карточек:")
        self.assertNotContains(response, "Индекс карточек не определён.")
        self.assertEqual(response.context["reference_coverage_percent"], 100)
