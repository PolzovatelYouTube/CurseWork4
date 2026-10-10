import csv
import hashlib
import io
import json
from datetime import datetime
from pathlib import Path
from openpyxl import load_workbook
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from apps.audit.services import append_event
from apps.quality.models import QualityIssue
from apps.quality.normalizers import normalize_record
from apps.quality.validators import valid_email, valid_inn, valid_kpp, valid_ogrn, valid_phone
from .models import DataSource, ImportBatch, SourceRecord

ALIASES = {"наименование": "name", "название": "name", "инн": "inn", "кпп": "kpp", "огрн": "ogrn", "адрес": "address", "телефон": "phone", "email": "email", "e-mail": "email", "банковские реквизиты": "bank_details", "статус": "status", "дата обновления": "source_updated_at", "source_id": "source_record_id", "id": "source_record_id"}

def checksum(upload):
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    return digest.hexdigest()

def _canonical_row(row):
    return {ALIASES.get(str(k).strip().lower(), str(k).strip().lower()): ("" if v is None else str(v).strip()) for k, v in row.items()}

def read_rows(file):
    suffix = Path(file.name).suffix.lower()
    if suffix == ".csv":
        content = file.read().decode("utf-8-sig")
        sample = content[:4096]
        dialect = csv.Sniffer().sniff(sample, delimiters=",;")
        yield from (_canonical_row(row) for row in csv.DictReader(io.StringIO(content), dialect=dialect))
    elif suffix == ".xlsx":
        if not file.read(1):
            raise ValueError("Файл XLSX пуст.")
        file.seek(0)
        workbook = load_workbook(file, read_only=True, data_only=True)
        try:
            rows = workbook.active.iter_rows(values_only=True)
            headers = [str(x or "").strip() for x in next(rows, ())]
            for values in rows:
                if all(value is None or str(value).strip() == "" for value in values):
                    continue
                yield _canonical_row(dict(zip(headers, values)))
        finally:
            workbook.close()
    elif suffix == ".json":
        payload = json.load(file)
        rows = payload.get("results", payload) if isinstance(payload, dict) else payload
        yield from (_canonical_row(row) for row in rows)

def validate(normalized):
    errors = []
    if not normalized["name"]: errors.append(("required_name", "name", "Наименование обязательно"))
    if not normalized["inn"]: errors.append(("required_inn", "inn", "ИНН обязателен"))
    elif not valid_inn(normalized["inn"]): errors.append(("invalid_inn", "inn", "Некорректная контрольная сумма ИНН"))
    if normalized["kpp"] and not valid_kpp(normalized["kpp"]): errors.append(("invalid_kpp", "kpp", "Некорректный формат КПП"))
    if normalized["ogrn"] and not valid_ogrn(normalized["ogrn"]): errors.append(("invalid_ogrn", "ogrn", "Некорректный ОГРН"))
    if normalized["email"] and not valid_email(normalized["email"]): errors.append(("invalid_email", "email", "Некорректный email"))
    if normalized["phone"] and not valid_phone(normalized["phone"]): errors.append(("invalid_phone", "phone", "Некорректный телефон"))
    return errors

def _date(value):
    if not value: return None
    try: return timezone.make_aware(datetime.fromisoformat(str(value).replace("Z", "+00:00"))) if datetime.fromisoformat(str(value).replace("Z", "+00:00")).tzinfo is None else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError: return None

def process_batch(batch_id):
    failure = None
    with transaction.atomic():
        batch = ImportBatch.objects.select_for_update().get(pk=batch_id)
        if batch.status == ImportBatch.Status.COMPLETED:
            return
        batch.status, batch.started_at = ImportBatch.Status.PROCESSING, timezone.now()
        batch.save(update_fields=["status", "started_at"])
        valid_count = invalid_count = 0
        try:
            with transaction.atomic():
                for row in read_rows(batch.file):
                    normalized = normalize_record(row)
                    errors = validate(normalized)
                    fingerprint = hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                    record = SourceRecord.objects.create(batch=batch, source=batch.source, source_record_id=row.get("source_record_id", ""), name=row.get("name", ""), inn=row.get("inn", ""), kpp=row.get("kpp", ""), ogrn=row.get("ogrn", ""), address=row.get("address", ""), phone=row.get("phone", ""), email=row.get("email", ""), bank_details={"raw": row.get("bank_details", "")} if row.get("bank_details") else {}, status=row.get("status", ""), source_updated_at=_date(row.get("source_updated_at")), normalized=normalized, raw_payload=row, fingerprint=fingerprint, is_valid=not errors, validation_errors=[message for _, _, message in errors])
                    QualityIssue.objects.bulk_create([QualityIssue(record=record, rule_code=code, field_name=field, severity=QualityIssue.Severity.ERROR, message=message) for code, field, message in errors])
                    if errors: invalid_count += 1
                    else: valid_count += 1
                batch.row_count, batch.valid_count, batch.invalid_count = valid_count + invalid_count, valid_count, invalid_count
                batch.error_message = ""
                batch.status, batch.finished_at = ImportBatch.Status.COMPLETED, timezone.now()
                batch.last_verified_at = batch.finished_at
                batch.save()
                DataSource.objects.filter(pk=batch.source_id).update(last_verified_at=batch.last_verified_at)
                append_event(actor=batch.uploaded_by, action="IMPORT_COMPLETED", entity_type="ImportBatch", entity_id=batch.id, after={"rows": batch.row_count, "valid": valid_count, "invalid": invalid_count, "sha256": batch.checksum_sha256})
                from apps.suppliers.services import find_merge_candidates
                find_merge_candidates(batch.id)
        except Exception as exc:
            batch.refresh_from_db()
            batch.status, batch.error_message, batch.finished_at = ImportBatch.Status.FAILED, str(exc)[:2000], timezone.now()
            batch.save(update_fields=["status", "error_message", "finished_at"])
            append_event(actor=batch.uploaded_by, action="IMPORT_FAILED", entity_type="ImportBatch", entity_id=batch.id, after={"error": batch.error_message})
            failure = exc
        finally:
            batch.file.close()
    if failure is not None:
        raise failure


def fetch_api_payload(url):
    import ipaddress
    import socket
    from urllib.parse import urlparse
    import requests
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Разрешены только корректные HTTP(S)-адреса.")
    addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    if not settings.ALLOW_PRIVATE_API_SOURCES and any(ipaddress.ip_address(address).is_private or ipaddress.ip_address(address).is_loopback or ipaddress.ip_address(address).is_link_local for address in addresses):
        raise ValueError("Частные и локальные адреса API запрещены.")
    response = requests.get(url, timeout=(3, 15), allow_redirects=False, headers={"Accept": "application/json"})
    response.raise_for_status()
    if len(response.content) > 25 * 1024 * 1024:
        raise ValueError("Ответ API превышает 25 МБ.")
    data = response.json()
    rows = data.get("results", data) if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("API должен вернуть JSON-массив или объект с массивом results.")
    return response.content, rows
