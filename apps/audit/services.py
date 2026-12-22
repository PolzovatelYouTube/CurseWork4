import hashlib
import json
from datetime import timezone as datetime_timezone
from django.db import connection, transaction
from django.utils import timezone
from .models import AuditEvent

def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))

def event_body(*, actor, action, entity_type, entity_id, before, after, metadata, previous_hash,
               hash_version=1, created_at=None):
    body = {"actor": actor, "action": action, "entity_type": entity_type, "entity_id": str(entity_id),
            "before": before, "after": after, "metadata": metadata, "previous_hash": previous_hash}
    if hash_version == 2:
        body.update(hash_version=2, created_at=created_at.astimezone(datetime_timezone.utc).isoformat(timespec="microseconds"))
    elif hash_version != 1:
        raise ValueError("Неизвестная версия хеша аудита.")
    return body

@transaction.atomic
def append_event(*, actor, action, entity_type, entity_id, before=None, after=None, metadata=None):
    if connection.vendor == "postgresql":
        # Lock even an empty chain; locking the previous row alone is insufficient.
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [70401620])
    previous = AuditEvent.objects.select_for_update().order_by("-id").first()
    previous_hash = previous.event_hash if previous else ""
    created_at = timezone.now()
    body = event_body(actor=getattr(actor, "pk", None), action=action, entity_type=entity_type, entity_id=entity_id,
                      before=before, after=after, metadata=metadata or {}, previous_hash=previous_hash,
                      hash_version=2, created_at=created_at)
    event_hash = hashlib.sha256(_canonical(body).encode()).hexdigest()
    return AuditEvent.objects.create(actor=actor, action=action, entity_type=entity_type, entity_id=str(entity_id), before=before, after=after, metadata=metadata or {}, previous_hash=previous_hash, event_hash=event_hash, hash_version=2, created_at=created_at)

def verify_chain():
    previous_hash = ""
    previous_version = 1
    for event in AuditEvent.objects.order_by("id"):
        if event.hash_version < previous_version:
            return False, event.id
        try:
            body = event_body(actor=event.actor_id, action=event.action, entity_type=event.entity_type, entity_id=event.entity_id,
                              before=event.before, after=event.after, metadata=event.metadata, previous_hash=previous_hash,
                              hash_version=event.hash_version, created_at=event.created_at)
        except ValueError:
            return False, event.id
        if event.previous_hash != previous_hash or hashlib.sha256(_canonical(body).encode()).hexdigest() != event.event_hash:
            return False, event.id
        previous_hash = event.event_hash
        previous_version = event.hash_version
    return True, None
