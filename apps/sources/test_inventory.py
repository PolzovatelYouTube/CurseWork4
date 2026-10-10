import tempfile
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from apps.audit.models import AuditEvent
from apps.quality.models import EcologySnapshot
from .models import DataSource, ImportBatch, SourceRecord


class InventoryAccessTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        settings = override_settings(MEDIA_ROOT=directory.name)
        settings.enable(); self.addCleanup(settings.disable)
        self.owner = self.user("owner", "Владелец данных")
        self.other = self.user("other", "Владелец данных")
        self.auditor = self.user("auditor", "Аудитор")
        self.steward = self.user("steward", "Data Steward")
        self.administrator = self.user("administrator", "Администратор")
        self.source = DataSource.objects.create(name="Own", code="own", kind="csv", owner=self.owner)
        self.foreign = DataSource.objects.create(name="Foreign", code="foreign", kind="api", owner=self.other, endpoint_url="https://example.invalid")
        self.batch = self.make_batch(self.source, "own", 10)
        self.foreign_batch = self.make_batch(self.foreign, "foreign", 100)

    def user(self, name, role):
        user = get_user_model().objects.create_user(name)
        user.groups.add(Group.objects.get_or_create(name=role)[0])
        return user

    def make_batch(self, source, label, size):
        return ImportBatch.objects.create(source=source, uploaded_by=source.owner, original_name=label+".csv", checksum_sha256=label, size_bytes=size, file=SimpleUploadedFile(label+".csv", b"name,inn\nAlpha,7707083893\n"), status="completed")

    def login(self, user):
        self.client.force_login(user)

    def test_list_does_not_touch_dates_and_hides_foreign_batches(self):
        self.login(self.owner)
        response = self.client.get(reverse("import_list"))
        self.assertEqual(list(response.context["page"].object_list), [self.batch])
        self.batch.refresh_from_db()
        self.assertIsNone(self.batch.last_accessed_at)
        self.assertIsNone(self.batch.source_created_at)
        self.assertIsNone(self.batch.source_modified_at)
        self.assertIsNone(self.batch.last_verified_at)

    def test_card_and_download_record_access_without_changing_modified_date(self):
        self.login(self.owner)
        modified = self.batch.updated_at
        self.assertEqual(self.client.get(reverse("batch_detail", args=[self.batch.pk])).status_code, 200)
        self.batch.refresh_from_db(); self.source.refresh_from_db()
        self.assertIsNotNone(self.batch.last_accessed_at)
        self.assertEqual(self.batch.last_accessed_at, self.source.last_accessed_at)
        self.assertEqual(self.batch.updated_at, modified)
        response = self.client.get(reverse("batch_download", args=[self.batch.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"name,inn\nAlpha,7707083893\n")
        self.assertTrue(AuditEvent.objects.filter(action="IMPORT_DOWNLOADED").exists())

    def test_foreign_card_download_and_edit_are_denied_without_access_event(self):
        self.login(self.owner)
        for name in ("batch_detail", "batch_download"):
            self.assertEqual(self.client.get(reverse(name, args=[self.foreign_batch.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("source_edit", args=[self.foreign.pk]), {}).status_code, 404)
        self.assertFalse(AuditEvent.objects.exists())

    def test_invalid_and_unknown_dates(self):
        self.login(self.owner)
        url = reverse("batch_detail", args=[self.batch.pk])
        response = self.client.post(url, {"source_created_at": "2026-10-10T10:00", "source_modified_at": "2026-10-09T10:00"})
        self.assertTrue(response.context["form"].errors)
        self.assertFalse(AuditEvent.objects.exists())
        self.assertEqual(self.client.post(url, {"source_created_at": "", "source_modified_at": ""}).status_code, 302)
        self.batch.refresh_from_db()
        self.assertIsNone(self.batch.source_created_at)

    def test_pagination_filters_and_parameter_preservation(self):
        for index in range(35):
            self.make_batch(self.source, f"synthetic-{index}", index)
        self.login(self.owner)
        response = self.client.get(reverse("import_list"), {"kind": "csv", "min_size": "0", "q": "synthetic", "sort": "name", "page": "2"})
        self.assertEqual(response.context["page"].paginator.count, 35)
        self.assertEqual(len(response.context["page"]), 5)
        self.assertIn("kind=csv", response.context["page_query"])
        self.assertNotIn("page=", response.context["page_query"])
        for params in ({"sort": "source__owner__password"}, {"min_size": "bad"}, {"min_size": "5", "max_size": "1"}):
            response = self.client.get(reverse("import_list"), params)
            self.assertTrue(response.context["filter_form"].errors)
            self.assertNotIn(self.foreign_batch, response.context["page"].object_list)

    def test_auditor_can_read_but_cannot_mutate(self):
        self.login(self.auditor)
        self.assertEqual(self.client.get(reverse("batch_detail", args=[self.foreign_batch.pk])).status_code, 200)
        for name, args in (("source_create", []), ("source_edit", [self.source.pk]), ("batch_detail", [self.batch.pk]), ("user_roles", [])):
            self.assertEqual(self.client.post(reverse(name, args=args), {}).status_code, 403)

    def test_multiple_roles_preserve_steward_access(self):
        self.owner.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
        self.login(self.owner)
        self.assertEqual(self.client.get(reverse("source_edit", args=[self.foreign.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("import_list")).context["page"].paginator.count, 2)

    def test_owner_creation_ignores_forged_owner_and_audits(self):
        self.login(self.owner)
        response = self.client.post(reverse("source_create"), {"name": "Created", "code": "created", "kind": "csv", "owner": self.other.pk, "active": "on", "retention_days": "1"})
        self.assertEqual(response.status_code, 302)
        source = DataSource.objects.get(code="created")
        self.assertEqual(source.owner, self.owner)
        self.assertEqual(source.retention_days, 1095)
        self.assertTrue(AuditEvent.objects.filter(action="SOURCE_CREATED").exists())

    def test_owner_dashboard_is_scoped_and_does_not_persist_snapshot(self):
        from apps.quality.services import calculate_snapshot
        SourceRecord.objects.create(source=self.source, batch=self.batch, name="Own", raw_payload={}, is_valid=True)
        SourceRecord.objects.create(source=self.foreign, batch=self.foreign_batch, name="Foreign", raw_payload={})
        self.login(self.owner)
        self.assertIsNone(self.client.get(reverse("dashboard")).context["snapshot"])
        calculate_snapshot(owner=self.owner)
        count = EcologySnapshot.objects.count()
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["snapshot"].total_records, 1)
        self.assertEqual(response.context["snapshot"].total_bytes, 10)
        self.assertEqual(EcologySnapshot.objects.count(), count)

    def test_only_administrator_assigns_roles(self):
        url = reverse("user_roles")
        self.login(self.steward)
        self.assertEqual(self.client.post(url, {"user": self.other.pk, "roles": ["Администратор"]}).status_code, 403)
        self.login(self.administrator)
        self.assertEqual(self.client.post(url, {"user": self.other.pk, "roles": ["Аудитор"]}).status_code, 302)
        self.assertEqual(list(self.other.groups.values_list("name", flat=True)), ["Аудитор"])
        self.assertTrue(AuditEvent.objects.filter(action="USER_ROLES_UPDATED").exists())

    def test_direct_media_and_unassigned_user_are_denied(self):
        self.login(self.owner)
        self.assertEqual(self.client.get(self.batch.file.url).status_code, 404)
        self.login(get_user_model().objects.create_user("unassigned"))
        self.assertEqual(self.client.get(reverse("import_list")).status_code, 403)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 403)

    def test_admin_paths_respect_role_and_object_scope(self):
        for user in (self.owner, self.auditor, self.steward):
            user.is_staff = True; user.save(update_fields=["is_staff"])
            self.login(user)
            self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 403)
            self.assertEqual(self.client.post(reverse("admin:sources_datasource_delete", args=[self.source.pk]), {"post": "yes"}).status_code, 403)
        self.login(self.owner)
        response = self.client.get(reverse("admin:sources_importbatch_changelist"))
        self.assertEqual(response.context["cl"].result_count, 1)

    def test_admin_source_change_has_before_and_after_audit(self):
        self.steward.is_staff = True; self.steward.save(update_fields=["is_staff"])
        self.login(self.steward)
        response = self.client.post(reverse("admin:sources_datasource_change", args=[self.source.pk]),
            {"name": "Changed source", "code": "own", "kind": "csv", "owner": self.owner.pk, "active": "on", "retention_days": "1095", "_save": "Save"})
        self.assertEqual(response.status_code, 302)
        event = AuditEvent.objects.get(action="SOURCE_UPDATED")
        self.assertEqual(event.before["name"], "Own")
        self.assertEqual(event.after["name"], "Changed source")

    def test_access_date_filters_use_real_dates(self):
        self.login(self.owner)
        now = timezone.now()
        ImportBatch.objects.filter(pk=self.batch.pk).update(last_accessed_at=now)
        response = self.client.get(reverse("import_list"), {"accessed_from": timezone.localdate().isoformat(), "accessed_to": timezone.localdate().isoformat()})
        self.assertEqual(response.context["page"].paginator.count, 1)
        response = self.client.get(reverse("import_list"), {"never_accessed": "on"})
        self.assertEqual(response.context["page"].paginator.count, 0)

    def test_creation_of_api_source_requires_url(self):
        self.login(self.owner)
        response = self.client.post(reverse("source_create"), {"name": "No endpoint", "code": "no-endpoint", "kind": "api", "active": "on"})
        self.assertIn("endpoint_url", response.context["form"].errors)
        self.assertFalse(DataSource.objects.filter(code="no-endpoint").exists())

    def test_missing_download_does_not_record_access(self):
        self.login(self.owner)
        self.batch.file.delete(save=False)
        response = self.client.get(reverse("batch_download", args=[self.batch.pk]))
        self.assertEqual(response.status_code, 404)
        self.batch.refresh_from_db()
        self.assertIsNone(self.batch.last_accessed_at)
