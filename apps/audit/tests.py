from django.contrib.auth import get_user_model
from django.test import TestCase
from .services import append_event, verify_chain
class AuditTests(TestCase):
    def test_chain(self):
        user = get_user_model().objects.create_user("tester", password="safe-test-password")
        append_event(actor=user, action="CREATE", entity_type="Test", entity_id="1", after={"ok": True})
        append_event(actor=user, action="UPDATE", entity_type="Test", entity_id="1", before={"ok": True}, after={"ok": False})
        self.assertEqual(verify_chain(), (True, None))
