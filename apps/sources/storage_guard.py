from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import RLock
from django.conf import settings
from django.db import connection

_held = ContextVar("storage_guard", default=None)
_fallback_lock = RLock()
LOCK_KEY = 70401619


@contextmanager
def operation(*, exclusive=False):
    held = _held.get()
    if held:
        if exclusive and held != "exclusive":
            raise RuntimeError("Exclusive storage operation cannot upgrade a shared request lock")
        yield
        return
    token = _held.set("exclusive" if exclusive else "shared")
    try:
        if connection.vendor == "postgresql":
            name = "pg_advisory_lock" if exclusive else "pg_advisory_lock_shared"
            unlock = "pg_advisory_unlock" if exclusive else "pg_advisory_unlock_shared"
            with connection.cursor() as cursor:
                cursor.execute(f"SELECT {name}(%s)", [LOCK_KEY])
            try:
                yield
            finally:
                with connection.cursor() as cursor:
                    cursor.execute(f"SELECT {unlock}(%s)", [LOCK_KEY])
        else:
            # SQLite is for local development. Serialize processes as well as threads
            # on Linux; Windows fallback is process-local and not a production mode.
            with _fallback_lock:
                lock_file = None
                try:
                    import fcntl
                    root = Path(settings.BACKUP_ROOT)
                    root.mkdir(parents=True, exist_ok=True)
                    lock_file = (root / ".operation.lock").open("a+b")
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                except ImportError:
                    pass
                try:
                    yield
                finally:
                    if lock_file:
                        lock_file.close()
    finally:
        _held.reset(token)


def exclusive_operation():
    return operation(exclusive=True)


class StorageBarrierMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Status polling is read-only, including session middleware. PostgreSQL
        # rejects incidental session writes rather than changing the backup state.
        if request.method == "GET" and request.path == "/sources/storage/status/" and connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SHOW default_transaction_read_only")
                previous = cursor.fetchone()[0]
                cursor.execute("SET default_transaction_read_only = on")
            try:
                return self.get_response(request)
            finally:
                with connection.cursor() as cursor:
                    cursor.execute("SET default_transaction_read_only = " + ("on" if previous == "on" else "off"))
        exclusive = ((request.path.startswith("/sources/deletions/") and request.path.endswith("/execute/")) or
                     (request.path.startswith("/sources/storage/") and request.path.endswith("/recover/")))
        with operation(exclusive=exclusive):
            return self.get_response(request)
