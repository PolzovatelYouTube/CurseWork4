import io
import socket
import tempfile
from unittest.mock import Mock, patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from .forms import UploadForm
from .models import DataSource, ImportBatch
from .services import fetch_api_payload
from apps.quality.validators import valid_inn, valid_ogrn


class IdentifierSecurityTests(SimpleTestCase):
    def test_zero_identifiers_do_not_pass_checksum_validation(self):
        for value in ("0" * 10, "0" * 12):
            self.assertFalse(valid_inn(value))
        for value in ("0" * 13, "0" * 15):
            self.assertFalse(valid_ogrn(value))
        self.assertTrue(valid_inn("7707083893"))
        self.assertTrue(valid_inn("7736050003"))


@override_settings(ALLOW_PRIVATE_API_SOURCES=False)
class ApiTransportSecurityTests(SimpleTestCase):
    def dns(self, *addresses):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)) for address in addresses]

    def test_nonpublic_and_mixed_dns_are_rejected_before_connecting(self):
        for addresses in (("127.0.0.1",), ("10.0.0.1",), ("169.254.169.254",),
                          ("0.0.0.0",), ("224.0.0.1",), ("::1",),
                          ("::ffff:127.0.0.1",), ("8.8.8.8", "10.0.0.1"), ()):
            with self.subTest(addresses=addresses), patch("socket.getaddrinfo", return_value=self.dns(*addresses)), patch("http.client.HTTPSConnection") as connect:
                with self.assertRaises(ValueError):
                    fetch_api_payload("https://example.invalid/data")
                connect.assert_not_called()

    def test_credentials_scheme_controls_and_fragment_are_rejected(self):
        for url in ("file:///etc/passwd", "https://user:password@example.invalid/",
                    "https://example.invalid/#fragment", "https://example.invalid/\r\nHost:localhost"):
            with self.subTest(url=url), patch("socket.getaddrinfo") as dns:
                with self.assertRaises(ValueError):
                    fetch_api_payload(url)
                dns.assert_not_called()

    def transport(self, status=200, content=b'[{"name":"Synthetic"}]'):
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = status
        response.read.return_value = content
        return connection, response

    def test_connection_is_pinned_but_tls_hostname_is_preserved(self):
        connection, response = self.transport()
        with patch("socket.getaddrinfo", return_value=self.dns("8.8.8.8")) as dns, patch("http.client.HTTPSConnection", return_value=connection) as factory, patch("socket.create_connection") as create:
            content, rows = fetch_api_payload("https://example.invalid/data?q=synthetic")
            factory.assert_called_once_with("example.invalid", 443, timeout=3)
            connection._create_connection(("example.invalid", 443), 3)
            create.assert_called_once_with(("8.8.8.8", 443), 3, None)
            dns.assert_called_once()
            connection.request.assert_called_once_with("GET", "/data?q=synthetic", headers={"Accept": "application/json"})
            response.read.assert_called_once_with(25 * 1024 * 1024 + 1)
            connection.close.assert_called_once()
            self.assertEqual(rows, [{"name": "Synthetic"}])
            self.assertEqual(content, b'[{"name":"Synthetic"}]')

    def test_redirect_error_oversize_and_invalid_payload_are_rejected(self):
        cases = ((302, b"[]"), (500, b"[]"), (200, b"x" * (25 * 1024 * 1024 + 1)),
                 (200, b"not-json"), (200, b'{"results":{}}'), (200, b'["not-an-object"]'),
                 (200, b"[" * 2000 + b"0" + b"]" * 2000))
        for status, content in cases:
            connection, response = self.transport(status, content)
            with self.subTest(status=status, length=len(content)), patch("socket.getaddrinfo", return_value=self.dns("8.8.8.8")), patch("http.client.HTTPSConnection", return_value=connection):
                with self.assertRaises(ValueError):
                    fetch_api_payload("https://example.invalid/data")
                connection.close.assert_called_once()
                if status != 200:
                    response.read.assert_not_called()

    def test_network_error_does_not_expose_url_token(self):
        connection, _ = self.transport()
        connection.connect.side_effect = OSError("synthetic-private-token")
        with patch("socket.getaddrinfo", return_value=self.dns("8.8.8.8")), patch("http.client.HTTPSConnection", return_value=connection):
            with self.assertRaisesMessage(ValueError, "API недоступен") as error:
                fetch_api_payload("https://example.invalid/?token=synthetic-private-token")
            self.assertNotIn("synthetic-private-token", str(error.exception))
            connection.close.assert_called_once()


