import tempfile
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from apps.common.author import AUTHOR


class AuthorPageTests(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        settings = override_settings(BACKUP_ROOT=directory.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.user = get_user_model().objects.create_user("synthetic-author-reader")

    def test_anonymous_is_redirected_and_unassigned_user_is_denied(self):
        url = reverse("about_author")
        self.assertRedirects(self.client.get(url), reverse("login") + "?next=" + url, fetch_redirect_response=False)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_all_roles_can_read_placeholders_and_menu_link(self):
        for role in ("Владелец данных", "Data Steward", "Администратор", "Аудитор"):
            with self.subTest(role=role):
                self.user.groups.set([Group.objects.get_or_create(name=role)[0]])
                self.client.force_login(self.user)
                response = self.client.get(reverse("about_author"))
                self.assertEqual(response.status_code, 200)
                for value in AUTHOR.values():
                    self.assertContains(response, value)
                self.assertContains(response, 'href="' + reverse("about_author") + '"')

    def test_author_fields_are_escaped(self):
        self.user.groups.add(Group.objects.get_or_create(name="Аудитор")[0])
        self.client.force_login(self.user)
        attack = '<script>alert("synthetic")</script>'
        with patch("apps.common.views.AUTHOR", {key: attack for key in AUTHOR}):
            response = self.client.get(reverse("about_author"))
        self.assertContains(response, "&lt;script&gt;", count=6)
        self.assertNotContains(response, attack)
