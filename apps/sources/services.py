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

def projected_row(row):
    """Keep overlong input in raw_payload/normalized, never truncate a requisite.

    The bounded display column stays empty and the row is marked invalid. This
    permits the remaining file to load on PostgreSQL, whose VARCHAR is strict.
    """
    projected, errors = row.copy(), []
    for field in SourceRecord._meta.fields:
        if field.name in row and field.max_length and len(row[field.name]) > field.max_length:
            projected[field.name] = ""
            errors.append(("field_length_exceeded", field.name,
                           f"Поле {field.name}: превышена длина {field.max_length}; исходное значение сохранено в raw_payload и normalized, поле представления не заполнено."))
    return projected, errors

def process_batch(batch_id):
    failure = None
    with transaction.atomic():
        batch = ImportBatch.objects.select_for_update().get(pk=batch_id)
        if batch.archived_at:
            return
        if batch.status == ImportBatch.Status.COMPLETED:
            return
        batch.status, batch.started_at = ImportBatch.Status.PROCESSING, timezone.now()
        batch.save(update_fields=["status", "started_at"])
        valid_count = invalid_count = 0
        try:
            with transaction.atomic():
                for row in read_rows(batch.file):
                    normalized = normalize_record(row)
                    projected, length_errors = projected_row(row)
                    errors = validate(normalized) + length_errors
                    fingerprint = hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                    record = SourceRecord.objects.create(batch=batch, source=batch.source, source_record_id=projected.get("source_record_id", ""), name=projected.get("name", ""), inn=projected.get("inn", ""), kpp=projected.get("kpp", ""), ogrn=projected.get("ogrn", ""), address=projected.get("address", ""), phone=projected.get("phone", ""), email=projected.get("email", ""), bank_details={"raw": row.get("bank_details", "")} if row.get("bank_details") else {}, status=projected.get("status", ""), source_updated_at=_date(row.get("source_updated_at")), normalized=normalized, raw_payload=row, fingerprint=fingerprint, is_valid=not errors, validation_errors=[message for _, _, message in errors])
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
    import http.client
    import ipaddress
    import socket
    from urllib.parse import urlsplit
    connection = None
    limit = 25 * 1024 * 1024
    try:
        try:
            parsed = urlsplit(url)
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except ValueError:
            raise ValueError("Некорректный адрес API.") from None
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.fragment or any(ord(char) <= 32 or ord(char) == 127 for char in url)):
            raise ValueError("Разрешены HTTP(S)-адреса без учётных данных и фрагмента.")
        addresses = sorted({item[4][0] for item in socket.getaddrinfo(
            parsed.hostname, port, type=socket.SOCK_STREAM)})
        if not addresses or (not settings.ALLOW_PRIVATE_API_SOURCES and any(
                not ipaddress.ip_address(address).is_global
                or ipaddress.ip_address(address).is_multicast for address in addresses)):
            raise ValueError("Непубличные адреса API запрещены.")
        # Keep the original hostname for Host, TLS SNI and certificate validation,
        # but connect only to a validated numeric address. No proxies or redirects.
        connection_class = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        connection = connection_class(parsed.hostname, port, timeout=3)

        def pinned_connect(address, timeout=3, source_address=None):
            return socket.create_connection((addresses[0], port), timeout, source_address)

        connection._create_connection = pinned_connect
        connection.connect()
        connection.sock.settimeout(15)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        connection.request("GET", path, headers={"Accept": "application/json"})
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise ValueError("API вернул недопустимый HTTP-статус.")
        content = response.read(limit + 1)
        if len(content) > limit:
            raise ValueError("Ответ API превышает 25 МБ.")
        data = json.loads(content)
    except (OSError, http.client.HTTPException, UnicodeError, RecursionError) as exc:
        # Do not expose endpoint URLs, query tokens or network exception details.
        raise ValueError("API недоступен или вернул некорректный ответ.") from exc
    finally:
        if connection is not None:
            connection.close()
    rows = data.get("results", data) if isinstance(data, dict) else data
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("API должен вернуть массив объектов или объект с массивом results.")
    return content, rows
