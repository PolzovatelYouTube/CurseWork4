from django.contrib.auth import get_user_model
from django.test import TestCase
from django.core.exceptions import PermissionDenied
from django.db import connection
from .models import AuditEvent
from .services import append_event, verify_chain
class AuditTests(TestCase):
    def test_valid_legacy_hash_cannot_follow_v2_even_when_recomputed(self):
        import hashlib
        from django.utils import timezone
        from .services import event_body,_canonical
        first=append_event(actor=None,action="CREATE",entity_type="Test",entity_id="v2")
        body=event_body(actor=None,action="LEGACY",entity_type="Test",entity_id="downgrade",before=None,after=None,metadata={},previous_hash=first.event_hash,hash_version=1)
        legacy=AuditEvent.objects.create(action="LEGACY",entity_type="Test",entity_id="downgrade",metadata={},
            previous_hash=first.event_hash,event_hash=hashlib.sha256(_canonical(body).encode()).hexdigest(),hash_version=1,created_at=timezone.now())
        self.assertEqual(verify_chain(),(False,legacy.pk))

    def test_timestamp_tampering_is_detected(self):
        from datetime import timedelta
        event = append_event(actor=None, action="CREATE", entity_type="Test", entity_id="timestamp")
        self.assertEqual(event.hash_version, 2)
        with connection.cursor() as cursor:
            cursor.execute("UPDATE audit_auditevent SET created_at = %s WHERE id = %s", [event.created_at + timedelta(seconds=1), event.pk])
        self.assertEqual(verify_chain(), (False, event.pk))

    def test_legacy_hash_is_preserved_and_new_event_extends_it(self):
        import hashlib
        from django.utils import timezone
        from .services import event_body, _canonical
        body = event_body(actor=None, action="LEGACY", entity_type="Test", entity_id="legacy", before=None, after=None, metadata={}, previous_hash="")
        old_hash = hashlib.sha256(_canonical(body).encode()).hexdigest()
        AuditEvent.objects.create(action="LEGACY", entity_type="Test", entity_id="legacy", metadata={},
                                  previous_hash="", event_hash=old_hash, hash_version=1, created_at=timezone.now())
        event = append_event(actor=None, action="CREATE", entity_type="Test", entity_id="new")
        self.assertEqual(event.previous_hash, old_hash)
        self.assertEqual(verify_chain(), (True, None))
    def test_chain(self):
        user = get_user_model().objects.create_user("tester", password="safe-test-password")
        append_event(actor=user, action="CREATE", entity_type="Test", entity_id="1", after={"ok": True})
        append_event(actor=user, action="UPDATE", entity_type="Test", entity_id="1", before={"ok": True}, after={"ok": False})
        self.assertEqual(verify_chain(), (True, None))

    def test_raw_sql_tampering_is_detected(self):
        event = append_event(actor=None, action="CREATE", entity_type="Test", entity_id="1")
        table = connection.ops.quote_name(AuditEvent._meta.db_table)
        with connection.cursor() as cursor:
            cursor.execute(f"UPDATE {table} SET action = %s WHERE id = %s", ["FORGED", event.pk])
        self.assertEqual(verify_chain(), (False, event.pk))

    def test_orm_mutation_paths_are_denied(self):
        event = append_event(actor=None, action="CREATE", entity_type="Test", entity_id="1")
        event.action = "FORGED"
        operations = (
            lambda: event.save(), lambda: event.delete(),
            lambda: AuditEvent.objects.filter(pk=event.pk).update(action="FORGED"),
            lambda: AuditEvent.objects.all().delete(),
            lambda: AuditEvent.objects.bulk_update([event], ["action"]),
            lambda: AuditEvent.objects.bulk_create([AuditEvent(action="FORGED", event_hash="fake")]),
            lambda: AuditEvent.objects.update_or_create(pk=event.pk, defaults={"action": "FORGED"}),
        )
        for operation in operations:
            with self.subTest(operation=operation), self.assertRaises(PermissionDenied):
                operation()
        event.refresh_from_db()
        self.assertEqual(event.action, "CREATE")
        self.assertEqual(AuditEvent.objects.count(), 1)
        self.assertEqual(verify_chain(), (True, None))
