from datetime import date, datetime, timezone as datetime_timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import tempfile
from unittest import skipUnless
from unittest.mock import patch, MagicMock
import uuid
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from kombu.exceptions import OperationalError
from apps.audit.services import append_event
from apps.suppliers.models import GoldenSupplier, GoldenSupplierVersion
from .models import DataSource, ImportBatch, SourceRecord, StorageJob
from .backups import pack, unpack, pack_database_value, validate_audit, safe_relative, diff_state, run_storage_job, verify_chain, digest, restore_backup, encrypt_component, read_component


class BackupFormatTests(SimpleTestCase):
    def test_backup_rejects_hash_version_downgrade_with_valid_hashes(self):
        from apps.audit.services import event_body,_canonical
        now=datetime(2026,10,19,tzinfo=datetime_timezone.utc)
        rows={};previous=""
        columns=[(key,0) for key in ("id","actor_id","created_at","hash_version","action","entity_type","entity_id","before","after","metadata","previous_hash","event_hash")]
        for ident,version in ((1,2),(2,1)):
            body=event_body(actor=None,action="CONTROL",entity_type="Test",entity_id=str(ident),before=None,after=None,metadata={},previous_hash=previous,hash_version=version,created_at=now)
            checksum=hashlib.sha256(_canonical(body).encode()).hexdigest()
            values=[ident,None,now,version,"CONTROL","Test",str(ident),None,None,{},previous,checksum]
            rows[str(ident)]=[pack(v) for v in values];previous=checksum
        state={"schema":{"audit_auditevent":{"columns":columns}},"tables":{"audit_auditevent":rows}}
        with self.assertRaisesMessage(ValidationError,"понижена"):validate_audit(state)

    def test_encrypted_component_roundtrip_and_wrong_key(self):
        from cryptography.fernet import Fernet
        plaintext = b"confidential synthetic supplier"
        with tempfile.TemporaryDirectory(dir=".") as directory:
            path = Path(directory) / "data"
            with override_settings(BACKUP_ENCRYPTION_KEY=Fernet.generate_key()):
                path.write_bytes(encrypt_component(plaintext))
                self.assertNotIn(plaintext, path.read_bytes())
                self.assertEqual(read_component(path, require_encrypted=True), plaintext)
                damaged = bytearray(path.read_bytes()); damaged[-8] ^= 1; path.write_bytes(damaged)
                with self.assertRaises(ValidationError): read_component(path, require_encrypted=True)
                path.write_bytes(encrypt_component(plaintext))
            with override_settings(BACKUP_ENCRYPTION_KEY=Fernet.generate_key()):
                with self.assertRaises(ValidationError): read_component(path, require_encrypted=True)

    @override_settings(BACKUP_ENCRYPTION_KEY="")
    def test_missing_key_and_plaintext_in_new_format_are_rejected(self):
        with self.assertRaises(ValidationError): encrypt_component(b"synthetic")
        with tempfile.TemporaryDirectory(dir=".") as directory:
            path = Path(directory) / "legacy"; path.write_bytes(b"legacy")
            self.assertEqual(read_component(path), b"legacy")
            with self.assertRaises(ValidationError): read_component(path, require_encrypted=True)

    def test_json_database_values_preserve_types(self):
        for type_code in (114, 3802):
            for value in ({"name": "Синтетический"}, [1, None], "null", None, True, 2):
                with self.subTest(type_code=type_code, value=value):
                    self.assertEqual(unpack(pack_database_value(json.dumps(value), type_code)), value)
            self.assertEqual(unpack(pack_database_value({"already": "decoded"}, type_code)), {"already": "decoded"})
            self.assertIsNone(unpack(pack_database_value(None, type_code)))
        self.assertEqual(unpack(pack_database_value('{"ordinary":"text"}', 25)), '{"ordinary":"text"}')

    def test_raw_json_capture_validates_audit_and_still_rejects_tampering(self):
        from apps.audit.services import _canonical
        body = {"actor": None, "action": "CREATE", "entity_type": "Synthetic", "entity_id": "1",
                "before": None, "after": {"name": "Синтетический"}, "metadata": {}, "previous_hash": ""}
        columns = [("id", 23), ("actor_id", 23), ("action", 25), ("entity_type", 25),
                   ("entity_id", 25), ("before", 3802), ("after", 3802), ("metadata", 3802),
                   ("previous_hash", 25), ("event_hash", 25)]
        values = [1, None, "CREATE", "Synthetic", "1", None, json.dumps(body["after"]), "{}", "",
                  hashlib.sha256(_canonical(body).encode()).hexdigest()]
        row = [pack_database_value(value, column[1]) for value, column in zip(values, columns)]
        db = {"schema": {"audit_auditevent": {"columns": columns}}, "tables": {"audit_auditevent": {"1": row}}}
        self.assertEqual(validate_audit(db)["last_id"], 1)
        row[6] = pack({"name": "FORGED"})
        with self.assertRaises(ValidationError):
            validate_audit(db)

    def test_typed_round_trip_and_path_validation(self):
        values = [None, True, 2**63-1, 1.25, Decimal("12.340"), uuid.uuid4(), b"\x00\xff", datetime(2026, 10, 10, tzinfo=datetime_timezone.utc), date(2026, 10, 10), {"reserved": ["datetime", "arbitrary"], "x": [None, 1]}]
        for value in values: self.assertEqual(unpack(json.loads(json.dumps(pack(value)))), value)
        for path in ("../secret", "/etc/passwd", "a\\b", "C:/secret", ".", "a/../b", "a//b"):
            with self.assertRaises(ValidationError): safe_relative(path)

    def test_incremental_tracks_upserts_and_deletions(self):
        old = {"tables": {"t": {"1": ["old"], "2": ["gone"]}}}
        new = {"tables": {"t": {"1": ["new"], "3": ["added"]}}}
        self.assertEqual(diff_state(old, new), {"t": {"upsert": {"1": ["new"], "3": ["added"]}, "delete": ["2"]}})


class StorageInterfaceTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user("backup-admin")
        self.admin.groups.add(Group.objects.get_or_create(name="Администратор")[0])

    @patch("apps.sources.tasks.process_storage_job.delay", side_effect=OperationalError("offline"))
    def test_broker_failure_and_role_restrictions(self, broker):
        for role in ("Владелец данных", "Data Steward", "Аудитор"):
            user = get_user_model().objects.create_user(role)
            user.groups.add(Group.objects.get_or_create(name=role)[0]); self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("storage_jobs")).status_code, 403)
            self.assertEqual(self.client.get(reverse("storage_status")).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(reverse("storage_jobs"), {"operation": "full", "acknowledge": "on"}).status_code, 302)
        self.assertEqual(StorageJob.objects.get().state, "failed")
        broker.assert_called_once()


@skipUnless("restore" in settings.DATABASES and settings.DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql", "Run with config.test_settings for an isolated PostgreSQL restore target")
class PostgreSQLBackupTests(TransactionTestCase):
    databases = {"default", "restore"} if "restore" in settings.DATABASES else {"default"}

    def setUp(self):
        self.assertTrue(connections["default"].settings_dict["NAME"].startswith("test_"))
        self.assertTrue(connections["restore"].settings_dict["NAME"].startswith("test_"))
        self.assertNotEqual(connections["default"].settings_dict["NAME"], connections["restore"].settings_dict["NAME"])
        with connections["restore"].cursor() as cursor:
            cursor.execute("DROP SCHEMA public CASCADE")
            cursor.execute("CREATE SCHEMA public")
        directory = tempfile.TemporaryDirectory(); self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        from cryptography.fernet import Fernet
        self.override = override_settings(MEDIA_ROOT=self.root/"media", BACKUP_ROOT=self.root/"backups", RESTORE_MEDIA_ROOT=self.root/"restored", BACKUP_ENCRYPTION_KEY=Fernet.generate_key())
        self.override.enable(); self.addCleanup(self.override.disable)
        self.admin = get_user_model().objects.create_user("synthetic-admin")
        self.admin.groups.add(Group.objects.get_or_create(name="Администратор")[0])
        self.source = DataSource.objects.create(name="Synthetic", code="synthetic", kind="csv", owner=self.admin)
        self.batch = ImportBatch.objects.create(source=self.source, uploaded_by=self.admin, file=SimpleUploadedFile("initial.csv", b"abc"), original_name="initial.csv", checksum_sha256=hashlib.sha256(b"abc").hexdigest(), size_bytes=3, status="completed")
        self.golden = GoldenSupplier.objects.create(name="Alpha", inn="7707083893", created_by=self.admin, updated_by=self.admin)
        GoldenSupplierVersion.objects.create(golden=self.golden, version=1, snapshot={"name": "Alpha"}, changed_by=self.admin, reason="Control")
        self.record = SourceRecord.objects.create(batch=self.batch, source=self.source, golden_record=self.golden, name="Alpha", inn="7707083893", raw_payload={"name": "Alpha"}, fingerprint="a")
        append_event(actor=self.admin, action="CONTROL_CREATED", entity_type="SourceRecord", entity_id=self.record.pk, after={"name": "Alpha"})

    def job(self, operation, parent=None):
        job = StorageJob.objects.create(operation=operation, parent=parent, requested_by=self.admin)
        run_storage_job(job.pk); job.refresh_from_db()
        self.assertEqual(job.state, "done")
        return job

    def test_full_two_increments_restore_records_links_files_sequences_and_audit(self):
        full = self.job("full")
        gone = SourceRecord.objects.create(source=self.source, batch=self.batch, name="Gone", raw_payload={}, fingerprint="gone")
        (Path(settings.MEDIA_ROOT)/"scratch.txt").write_bytes(b"old")
        self.record.name = "Beta"; self.record.raw_payload = {"name": "Beta"}; self.record.save()
        first = self.job("incremental", full)
        gone.delete(); (Path(settings.MEDIA_ROOT)/"scratch.txt").unlink()
        (Path(settings.MEDIA_ROOT)/"new.txt").write_bytes(b"new")
        second = self.job("incremental", first)
        expected, files, _, manifest = verify_chain(second)
        restored = self.job("restore", second)
        self.assertTrue(restored.report["database_equal"])
        record = SourceRecord.objects.using("restore").get(pk=self.record.pk)
        self.assertEqual(record.name, "Beta")
        self.assertEqual(record.golden_record_id, self.golden.pk)
        self.assertEqual(GoldenSupplierVersion.objects.using("restore").count(), 1)
        target = Path(restored.report["media_directory"])
        self.assertEqual((target/"new.txt").read_bytes(), b"new")
        self.assertFalse((target/"scratch.txt").exists())
        self.assertEqual(restored.report["state_hash"], digest({"db": expected, "files": files}))
        self.assertEqual(restored.report["audit_boundary"], manifest["audit_boundary"])
        self.assertEqual(SourceRecord.objects.get(pk=self.record.pk).name, "Beta")
        self.assertEqual(run_storage_job(restored.pk), restored.report)

    def test_full_backup_restores_without_incremental_links(self):
        full = self.job("full")
        restored = self.job("restore", full)
        record = SourceRecord.objects.using("restore").get(pk=self.record.pk)
        self.assertEqual(record.raw_payload, {"name": "Alpha"})
        self.assertEqual(record.golden_record_id, self.golden.pk)
        self.assertEqual((Path(restored.report["media_directory"])/self.batch.file.name).read_bytes(), b"abc")
        self.assertTrue(restored.report["audit_equal"])

    def test_corrupt_database_component_refuses_before_target_changes(self):
        full = self.job("full")
        (Path(settings.BACKUP_ROOT)/str(full.pk)/"db.json").write_bytes(b"corrupt")
        restore = StorageJob.objects.create(operation="restore", parent=full, requested_by=self.admin)
        with self.assertRaises(ValidationError): run_storage_job(restore.pk)
        restore.refresh_from_db(); self.assertEqual(restore.state, "failed")
        with connections["restore"].cursor() as cursor:
            self.assertEqual(connections["restore"].introspection.table_names(cursor), [])

    def test_corrupt_file_and_broken_parent_are_rejected(self):
        full = self.job("full")
        original = self.batch.file.read(); self.batch.file.close()
        blob = Path(settings.BACKUP_ROOT)/str(full.pk)/"files"/hashlib.sha256(original).hexdigest()
        blob.write_bytes(b"wrong")
        with self.assertRaises(ValidationError): verify_chain(full)
        blob.write_bytes(encrypt_component(original))
        incremental = self.job("incremental", full)
        StorageJob.objects.filter(pk=incremental.pk).update(parent=None)
        incremental.refresh_from_db()
        with self.assertRaises(ValidationError): verify_chain(incremental)

    def test_working_database_and_nonempty_target_are_refused(self):
        full = self.job("full")
        job = StorageJob.objects.create(operation="restore", parent=full, requested_by=self.admin)
        target = MagicMock(vendor="postgresql", pg_version=170000)
        target.settings_dict = connections["default"].settings_dict
        target.cursor.return_value.__enter__.return_value.fetchone.return_value = ("other", "127.0.0.2", 5432)
        with patch("apps.sources.backups.connections", {"default": connections["default"], "restore": target}):
            with self.assertRaisesMessage(ValidationError, "Рабочую БД"): restore_backup(job)
        with connections["restore"].cursor() as cursor:
            cursor.execute("CREATE TABLE control_nonempty (id integer PRIMARY KEY)")
        with self.assertRaisesMessage(ValidationError, "пустой"): run_storage_job(job.pk)
        self.assertTrue(SourceRecord.objects.filter(pk=self.record.pk).exists())

    def test_incompatible_version_and_extra_table_are_refused(self):
        full = self.job("full")
        with patch("apps.sources.backups.code_version", return_value="incompatible"):
            with self.assertRaisesMessage(ValidationError, "несовместима"): verify_chain(full)
        with connections["default"].cursor() as cursor:
            cursor.execute("CREATE TABLE control_extra_table (id integer PRIMARY KEY)")
        try:
            job = StorageJob.objects.create(operation="full", requested_by=self.admin)
            with self.assertRaisesMessage(ValidationError, "Состав таблиц"): run_storage_job(job.pk)
            job.refresh_from_db(); self.assertEqual(job.state, "failed")
        finally:
            with connections["default"].cursor() as cursor:
                cursor.execute("DROP TABLE control_extra_table")
