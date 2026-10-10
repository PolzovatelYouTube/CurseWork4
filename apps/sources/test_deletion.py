import hashlib
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from django.core.exceptions import PermissionDenied, ValidationError
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.db import close_old_connections, connections
from django.urls import reverse
from django.utils import timezone
from apps.audit.services import verify_chain
from apps.audit.models import AuditEvent
from apps.quality.services import calculate_snapshot
from . import test_lifecycle
from .lifecycle import archive_object, restore_archive
from .models import ImportBatch, SourceRecord, DeletionRequest
from .deletion import request_deletion, decide_deletion, execute_deletion, cancel_deletion


class DeletionTests(TestCase):
    setUp = test_lifecycle.LifecycleTests.setUp

    def prepare(self):
        ImportBatch.objects.filter(pk=self.batch.pk).update(checksum_sha256=hashlib.sha256(b"abc").hexdigest())
        archive_object(self.batch.pk, now=self.now)
        admin = get_user_model().objects.create_user("administrator")
        admin.groups.add(Group.objects.get_or_create(name="Администратор")[0])
        return admin, request_deletion(self.batch.pk, self.owner, "Контрольная очистка")

    def test_roles_confirmation_and_idempotent_result(self):
        admin, request = self.prepare()
        with self.assertRaises(ValidationError): execute_deletion(request.pk, admin)
        with self.assertRaises(PermissionDenied): decide_deletion(request.pk, self.owner, confirm=True)
        self.owner.groups.add(Group.objects.get(name="Data Steward"))
        with self.assertRaises(PermissionDenied): decide_deletion(request.pk, self.owner, confirm=True)
        decide_deletion(request.pk, self.steward, confirm=True)
        with self.assertRaises(PermissionDenied): execute_deletion(request.pk, self.steward)
        result = execute_deletion(request.pk, admin)
        self.assertEqual(result.removed_bytes, 3)
        self.assertEqual(execute_deletion(request.pk, admin).removed_bytes, 3)
        self.assertEqual(SourceRecord.objects.get().raw_payload, {"name": "Alpha"})
        self.assertEqual(AuditEvent.objects.filter(action="DELETION_COMPLETED").count(), 1)
        self.assertEqual(verify_chain(), (True, None))
        self.assertEqual(calculate_snapshot(persist=False).total_bytes, 0)
        with self.assertRaises(ValidationError): restore_archive(self.batch.pk, self.steward)

    def test_changed_rule_owner_hash_and_shared_path_refuse_deletion(self):
        admin, request = self.prepare()
        decide_deletion(request.pk, self.steward, confirm=True)
        with self.batch.file.open("wb") as file: file.write(b"changed")
        with self.assertRaisesMessage(ValidationError, "SHA-256"): execute_deletion(request.pk, admin)
        with self.batch.file.open("wb") as file: file.write(b"abc")
        self.source.owner = self.steward; self.source.save()
        with self.assertRaisesMessage(ValidationError, "Основание"): execute_deletion(request.pk, admin)
        self.source.owner = self.owner; self.source.save()
        ImportBatch.objects.create(source=self.source, uploaded_by=self.owner, original_name="shared", checksum_sha256="shared", file=self.batch.file.name)
        with self.assertRaisesMessage(ValidationError, "другими"): execute_deletion(request.pk, admin)
        self.assertTrue(self.batch.file.storage.exists(self.batch.file.name))

    def test_missing_file_is_zero_and_crash_after_unlink_is_unknown(self):
        admin, request = self.prepare()
        decide_deletion(request.pk, self.steward, confirm=True)
        self.batch.file.storage.delete(self.batch.file.name)
        self.assertEqual(execute_deletion(request.pk, admin).removed_bytes, 0)

    def test_crash_after_unlink_does_not_invent_freed_bytes(self):
        admin, request = self.prepare()
        decide_deletion(request.pk, self.steward, confirm=True)
        from apps.sources.deletion import append_event
        def audit(**kwargs):
            if kwargs["action"] == "DELETION_COMPLETED": raise RuntimeError("crash after unlink")
            return append_event(**kwargs)
        with patch("apps.sources.deletion.append_event", side_effect=audit):
            with self.assertRaises(RuntimeError): execute_deletion(request.pk, admin)
        request.refresh_from_db()
        self.assertEqual(request.state, "executing")
        self.assertTrue(request.intent["existed"])
        self.assertFalse(self.batch.file.storage.exists(self.batch.file.name))
        self.assertIsNone(execute_deletion(request.pk, admin).removed_bytes)
        self.assertEqual(AuditEvent.objects.filter(action="DELETION_COMPLETED").count(), 1)

    def test_filesystem_failure_is_recorded_and_repeat_is_controlled(self):
        admin, request = self.prepare()
        decide_deletion(request.pk, self.steward, confirm=True)
        with patch("apps.sources.deletion.Path.unlink", side_effect=PermissionError("denied")):
            with self.assertRaises(ValidationError): execute_deletion(request.pk, admin)
        request.refresh_from_db()
        self.assertEqual(request.state, "failed")
        self.assertEqual(execute_deletion(request.pk, admin).removed_bytes, 3)

    def test_foreign_owner_cannot_request_or_cancel_and_backup_is_protected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from apps.quality.models import FileAsset
        admin, request = self.prepare()
        foreign = get_user_model().objects.create_user("foreign-owner")
        foreign.groups.add(Group.objects.get(name="Владелец данных"))
        with self.assertRaises(PermissionDenied): request_deletion(self.batch.pk, foreign, "Foreign")
        with self.assertRaises(PermissionDenied): cancel_deletion(request.pk, foreign)
        backup = FileAsset.objects.create(batch=self.batch, file=SimpleUploadedFile("backup.csv", b"abc"), name="backup", role="backup", size_bytes=3,
            checksum_sha256=hashlib.sha256(b"abc").hexdigest(), created_by=admin, source_created_at=self.batch.source_created_at, retention_days=1)
        archive_object(backup.pk, asset=True, now=self.now)
        with self.assertRaisesMessage(ValidationError, "Резервные копии"):
            request_deletion(backup.pk, self.owner, "Backup", asset=True)
        cancel_deletion(request.pk, self.owner)
        request.refresh_from_db(); self.assertEqual(request.state, "cancelled")

    def test_interface_denies_direct_urls_and_requires_explicit_acknowledgement(self):
        admin, request = self.prepare()
        self.client.force_login(self.owner)
        for name in ("deletion_confirm", "deletion_execute"):
            self.assertEqual(self.client.post(reverse(name, args=[request.pk]), {"acknowledge": "yes"}).status_code, 403)
        self.client.force_login(self.steward)
        self.client.post(reverse("deletion_confirm", args=[request.pk]), {})
        request.refresh_from_db(); self.assertEqual(request.state, "pending")
        self.client.post(reverse("deletion_confirm", args=[request.pk]), {"acknowledge": "yes"})
        request.refresh_from_db(); self.assertEqual(request.state, "confirmed")
        self.client.force_login(self.auditor)
        self.assertEqual(self.client.get(reverse("deletion_list")).status_code, 200)
        self.assertEqual(self.client.post(reverse("deletion_cancel", args=[request.pk])).status_code, 403)
        self.client.force_login(admin)
        self.assertEqual(self.client.get(reverse("deletion_execute", args=[request.pk])).status_code, 405)
        self.client.post(reverse("deletion_execute", args=[request.pk]), {"acknowledge": "yes"})
        self.assertEqual(self.client.get(reverse("batch_download", args=[self.batch.pk])).status_code, 404)


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentDeletionTests(TransactionTestCase):
    setUp = test_lifecycle.LifecycleTests.setUp

    def test_simultaneous_execution_counts_bytes_once(self):
        admin, request = DeletionTests.prepare(self)
        decide_deletion(request.pk, self.steward, confirm=True)
        barrier = Barrier(2)
        def execute(_):
            close_old_connections()
            try:
                actor = get_user_model().objects.get(pk=admin.pk)
                barrier.wait(timeout=10)
                return execute_deletion(request.pk, actor).removed_bytes
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(execute, range(2)))
        self.assertEqual(results, [3, 3])
        self.assertEqual(AuditEvent.objects.filter(action="DELETION_COMPLETED").count(), 1)
        self.assertEqual(DeletionRequest.objects.filter(state="done", removed_bytes=3).count(), 1)
