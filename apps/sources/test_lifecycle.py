from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
import tempfile
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import close_old_connections, connections
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from apps.audit.models import AuditEvent
from apps.audit.services import verify_chain
from apps.quality.models import FileAsset
from apps.quality.services import calculate_snapshot
from apps.suppliers.models import MergeCandidate
from apps.suppliers.services import find_merge_candidates, approve_candidate, reject_candidate
from .forms import RetentionRuleForm
from .lifecycle import archive_object, restore_archive, create_rule, expiration, retention_basis
from .models import DataSource, ImportBatch, SourceRecord, ArchiveAction, RetentionRule
from .services import process_batch
from .tasks import archive_expired, enqueue_import


class LifecycleTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        setting = override_settings(MEDIA_ROOT=directory.name, BACKUP_ROOT=directory.name+"/locks")
        setting.enable(); self.addCleanup(setting.disable)
        self.owner = get_user_model().objects.create_user("owner")
        self.owner.groups.add(Group.objects.get_or_create(name="Владелец данных")[0])
        self.steward = get_user_model().objects.create_user("steward")
        self.steward.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
        self.auditor = get_user_model().objects.create_user("auditor")
        self.auditor.groups.add(Group.objects.get_or_create(name="Аудитор")[0])
        self.now = timezone.now()
        self.source = DataSource.objects.create(name="Synthetic", code="synthetic", owner=self.owner, kind="csv", category="Поставщики", retention_days=30)
        self.batch = ImportBatch.objects.create(source=self.source, uploaded_by=self.owner, original_name="test.csv", checksum_sha256="test", size_bytes=3,
            file=SimpleUploadedFile("test.csv", b"abc"), status="completed", source_created_at=self.now-timedelta(days=31))
        self.record = SourceRecord.objects.create(source=self.source, batch=self.batch, name="Alpha", inn="7707083893", normalized={"name": "alpha", "inn": "7707083893"}, raw_payload={"name": "Alpha"}, fingerprint="a")

    def form(self, days=20, enabled=True):
        form = RetentionRuleForm({"category": self.source.category, "retention_days": days, "enabled": enabled, "reason": "Контрольное правило"})
        self.assertTrue(form.is_valid(), form.errors)
        return form

    def test_boundary_unknown_and_future_dates(self):
        date = self.now-timedelta(days=30)
        self.assertEqual(expiration(date, 30, self.now-timedelta(microseconds=1))[0], "within_term")
        self.assertEqual(expiration(date, 30, self.now)[0], "within_term")
        self.assertEqual(expiration(date, 30, self.now+timedelta(microseconds=1))[0], "expired")
        for date, result in ((None, "unknown_date"), (self.now+timedelta(days=1), "future_date")):
            ImportBatch.objects.filter(pk=self.batch.pk).update(source_created_at=date)
            self.assertEqual(archive_object(self.batch.pk, now=self.now), result)
        self.assertEqual(expiration(self.now, 0, self.now)[0], "unknown_rule")
        self.assertFalse(ArchiveAction.objects.exists())
        self.assertFalse(AuditEvent.objects.exists())

    def test_archive_preserves_content_file_and_history_and_is_idempotent(self):
        name = self.batch.file.name
        self.assertEqual(archive_object(self.batch.pk, now=self.now), "archived")
        self.assertEqual(archive_object(self.batch.pk, now=self.now), "already_archived")
        self.batch.refresh_from_db(); self.record.refresh_from_db()
        self.assertEqual(self.batch.status, "completed")
        self.assertEqual(self.batch.file.name, name)
        with self.batch.file.open("rb") as file:
            self.assertEqual(file.read(), b"abc")
        self.assertEqual(self.record.raw_payload, {"name": "Alpha"})
        self.assertEqual(ArchiveAction.objects.count(), 1)
        action = ArchiveAction.objects.get()
        self.assertEqual(action.basis["days"], 30)
        self.assertEqual(action.basis["source_created_at"], self.batch.source_created_at.isoformat())
        self.assertEqual(AuditEvent.objects.filter(action="IMPORT_ARCHIVED").count(), 1)
        self.assertEqual(verify_chain(), (True, None))
        snapshot = calculate_snapshot(persist=False)
        self.assertEqual(snapshot.total_bytes, 3)
        self.assertEqual(snapshot.total_records, 1)
        self.assertEqual(snapshot.metrics["distributions"]["lifecycle"], {"archive": 3})

    def test_rules_are_versioned_disabled_and_copy_override_is_explicit(self):
        with self.assertRaises(PermissionDenied):
            create_rule(self.form(), self.owner)
        first = create_rule(self.form(40), self.steward)
        self.assertEqual(archive_object(self.batch.pk, now=self.now), "within_term")
        second = create_rule(self.form(20, False), self.steward)
        self.assertEqual((first.version, second.version), (1, 2))
        with self.assertRaises(ValidationError):
            first.save()
        self.assertEqual(archive_object(self.batch.pk, now=self.now), "unknown_rule")
        self.assertEqual(retention_basis(self.source, 10)["days"], 10)
        third = create_rule(self.form(20), self.steward)
        self.assertEqual(archive_object(self.batch.pk, now=self.now), "archived")
        self.assertEqual(ArchiveAction.objects.get().basis["rule_id"], third.pk)
        self.assertFalse(RetentionRuleForm({"category": "Поставщики", "retention_days": 0, "reason": "x"}).is_valid())

    def test_audit_failure_rolls_back_archive_and_action(self):
        with patch("apps.sources.lifecycle.append_event", side_effect=RuntimeError("audit unavailable")):
            with self.assertRaises(RuntimeError):
                archive_object(self.batch.pk, now=self.now)
        self.batch.refresh_from_db()
        self.assertIsNone(self.batch.archived_at)
        self.assertFalse(ArchiveAction.objects.exists())

    def test_busy_import_and_reactivation_generations(self):
        for status in ("queued", "processing"):
            ImportBatch.objects.filter(pk=self.batch.pk).update(status=status)
            self.assertEqual(archive_object(self.batch.pk, now=self.now), "busy")
        ImportBatch.objects.filter(pk=self.batch.pk).update(status="failed")
        archive_object(self.batch.pk, now=self.now)
        with patch("apps.sources.tasks.process_import.delay") as broker, patch("apps.sources.services.read_rows") as rows:
            self.assertFalse(enqueue_import(self.batch.pk, self.steward, retry=True))
            process_batch(self.batch.pk)
        broker.assert_not_called(); rows.assert_not_called()
        with self.assertRaises(PermissionDenied):
            restore_archive(self.batch.pk, self.owner)
        self.assertTrue(restore_archive(self.batch.pk, self.steward))
        self.assertFalse(restore_archive(self.batch.pk, self.steward))
        archive_object(self.batch.pk, now=self.now)
        self.assertEqual(list(ArchiveAction.objects.order_by("generation").values_list("generation", flat=True)), [0, 1])

    def test_copy_own_dates_and_task_repetition(self):
        asset = FileAsset.objects.create(batch=self.batch, file=SimpleUploadedFile("copy.csv", b"abc"), name="copy", role="derived", size_bytes=3, checksum_sha256="a", created_by=self.steward,
            source_created_at=self.now-timedelta(days=5), retention_days=2)
        unknown = FileAsset.objects.create(batch=self.batch, file=SimpleUploadedFile("unknown.csv", b"abc"), name="unknown", role="derived", size_bytes=3, checksum_sha256="b", created_by=self.steward)
        with patch("apps.sources.tasks.timezone.now", return_value=self.now):
            self.assertEqual(archive_expired()["archived"], 2)
            self.assertEqual(archive_expired(), {"unknown_date": 1})
        asset.refresh_from_db(); unknown.refresh_from_db()
        self.assertIsNotNone(asset.archived_at)
        self.assertIsNone(unknown.archived_at)
        self.assertEqual(ArchiveAction.objects.filter(asset=asset).get().basis["origin"], "file")

    def test_archive_catalog_roles_and_server_write_guards(self):
        archive_object(self.batch.pk, now=self.now)
        self.client.force_login(self.owner)
        self.assertEqual(len(self.client.get(reverse("import_list")).context["page"]), 0)
        page = self.client.get(reverse("import_list"), {"archive": "1"})
        self.assertEqual(list(page.context["page"]), [self.batch])
        self.assertIn("archive=1", page.context["page_query"])
        self.assertEqual(self.client.post(reverse("batch_detail", args=[self.batch.pk]), {}).status_code, 403)
        for role in (self.owner, self.auditor):
            self.client.force_login(role)
            self.assertEqual(self.client.post(reverse("retention_rule_create"), {}).status_code, 403)
            self.assertEqual(self.client.post(reverse("batch_archive_restore", args=[self.batch.pk])).status_code, 403)
        foreign = get_user_model().objects.create_user("foreign")
        foreign.groups.add(Group.objects.get(name="Владелец данных"))
        self.client.force_login(foreign)
        self.assertEqual(len(self.client.get(reverse("import_list"), {"archive": 1}).context["page"]), 0)
        self.assertEqual(self.client.get(reverse("batch_detail", args=[self.batch.pk])).status_code, 404)
        self.client.force_login(self.steward)
        self.assertEqual(self.client.get(reverse("batch_archive_restore", args=[self.batch.pk])).status_code, 405)
        self.assertEqual(self.client.post(reverse("batch_archive_restore", args=[self.batch.pk])).status_code, 302)

    def test_archived_candidates_remain_visible_but_cannot_be_decided(self):
        other = ImportBatch.objects.create(source=self.source, uploaded_by=self.owner, original_name="other.csv", checksum_sha256="other", status="completed")
        record = SourceRecord.objects.create(source=self.source, batch=other, name="Alpha", inn="7707083893", raw_payload={}, normalized=self.record.normalized)
        candidate = MergeCandidate.objects.create(left_record=self.record, right_record=record, confidence=1)
        archive_object(self.batch.pk, now=self.now)
        for decision in (approve_candidate, reject_candidate):
            with self.assertRaisesMessage(ValidationError, "архив"):
                decision(candidate.pk, self.steward)
        candidate.refresh_from_db()
        self.assertEqual(candidate.state, "pending")
        find_merge_candidates(other.pk)
        self.assertEqual(MergeCandidate.objects.count(), 1)
        self.client.force_login(self.steward)
        response = self.client.get(reverse("candidates"))
        self.assertContains(response, "Решение заблокировано")
        self.assertNotContains(response, "Объединить</button>")

    @patch("apps.sources.tasks.archive_expired.delay", side_effect=OSError("offline"))
    def test_manual_check_role_and_broker_failure(self, broker):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.post(reverse("archive_check")).status_code, 403)
        broker.assert_not_called()
        self.client.force_login(self.steward)
        self.assertEqual(self.client.post(reverse("archive_check")).status_code, 302)
        self.assertTrue(AuditEvent.objects.filter(action="ARCHIVE_QUEUE_FAILED").exists())
        self.assertFalse(ArchiveAction.objects.exists())


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentArchiveTests(TransactionTestCase):
    def test_simultaneous_archive_creates_one_action(self):
        user = get_user_model().objects.create_user("concurrent-owner")
        source = DataSource.objects.create(name="Concurrent", code="concurrent", owner=user, kind="csv", retention_days=1)
        batch = ImportBatch.objects.create(source=source, uploaded_by=user, checksum_sha256="x", original_name="x", status="completed", source_created_at=timezone.now()-timedelta(days=2))
        barrier = Barrier(2)
        def run(_):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return archive_object(batch.pk)
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(run, range(2)))
        self.assertCountEqual(results, ["archived", "already_archived"])
        self.assertEqual(ArchiveAction.objects.count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action="IMPORT_ARCHIVED").count(), 1)
