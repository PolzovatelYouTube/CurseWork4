from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from django.db import connection, close_old_connections, connections
from django.test import TransactionTestCase
from .models import AuditEvent
from .services import append_event, verify_chain


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL transaction locks")
class AuditConcurrencyTests(TransactionTestCase):
    def test_two_writers_starting_with_an_empty_chain(self):
        barrier = Barrier(2)

        def write(index):
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '10s'")
                barrier.wait(timeout=10)
                return append_event(actor=None, action="CREATE", entity_type="Synthetic", entity_id=index).pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(write, index) for index in range(2)]
            ids = [future.result(timeout=20) for future in futures]
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(AuditEvent.objects.count(), 2)
        self.assertEqual(verify_chain(), (True, None))
