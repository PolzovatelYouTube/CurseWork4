from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from apps.sources.models import DataSource, ImportBatch, SourceRecord
from apps.audit.models import AuditEvent
from .models import GoldenSupplier, GoldenSupplierVersion, MergeCandidate
from .services import approve_candidate


class SupplierManagementTests(TestCase):
    def setUp(self):
        self.steward = get_user_model().objects.create_user("steward")
        self.steward.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
        self.owner = get_user_model().objects.create_user("owner")
        self.owner.groups.add(Group.objects.get_or_create(name="Владелец данных")[0])
        self.other = get_user_model().objects.create_user("other")
        self.other.groups.add(Group.objects.get_or_create(name="Владелец данных")[0])
        self.source = DataSource.objects.create(name="Own", code="own", kind="csv", owner=self.owner)
        self.foreign = DataSource.objects.create(name="Foreign", code="foreign", kind="api", owner=self.other)
        self.first = GoldenSupplier.objects.create(name="Alpha", inn="7707083893", created_by=self.steward, updated_by=self.steward)
        self.second = GoldenSupplier.objects.create(name="Beta", inn="500100732259", created_by=self.steward, updated_by=self.steward)
        self.left = self.record(self.source, self.first, "left")
        self.right = self.record(self.foreign, self.second, "right")
        self.candidate = MergeCandidate.objects.create(left_record=self.left, right_record=self.right, confidence=.9)
        self.choices = {"name": "left", "inn": "right"}

    def record(self, source, golden, label):
        batch = ImportBatch.objects.create(source=source, uploaded_by=source.owner, original_name=label+".csv", checksum_sha256=label, size_bytes=100)
        return SourceRecord.objects.create(source=source, batch=batch, name=golden.name, inn=golden.inn, raw_payload={}, golden_record=golden)

    def test_explicit_survivor_preserves_uuid_and_old_versions(self):
        GoldenSupplierVersion.objects.create(golden=self.first, version=3, snapshot={"name": "Alpha"}, changed_by=self.steward, reason="Original")
        golden = approve_candidate(self.candidate.pk, self.steward, choices=self.choices, survivor_id=str(self.second.pk))
        self.assertEqual(golden.pk, self.second.pk)
        self.first.refresh_from_db()
        self.assertEqual(self.first.merged_into_id, self.second.pk)
        self.assertEqual(self.first.versions.get().version, 3)
        self.assertEqual(self.first.versions.get().snapshot, {"name": "Alpha"})
        self.assertFalse(SourceRecord.objects.filter(golden_record=self.first).exists())
        self.assertEqual(SourceRecord.objects.filter(golden_record=self.second).count(), 2)
        event = AuditEvent.objects.get(action="MERGE_APPROVED")
        self.assertEqual(event.metadata["donor_id"], str(self.first.pk))
        self.assertIn(self.left.pk, event.metadata["transferred_records"])

    def test_same_inn_can_remain_in_historical_donor(self):
        golden = approve_candidate(self.candidate.pk, self.steward, choices=self.choices)
        self.second.refresh_from_db()
        self.assertEqual(golden.inn, self.second.inn)
        self.assertEqual(GoldenSupplier.objects.filter(inn=golden.inn, merged_into__isnull=True).count(), 1)

    def test_forged_survivor_is_rejected(self):
        with self.assertRaises(ValidationError):
            approve_candidate(self.candidate.pk, self.steward, choices=self.choices, survivor_id="not-a-member")
        self.first.refresh_from_db(); self.second.refresh_from_db()
        self.assertIsNone(self.first.merged_into_id)
        self.assertIsNone(self.second.merged_into_id)

    def test_merge_failure_restores_donor_and_all_links(self):
        before = list(SourceRecord.objects.order_by("pk").values_list("pk", "golden_record_id"))
        with patch("apps.suppliers.services.append_event", side_effect=RuntimeError("Synthetic audit failure")):
            with self.assertRaises(RuntimeError):
                approve_candidate(self.candidate.pk, self.steward, choices=self.choices)
        self.second.refresh_from_db()
        self.assertIsNone(self.second.merged_into_id)
        self.assertEqual(list(SourceRecord.objects.order_by("pk").values_list("pk", "golden_record_id")), before)
        self.assertFalse(GoldenSupplierVersion.objects.exists())

    def test_owner_api_and_html_are_scoped(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("supplier_list"))
        self.assertEqual(list(response.context["page"].object_list), [self.first])
        response = self.client.get("/api/suppliers/")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        items = data["results"] if isinstance(data, dict) else data
        self.assertEqual([item["id"] for item in items], [str(self.first.pk)])
        self.assertEqual(self.client.get(f"/api/suppliers/{self.second.pk}/").status_code, 404)
        self.assertEqual(self.client.get(reverse("supplier_detail", args=[self.second.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("supplier_edit", args=[self.first.pk]), {}).status_code, 403)

    def test_supplier_metadata_filters_and_bad_sort(self):
        self.client.force_login(self.steward)
        response = self.client.get(reverse("supplier_list"), {"kind": "api", "min_size": "50", "sort": "size", "never_accessed": "on"})
        self.assertEqual(list(response.context["page"].object_list), [self.second])
        response = self.client.get(reverse("supplier_list"), {"sort": "created_by__password"})
        self.assertTrue(response.context["filter_form"].errors)

    def test_edit_creates_version_and_before_after_audit(self):
        self.client.force_login(self.steward)
        response = self.client.post(reverse("supplier_edit", args=[self.first.pk]), {"name": "Changed", "inn": self.first.inn, "status": "active"})
        self.assertEqual(response.status_code, 302)
        self.first.refresh_from_db()
        self.assertEqual(self.first.name, "Changed")
        self.assertEqual(self.first.versions.get().snapshot["name"], "Changed")
        event = AuditEvent.objects.get(action="SUPPLIER_UPDATED")
        self.assertEqual(event.before["name"], "Alpha")
        self.assertEqual(event.after["name"], "Changed")

    def test_invalid_edit_keeps_existing_version_and_value(self):
        self.client.force_login(self.steward)
        response = self.client.post(reverse("supplier_edit", args=[self.first.pk]), {"name": "Changed", "inn": "7707083894", "status": "active"})
        self.assertTrue(response.context["form"].errors)
        self.first.refresh_from_db()
        self.assertEqual(self.first.name, "Alpha")
        self.assertFalse(self.first.versions.exists())

    def test_historical_supplier_is_not_editable_and_not_in_catalog_api(self):
        approve_candidate(self.candidate.pk, self.steward, choices=self.choices)
        self.client.force_login(self.steward)
        self.assertEqual(self.client.get(reverse("supplier_edit", args=[self.second.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("supplier_detail", args=[self.second.pk])).status_code, 200)
        self.assertEqual(self.client.get(f"/api/suppliers/{self.second.pk}/").status_code, 404)

    def test_admin_edit_uses_same_versioned_service(self):
        self.steward.is_staff = True; self.steward.save(update_fields=["is_staff"])
        self.client.force_login(self.steward)
        response = self.client.post(reverse("admin:suppliers_goldensupplier_change", args=[self.first.pk]), {"name": "Admin changed", "inn": self.first.inn, "status": "active", "_save": "Save"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.first.versions.count(), 1)
        self.assertTrue(AuditEvent.objects.filter(action="SUPPLIER_UPDATED").exists())

    def test_auditor_and_unassigned_cannot_write_api(self):
        for name, role in (("auditor", "Аудитор"), ("unassigned", None)):
            user = get_user_model().objects.create_user(name)
            if role:
                user.groups.add(Group.objects.get_or_create(name=role)[0])
            self.client.force_login(user)
            self.assertEqual(self.client.post("/api/suppliers/", {}).status_code, 403)
            self.assertEqual(self.client.post(reverse("supplier_create"), {}).status_code, 403)
