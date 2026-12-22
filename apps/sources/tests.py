import io
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from .models import DataSource, ImportBatch
from .services import process_batch, read_rows


def xlsx_file(rows):
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    stream = io.BytesIO()
    workbook.save(stream)
    workbook.close()
    return SimpleUploadedFile("synthetic.xlsx", stream.getvalue())


class ReadRowsTests(SimpleTestCase):
    def test_xlsx_skips_header_and_blank_rows(self):
        file = xlsx_file([
            [" Наименование ", "ИНН", "E-mail", "id"],
            ["Alpha", "7707083893", "a@example.invalid", "1"],
            [None, None, None, None],
            [" ", "", None, None],
            ["Beta", "7707083893", None, "2"],
        ])
        self.assertEqual(list(read_rows(file)), [
            {"name": "Alpha", "inn": "7707083893", "email": "a@example.invalid", "source_record_id": "1"},
            {"name": "Beta", "inn": "7707083893", "email": "", "source_record_id": "2"},
        ])

    def test_empty_workbook_and_header_only_have_no_rows(self):
        for rows in ([], [["Наименование", "ИНН"]]):
            with self.subTest(rows=rows):
                self.assertEqual(list(read_rows(xlsx_file(rows))), [])

    def test_zero_byte_xlsx_has_clear_error(self):
        with self.assertRaisesRegex(ValueError, "Файл XLSX пуст"):
            list(read_rows(SimpleUploadedFile("empty.xlsx", b"")))

    def test_invalid_xlsx_is_rejected(self):
        from zipfile import BadZipFile
        with self.assertRaises(BadZipFile):
            list(read_rows(SimpleUploadedFile("bad.xlsx", b"not an xlsx")))

    def test_csv_delimiters_bom_and_aliases(self):
        for delimiter in (",", ";"):
            with self.subTest(delimiter=delimiter):
                content = delimiter.join(["Наименование", "ИНН", "id"]) + "\n"
                content += delimiter.join(["Alpha", "7707083893", "1"]) + "\n"
                file = SimpleUploadedFile("synthetic.csv", content.encode("utf-8-sig"))
                self.assertEqual(list(read_rows(file)), [{
                    "name": "Alpha", "inn": "7707083893", "source_record_id": "1",
                }])


class XlsxImportTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        settings = override_settings(MEDIA_ROOT=directory.name, FUZZY_MATCH_THRESHOLD=0.72)
        settings.enable()
        self.addCleanup(settings.disable)
        self.user = get_user_model().objects.create_user("synthetic-owner")
        self.source = DataSource.objects.create(
            name="Synthetic XLSX", code="xlsx", kind=DataSource.Kind.EXCEL, owner=self.user,
        )

    def test_batch_counts_only_data_rows(self):
        batch = ImportBatch.objects.create(
            source=self.source, uploaded_by=self.user, original_name="synthetic.xlsx",
            checksum_sha256="synthetic", file=xlsx_file([
                ["Наименование", "ИНН"], ["Alpha", "7707083893"],
                [None, None], ["Beta", "7707083893"],
            ]),
        )
        process_batch(batch.pk)
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.COMPLETED)
        self.assertEqual((batch.row_count, batch.valid_count, batch.invalid_count), (2, 2, 0))
        self.assertEqual(list(batch.records.values_list("name", flat=True)), ["Alpha", "Beta"])

    def test_overlong_kpp_is_preserved_and_does_not_rollback_other_rows(self):
        long_kpp = "990101001123"
        batch = ImportBatch.objects.create(source=self.source, uploaded_by=self.user, original_name="long.xlsx",
            checksum_sha256="long-kpp", file=xlsx_file([
                ["Наименование", "ИНН", "КПП"], ["Alpha", "7707083893", long_kpp],
                ["Beta", "7736050003", "773601001"]]))
        process_batch(batch.pk)
        batch.refresh_from_db()
        self.assertEqual((batch.status, batch.row_count, batch.valid_count, batch.invalid_count), ("completed", 2, 1, 1))
        record = batch.records.get(name="Alpha")
        self.assertEqual(record.raw_payload["kpp"], long_kpp)
        self.assertEqual(record.normalized["kpp"], long_kpp)
        self.assertEqual(record.kpp, "")
        self.assertTrue(record.quality_issues.filter(rule_code="field_length_exceeded", field_name="kpp").exists())
        from apps.quality.services import calculate_snapshot
        counts = calculate_snapshot(persist=False).metrics["record_counts"]
        self.assertEqual((counts["invalid"],counts["incomplete"]),(1,0))

    def test_empty_workbook_and_header_only_complete_with_zero_records(self):
        for index, rows in enumerate(([], [["Наименование", "ИНН"]])):
            with self.subTest(rows=rows):
                batch = ImportBatch.objects.create(
                    source=self.source, uploaded_by=self.user, original_name="empty.xlsx",
                    checksum_sha256=str(index), file=xlsx_file(rows),
                )
                process_batch(batch.pk)
                batch.refresh_from_db()
                self.assertEqual(batch.status, ImportBatch.Status.COMPLETED)
                self.assertEqual(batch.row_count, 0)
                self.assertFalse(batch.records.exists())


class ApiImportPermissionsTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        settings = override_settings(MEDIA_ROOT=directory.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.owner = get_user_model().objects.create_user("synthetic-owner")
        self.other = get_user_model().objects.create_user("synthetic-other")
        self.source = DataSource.objects.create(
            name="Synthetic API", code="api", kind=DataSource.Kind.API,
            owner=self.owner, endpoint_url="https://example.invalid/suppliers",
        )
        self.url = reverse("import_api", args=[self.source.pk])
        fetch_patch = patch("apps.sources.views.fetch_api_payload")
        self.fetch = fetch_patch.start()
        self.addCleanup(fetch_patch.stop)
        self.fetch.return_value = (b'[{"name": "Synthetic"}]', [{"name": "Synthetic"}])
        queue_patch = patch("apps.sources.tasks.process_import.delay")
        self.queue = queue_patch.start()
        self.addCleanup(queue_patch.stop)

    def roles(self, user, *names):
        user.groups.set([Group.objects.get_or_create(name=name)[0] for name in names])
        self.client.force_login(user)

    def assert_denied_without_side_effects(self, url, status):
        response = self.client.post(url)
        self.assertEqual(response.status_code, status)
        self.fetch.assert_not_called()
        self.queue.assert_not_called()
        self.assertFalse(ImportBatch.objects.exists())

    def assert_allowed(self):
        response = self.client.post(self.url)
        self.assertRedirects(response, reverse("import_list"), fetch_redirect_response=False)
        self.fetch.assert_called_once_with(self.source.endpoint_url)
        batch = ImportBatch.objects.get()
        self.assertEqual(batch.source, self.source)
        self.queue.assert_called_once_with(batch.pk)

    def test_owner_can_import_own_source(self):
        self.roles(self.owner, "Владелец данных")
        self.assert_allowed()

    def test_metadata_matches_stored_api_file_instead_of_response_wrapper(self):
        import hashlib
        self.roles(self.owner, "Владелец данных")
        self.fetch.return_value = (b'{"results": [{"name": "Test"}], "meta": "wrapper"}', [{"name": "Тест"}])
        self.assert_allowed()
        batch = ImportBatch.objects.get()
        with batch.file.open("rb") as file:
            content = file.read()
        self.assertEqual(batch.size_bytes, len(content))
        self.assertEqual(batch.checksum_sha256, hashlib.sha256(content).hexdigest())

    def test_owner_cannot_import_other_source(self):
        self.roles(self.other, "Владелец данных")
        self.assert_denied_without_side_effects(self.url, 403)

    def test_steward_can_import_other_source(self):
        self.roles(self.other, "Data Steward")
        self.assert_allowed()

    def test_administrator_can_import_other_source(self):
        self.roles(self.other, "Администратор")
        self.assert_allowed()

    def test_owner_and_steward_can_import_other_source(self):
        self.roles(self.other, "Владелец данных", "Data Steward")
        self.assert_allowed()

    def test_owner_and_administrator_can_import_other_source(self):
        self.roles(self.other, "Владелец данных", "Администратор")
        self.assert_allowed()

    def test_superuser_can_import_other_source(self):
        self.other.is_superuser = True
        self.other.save(update_fields=["is_superuser"])
        self.client.force_login(self.other)
        self.assert_allowed()

    def test_auditor_cannot_import(self):
        self.roles(self.owner, "Аудитор")
        self.assert_denied_without_side_effects(self.url, 403)

    def test_anonymous_cannot_import(self):
        self.assert_denied_without_side_effects(self.url, 302)

    def test_missing_source_returns_404(self):
        self.roles(self.other, "Data Steward")
        self.assert_denied_without_side_effects(reverse("import_api", args=[999999]), 404)

    def test_disabled_source_returns_404(self):
        self.roles(self.other, "Data Steward")
        self.source.active = False
        self.source.save(update_fields=["active"])
        self.assert_denied_without_side_effects(self.url, 404)

    def test_non_api_source_returns_404(self):
        self.roles(self.other, "Data Steward")
        self.source.kind = DataSource.Kind.CSV
        self.source.save(update_fields=["kind"])
        self.assert_denied_without_side_effects(self.url, 404)

    def test_get_does_not_start_import(self):
        self.roles(self.owner, "Владелец данных")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.fetch.assert_not_called()
        self.queue.assert_not_called()

    def test_fetch_error_reports_failure_without_batch(self):
        self.roles(self.owner, "Владелец данных")
        self.fetch.side_effect = ValueError("Synthetic source error")
        response = self.client.post(self.url)
        from django.contrib.messages import get_messages
        self.assertTrue(any("Synthetic source error" in str(message) for message in get_messages(response.wsgi_request)))
        self.assertEqual(response.status_code, 302)
        self.queue.assert_not_called()
        self.assertFalse(ImportBatch.objects.exists())


class ImportFailureTests(XlsxImportTests):
    def make_batch(self):
        return ImportBatch.objects.create(source=self.source, uploaded_by=self.user,
            original_name="synthetic.xlsx", checksum_sha256="failure-test",
            file=xlsx_file([["Наименование", "ИНН"], ["Alpha", "7707083893"], ["Alpha", "7707083893"]]))

    def test_error_after_rows_rolls_back_data_but_saves_failure(self):
        from apps.audit.models import AuditEvent
        from apps.quality.models import QualityIssue
        from apps.suppliers.models import MergeCandidate
        batch = self.make_batch()
        def broken_rows(file):
            yield {"name": "Alpha", "inn": "7707083893"}
            yield {"name": "Beta", "inn": ""}
            raise ValueError("Synthetic parsing failure")
        with patch("apps.sources.services.read_rows", side_effect=broken_rows):
            with self.assertRaisesMessage(ValueError, "Synthetic parsing failure"):
                process_batch(batch.pk)
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.FAILED)
        self.assertIn("Synthetic parsing failure", batch.error_message)
        self.assertIsNotNone(batch.finished_at)
        self.assertFalse(batch.records.exists())
        self.assertFalse(QualityIssue.objects.exists())
        self.assertFalse(MergeCandidate.objects.exists())
        self.assertEqual(AuditEvent.objects.filter(action="IMPORT_FAILED").count(), 1)
        self.assertFalse(AuditEvent.objects.filter(action="IMPORT_COMPLETED").exists())

    def test_candidate_failure_rolls_back_candidates_and_completed_event(self):
        from apps.suppliers.services import find_merge_candidates
        from apps.suppliers.models import MergeCandidate
        from apps.audit.models import AuditEvent
        batch = self.make_batch()
        def broken_matching(batch_id):
            find_merge_candidates(batch_id)
            raise RuntimeError("Synthetic matching failure")
        with patch("apps.suppliers.services.find_merge_candidates", side_effect=broken_matching):
            with self.assertRaises(RuntimeError):
                process_batch(batch.pk)
        self.assertFalse(batch.records.exists())
        self.assertFalse(MergeCandidate.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action="IMPORT_COMPLETED").exists())
        process_batch(batch.pk)
        count = batch.records.count()
        process_batch(batch.pk)
        self.assertEqual(batch.records.count(), count)
        self.assertEqual(AuditEvent.objects.filter(action="IMPORT_COMPLETED").count(), 1)