class UploadSecurityTests(SimpleTestCase):
    def clean(self, name, content, size=None):
        form = UploadForm()
        upload = SimpleUploadedFile(name, content)
        if size is not None:
            upload.size = size
        form.cleaned_data = {"file": upload}
        return form.clean_file()

    def test_invalid_empty_and_oversized_files(self):
        from django.core.exceptions import ValidationError
        for name, content, size in (("payload.html", b"<script>bad</script>", None),
                                    ("empty.csv", b"", None), ("fake.xlsx", b"not-zip", None),
                                    ("large.csv", b"name", 25 * 1024 * 1024 + 1)):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                self.clean(name, content, size)

    def test_zip_with_excessive_entries_is_rejected(self):
        from django.core.exceptions import ValidationError
        buffer = io.BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr("[Content_Types].xml", b"<Types/>")
            archive.writestr("xl/workbook.xml", b"<workbook/>")
            for index in range(1999):
                archive.writestr(f"part-{index}", b"")
        with self.assertRaises(ValidationError):
            self.clean("bomb.xlsx", buffer.getvalue())

    def test_valid_xlsx_is_rewound(self):
        workbook = Workbook()
        buffer = io.BytesIO()
        workbook.save(buffer)
        workbook.close()
        upload = self.clean("valid.xlsx", buffer.getvalue())
        self.assertEqual(upload.tell(), 0)


class RequestSecurityTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        settings = override_settings(MEDIA_ROOT=directory.name, BACKUP_ROOT=directory.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.user = get_user_model().objects.create_user("synthetic-security-owner")
        self.user.groups.add(Group.objects.get_or_create(name="Владелец данных")[0])
        self.source = DataSource.objects.create(name="Synthetic", code="security", kind="api", owner=self.user, endpoint_url="https://example.invalid/")
        self.client.force_login(self.user)

    def test_csrf_denies_import_before_network_or_queue(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        with patch("apps.sources.views.fetch_api_payload") as fetch, patch("apps.sources.tasks.process_import.delay") as queue:
            self.assertEqual(client.post(reverse("import_api", args=[self.source.pk])).status_code, 403)
            fetch.assert_not_called()
            queue.assert_not_called()
        self.assertFalse(ImportBatch.objects.exists())

    def test_source_text_is_escaped_and_sql_like_search_is_literal(self):
        attack = '<script>alert("synthetic")</script>'
        self.source.name = attack
        self.source.save(update_fields=["name"])
        response = self.client.get(reverse("source_list"))
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, attack)
        response = self.client.get(reverse("import_list"), {"q": "' OR 1=1; DROP TABLE sources_datasource; --"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page"].paginator.count, 0)
        self.assertTrue(DataSource.objects.filter(pk=self.source.pk).exists())

    def test_upload_cannot_select_foreign_source(self):
        other = get_user_model().objects.create_user("synthetic-other-owner")
        foreign = DataSource.objects.create(name="Foreign", code="foreign-security", kind="csv", owner=other)
        with patch("apps.sources.tasks.process_import.delay") as queue:
            response = self.client.post(reverse("upload"), {"source": foreign.pk, "file": SimpleUploadedFile("safe.csv", b"name,inn\nSynthetic,7707083893\n")})
            self.assertEqual(response.status_code, 200)
            self.assertIn("source", response.context["form"].errors)
            queue.assert_not_called()
        self.assertFalse(ImportBatch.objects.exists())
