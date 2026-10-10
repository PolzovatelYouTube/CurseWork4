import hashlib
import json
from django.db import connection, transaction
from .models import AuditEvent

def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))

@transaction.atomic
def append_event(*, actor, action, entity_type, entity_id, before=None, after=None, metadata=None):
    if connection.vendor == "postgresql":
        # Lock even an empty chain; locking the previous row alone is insufficient.
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [70401620])
    previous = AuditEvent.objects.select_for_update().order_by("-id").first()
    previous_hash = previous.event_hash if previous else ""
    body = {"actor": getattr(actor, "pk", None), "action": action, "entity_type": entity_type, "entity_id": str(entity_id), "before": before, "after": after, "metadata": metadata or {}, "previous_hash": previous_hash}
    event_hash = hashlib.sha256(_canonical(body).encode()).hexdigest()
    return AuditEvent.objects.create(actor=actor, action=action, entity_type=entity_type, entity_id=str(entity_id), before=before, after=after, metadata=metadata or {}, previous_hash=previous_hash, event_hash=event_hash)

def verify_chain():
    previous_hash = ""
    for event in AuditEvent.objects.order_by("id"):
        body = {"actor": event.actor_id, "action": event.action, "entity_type": event.entity_type, "entity_id": event.entity_id, "before": event.before, "after": event.after, "metadata": event.metadata, "previous_hash": previous_hash}
        if event.previous_hash != previous_hash or hashlib.sha256(_canonical(body).encode()).hexdigest() != event.event_hash:
            return False, event.id
        previous_hash = event.event_hash
    return True, None