class QueueFailureTests(ApiImportPermissionsTests):
    def test_api_broker_failure_and_retry_reuse_saved_batch(self):
        from kombu.exceptions import OperationalError
        from apps.audit.models import AuditEvent
        self.roles(self.owner, "Владелец данных")
        self.queue.side_effect = OperationalError("Synthetic broker failure")
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 302)
        batch = ImportBatch.objects.get()
        self.assertEqual(batch.status, ImportBatch.Status.FAILED)
        self.assertIn("Очередь недоступна", batch.error_message)
        self.assertTrue(AuditEvent.objects.filter(action="IMPORT_QUEUE_FAILED").exists())
        self.queue.side_effect = None
        response = self.client.post(reverse("retry_import", args=[batch.pk]))
        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.QUEUED)
        self.assertEqual(batch.error_message, "")
        self.assertEqual(ImportBatch.objects.count(), 1)
        self.fetch.assert_called_once()
        self.queue.reset_mock()
        self.client.post(reverse("retry_import", args=[batch.pk]))
        self.queue.assert_not_called()

    def test_file_broker_failure_and_retry(self):
        from kombu.exceptions import OperationalError
        self.roles(self.owner, "Владелец данных")
        self.queue.side_effect = OperationalError("Synthetic broker failure")
        self.client.post(reverse("upload"), {"source": self.source.pk,
            "file": SimpleUploadedFile("synthetic.csv", b"name,inn\nAlpha,7707083893\n")})
        batch = ImportBatch.objects.get()
        self.assertEqual(batch.status, ImportBatch.Status.FAILED)
        self.queue.side_effect = None
        self.client.post(reverse("retry_import", args=[batch.pk]))
        self.assertEqual(ImportBatch.objects.count(), 1)
        self.fetch.assert_not_called()

    def test_other_owner_cannot_retry(self):
        batch = ImportBatch.objects.create(source=self.source, uploaded_by=self.owner,
            original_name="synthetic.json", checksum_sha256="retry", status=ImportBatch.Status.FAILED)
        self.roles(self.other, "Владелец данных")
        self.assertEqual(self.client.post(reverse("retry_import", args=[batch.pk])).status_code, 403)
        self.queue.assert_not_called()

