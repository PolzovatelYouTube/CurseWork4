"""Logical PostgreSQL project backups. No shell programs, pickle or remote storage."""
import base64
from datetime import date, datetime, time
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import uuid
from cryptography.fernet import Fernet, InvalidToken
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError, PermissionDenied
from django.core.management import call_command
from django.db import connections, transaction
from django.utils import timezone
from apps.audit.services import append_event, _canonical, event_body
from apps.common.permissions import has_role
from .deletion import fingerprint_file
from .models import StorageJob
from .storage_guard import exclusive_operation

FORMAT = "masterdata-logical-v2"
LEGACY_FORMAT = "masterdata-logical-v1"
ENCRYPTED_HEADER = b"MDMENC1\n"


def backup_cipher():
    key = getattr(settings, "BACKUP_ENCRYPTION_KEY", "")
    try:
        return Fernet(key.encode("ascii") if isinstance(key, str) else key)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ValidationError("Укажите отдельный BACKUP_ENCRYPTION_KEY для шифрования резервных копий.") from exc


def encrypt_component(data):
    return ENCRYPTED_HEADER + backup_cipher().encrypt(data)


def read_component(path, *, require_encrypted=False):
    data = path.read_bytes()
    if data.startswith(ENCRYPTED_HEADER):
        try:
            return backup_cipher().decrypt(data[len(ENCRYPTED_HEADER):])
        except InvalidToken as exc:
            raise ValidationError("Компонент копии повреждён либо ключ шифрования не подходит.") from exc
    if require_encrypted:
        raise ValidationError("Ожидался зашифрованный компонент копии.")
    return data


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def pack(value):
    if value is None or type(value) in (str, int, bool):
        return ["plain", value]
    if isinstance(value, float):
        return ["float", value.hex()]
    if isinstance(value, Decimal):
        return ["decimal", str(value)]
    for kind, cls in (("datetime", datetime), ("date", date), ("time", time)):
        if isinstance(value, cls):
            return [kind, value.isoformat()]
    if isinstance(value, uuid.UUID):
        return ["uuid", str(value)]
    if isinstance(value, (bytes, bytearray, memoryview)):
        return ["bytes", base64.b64encode(bytes(value)).decode("ascii")]
    if isinstance(value, (list, tuple)):
        return ["list", [pack(v) for v in value]]
    if isinstance(value, dict) and all(isinstance(k, str) for k in value):
        return ["dict", {k: pack(v) for k, v in value.items()}]
    raise ValidationError("Неподдерживаемый тип данных в резервной копии.")


def unpack(value):
    kind, item = value
    if kind == "plain": return item
    if kind == "float": return float.fromhex(item)
    if kind == "decimal": return Decimal(item)
    if kind == "uuid": return uuid.UUID(item)
    if kind == "bytes": return base64.b64decode(item, validate=True)
    if kind == "datetime": return datetime.fromisoformat(item)
    if kind == "date": return date.fromisoformat(item)
    if kind == "time": return time.fromisoformat(item)
    if kind == "list": return [unpack(v) for v in item]
    if kind == "dict": return {k: unpack(v) for k, v in item.items()}
    raise ValidationError("Неподдерживаемое представление данных.")


def pack_database_value(value, type_code):
    # Django's PostgreSQL connection may return raw JSON text to SQL cursors.
    # Decode only JSON/JSONB columns; ordinary text must remain text.
    if type_code in (114, 3802) and isinstance(value, str):
        value = json.loads(value)
    return pack(value)


def code_version():
    root = Path(settings.BASE_DIR)
    files = [root / "manage.py", root / "requirements.txt"]
    files += sorted(path for folder in ("apps", "config") for path in (root / folder).rglob("*.py"))
    h = hashlib.sha256()
    for path in files:
        h.update(path.relative_to(root).as_posix().encode()); h.update(path.read_bytes())
    return h.hexdigest()


def require_postgres(conn):
    if conn.vendor != "postgresql":
        raise ValidationError("Полные копии и восстановление поддерживают PostgreSQL, а не SQLite.")
    conn.ensure_connection()
    if conn.pg_version // 10000 != 17:
        raise ValidationError("Для этого формата требуется PostgreSQL 17.")


def schema(conn):
    from django.db.migrations.loader import MigrationLoader
    from django.db.migrations.recorder import MigrationRecorder
    models = {m._meta.db_table: m for m in apps.get_models(include_auto_created=True) if m._meta.managed and not m._meta.proxy}
    models["django_migrations"] = MigrationRecorder.Migration
    expected = set(models)
    loader = MigrationLoader(conn)
    if not set(loader.graph.leaf_nodes()).issubset(loader.applied_migrations) or set(loader.applied_migrations)-set(loader.graph.nodes):
        raise ValidationError("Состояние миграций несовместимо с текущей версией проекта.")
    result = {}
    with conn.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('public', 'pg_catalog', 'information_schema') AND schemaname NOT LIKE 'pg_%'")
        if cursor.fetchone()[0]:
            raise ValidationError("Обнаружены таблицы вне поддержанной схемы public.")
        cursor.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public'")
        if cursor.fetchone()[0]: raise ValidationError("Пользовательские функции и расширения public не поддерживаются.")
        cursor.execute("SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND NOT t.tgisinternal")
        if cursor.fetchone()[0]: raise ValidationError("Пользовательские триггеры не поддерживаются.")
        cursor.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND (c.relkind IN ('v','m','f','p') OR c.relispartition OR c.relrowsecurity)")
        if cursor.fetchone()[0]: raise ValidationError("Представления, секционирование и RLS не поддерживаются.")
        actual = set(conn.introspection.table_names(cursor))
        if actual != expected:
            raise ValidationError("Состав таблиц отличается от модели проекта; копирование остановлено.")
        for table in sorted(actual):
            columns = conn.introspection.get_table_description(cursor, table)
            if {c.name for c in columns} != {f.column for f in models[table]._meta.local_concrete_fields}:
                raise ValidationError("Столбцы таблицы отличаются от текущей модели проекта.")
            constraints = conn.introspection.get_constraints(cursor, table)
            pk = next((v["columns"] for v in constraints.values() if v.get("primary_key")), [])
            if len(pk) != 1:
                raise ValidationError("Таблица без единственного устойчивого первичного ключа не поддерживается.")
            result[table] = {"columns": [[c.name, c.type_code, c.null_ok, str(c.default) if c.default is not None else None] for c in columns],
                             "pk": pk[0], "constraints": pack(constraints)}
    return result


def capture_database(alias="default"):
    conn = connections[alias]
    require_postgres(conn)
    with transaction.atomic(using=alias):
        with conn.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        layout = schema(conn)
        tables, sequences = {}, {}
        with conn.cursor() as cursor:
            for table, definition in layout.items():
                names = [c[0] for c in definition["columns"]]
                cursor.execute("SELECT " + ",".join(map(conn.ops.quote_name, names)) + " FROM " + conn.ops.quote_name(table) + " ORDER BY " + conn.ops.quote_name(definition["pk"]))
                pk_pos = names.index(definition["pk"])
                tables[table] = {canonical(pack(row[pk_pos])).decode():
                                [pack_database_value(value, column[1])
                                 for value, column in zip(row, definition["columns"])]
                                for row in cursor.fetchall()}
            cursor.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.relkind='S' AND n.nspname='public' ORDER BY c.relname")
            for (name,) in cursor.fetchall():
                cursor.execute("SELECT last_value, is_called FROM " + conn.ops.quote_name(name))
                sequences[name] = list(cursor.fetchone())
    return {"schema": layout, "tables": tables, "sequences": sequences}


def safe_relative(name):
    path = PurePosixPath(name)
    if not name or not path.parts or path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name or path.as_posix() != name:
        raise ValidationError("Небезопасный путь в копии.")
    return path


def capture_files():
    root = Path(settings.MEDIA_ROOT)
    if root.is_symlink(): raise ValidationError("Каталог файлов не может быть символической ссылкой.")
    result = {}
    if root.exists():
        for path in sorted(root.rglob("*")):
            if path.is_symlink(): raise ValidationError("Символические ссылки не поддерживаются.")
            if path.is_file():
                name = path.relative_to(root).as_posix(); safe_relative(name)
                size, checksum = fingerprint_file(path)
                result[name] = {"bytes": size, "sha256": checksum}
            elif not path.is_dir():
                raise ValidationError("Объект хранилища не является обычным файлом или каталогом.")
    # Missing referenced files are not a complete backup unless deletion is recorded.
    from .models import ImportBatch
    from apps.quality.models import FileAsset
    for model in (ImportBatch, FileAsset):
        for name in model.objects.filter(file_deleted_at__isnull=True).exclude(file="").values_list("file", flat=True):
            if name not in result: raise ValidationError("Учтённый файл отсутствует: полная согласованная копия невозможна.")
    return result


def diff_state(previous, current):
    changes = {}
    for table, rows in current["tables"].items():
        old = previous["tables"][table]
        changes[table] = {"upsert": {k: v for k, v in rows.items() if old.get(k) != v}, "delete": sorted(set(old)-set(rows))}
    return changes


def _directory(job):
    if Path(settings.BACKUP_ROOT).is_symlink():
        raise ValidationError("Каталог копий не может быть символической ссылкой.")
    root = Path(settings.BACKUP_ROOT).resolve()
    media = Path(settings.MEDIA_ROOT).resolve()
    if root == media or media in root.parents or root in media.parents:
        raise ValidationError("Каталоги копий и данных должны быть раздельными.")
    directory = root / str(job.pk)
    if directory.is_symlink():
        raise ValidationError("Каталог копии не может быть символической ссылкой.")
    return directory


def verify_chain(job):
    """Verify all components before exposing a materialized result to restore."""
    seen, chain = set(), []
    current = job
    while current:
        if current.pk in seen or current.operation not in ("full", "incremental") or current.state != "done":
            raise ValidationError("Цепочка копий неполна или содержит цикл.")
        seen.add(current.pk)
        directory = _directory(current)
        path = directory / "manifest.json"
        if path.is_symlink() or (directory / "db.json").is_symlink() or (directory / "files").is_symlink():
            raise ValidationError("Символические ссылки в копии не допускаются.")
        if fingerprint_file(path)[1] != current.manifest_sha256:
            raise ValidationError("Контрольная сумма манифеста не совпадает.")
        manifest = json.loads(read_component(path))
        encrypted = manifest["format"] == FORMAT
        if encrypted and not path.read_bytes().startswith(ENCRYPTED_HEADER):
            raise ValidationError("Манифест новой копии должен быть зашифрован.")
        if manifest["format"] not in (FORMAT, LEGACY_FORMAT) or manifest["job"] != str(current.pk) or manifest["code"] != code_version() or manifest["postgres_major"] != 17:
            raise ValidationError("Копия несовместима с версией проекта или PostgreSQL.")
        if manifest["operation"] != current.operation or manifest["parent"] != (str(current.parent_id) if current.parent_id else None):
            raise ValidationError("Порядок цепочки не совпадает с манифестом.")
        if current.parent_id and manifest["parent_hash"] != current.parent.manifest_sha256:
            raise ValidationError("Хеш родительской копии не совпадает.")
        if fingerprint_file(directory / "db.json")[1] != manifest["database_sha256"]:
            raise ValidationError("Контрольная сумма данных БД не совпадает.")
        payload = json.loads(read_component(directory / "db.json", require_encrypted=encrypted))
        for name, info in manifest["files_upsert"].items():
            safe_relative(name)
            checksum = info["sha256"]
            if len(checksum) != 64 or any(c not in "0123456789abcdef" for c in checksum):
                raise ValidationError("Некорректный SHA-256 компонента.")
            blob = directory / "files" / checksum
            if blob.is_symlink(): raise ValidationError("Файловый компонент является символической ссылкой.")
            plaintext = read_component(blob, require_encrypted=encrypted)
            if (len(plaintext), hashlib.sha256(plaintext).hexdigest()) != (info["bytes"], checksum):
                raise ValidationError("Повреждён файловый компонент копии.")
        for name in manifest["files_delete"]: safe_relative(name)
        chain.append((current, manifest, payload, directory))
        current = current.parent
    chain.reverse()
    if not chain or chain[0][0].operation != "full" or chain[0][0].parent_id:
        raise ValidationError("Нет базовой полной копии.")
    db, files, blobs = None, {}, {}
    for current, manifest, payload, directory in chain:
        if manifest.get("base") != str(chain[0][0].pk):
            raise ValidationError("Базовая копия цепочки не совпадает.")
        if current.operation == "full":
            if db is not None: raise ValidationError("Полная копия внутри цепочки.")
            db = payload
        else:
            if digest(db["schema"]) != manifest["schema_hash"] or payload["schema"] != db["schema"]:
                raise ValidationError("Изменение схемы требует полной копии.")
            for table, delta in payload["changes"].items():
                for pk in delta["delete"]:
                    if pk not in db["tables"][table]: raise ValidationError("Удаление отсутствующей строки в цепочке.")
                    del db["tables"][table][pk]
                db["tables"][table].update(delta["upsert"])
            db["sequences"] = payload["sequences"]
        for name in manifest["files_delete"]:
            if name not in files: raise ValidationError("Удаление отсутствующего файла в цепочке.")
            del files[name]; del blobs[name]
        for name, info in manifest["files_upsert"].items():
            files[name] = info; blobs[name] = directory / "files" / info["sha256"]
        if digest(db["schema"]) != manifest["schema_hash"] or digest({"db": db, "files": files}) != manifest["state_hash"]:
            raise ValidationError("Итоговое контрольное состояние не совпадает.")
    validate_audit(db)
    return db, files, blobs, chain[-1][1]


def validate_audit(db):
    table = "audit_auditevent"
    columns = [c[0] for c in db["schema"][table]["columns"]]
    rows = [dict(zip(columns, map(unpack, values))) for values in db["tables"][table].values()]
    previous = ""
    previous_version = 1
    rows.sort(key=lambda r: r["id"])
    for row in rows:
        version = row.get("hash_version",1)
        if version < previous_version:
            raise ValidationError("Версия хеша аудита понижена внутри цепочки.")
        try:
            body = event_body(actor=row["actor_id"], action=row["action"], entity_type=row["entity_type"], entity_id=row["entity_id"],
                              before=row["before"], after=row["after"], metadata=row["metadata"], previous_hash=previous,
                              hash_version=row.get("hash_version", 1), created_at=row.get("created_at"))
        except ValueError as exc:
            raise ValidationError("Неизвестная версия хеша аудита.") from exc
        if row["previous_hash"] != previous or row["event_hash"] != hashlib.sha256(_canonical(body).encode()).hexdigest():
            raise ValidationError("Историческая цепочка аудита повреждена.")
        previous = row["event_hash"]
        previous_version = version
    return {"last_id": rows[-1]["id"] if rows else None, "last_hash": previous}


def build_backup(job):
    backup_cipher()  # Fail before collecting data if the deployment has no key.
    previous_db, previous_files = None, {}
    parent_manifest = None
    if job.operation == "incremental":
        previous_db, previous_files, _, parent_manifest = verify_chain(job.parent)
    db, files = capture_database(), capture_files()
    if previous_db is not None and db["schema"] != previous_db["schema"]:
        raise ValidationError("Схема изменилась: начните новую полную цепочку.")
    audit = validate_audit(db)
    payload = db if previous_db is None else {"schema": db["schema"], "sequences": db["sequences"], "changes": diff_state(previous_db, db)}
    changed = {k: v for k, v in files.items() if previous_files.get(k) != v}
    directory = _directory(job)
    directory.parent.mkdir(parents=True, exist_ok=True)
    if directory.exists(): raise ValidationError("Каталог копии уже существует; перезапись запрещена.")
    temporary = Path(tempfile.mkdtemp(prefix=".partial-", dir=directory.parent))
    (temporary / "files").mkdir()
    (temporary / "db.json").write_bytes(encrypt_component(canonical(payload)))
    for name, info in changed.items():
        blob = temporary / "files" / info["sha256"]
        original = (Path(settings.MEDIA_ROOT) / name).read_bytes()
        if (len(original), hashlib.sha256(original).hexdigest()) != (info["bytes"], info["sha256"]):
            raise ValidationError("Файл изменился во время копирования.")
        if not blob.exists(): blob.write_bytes(encrypt_component(original))
    manifest = {"format": FORMAT, "job": str(job.pk), "operation": job.operation, "parent": str(job.parent_id) if job.parent_id else None,
                "base": parent_manifest["base"] if parent_manifest else str(job.pk),
                "parent_hash": job.parent.manifest_sha256 if job.parent_id else None, "code": code_version(), "postgres_major": 17,
                "schema_hash": digest(db["schema"]), "state_hash": digest({"db": db, "files": files}),
                "database_sha256": fingerprint_file(temporary / "db.json")[1], "files_upsert": changed,
                "files_delete": sorted(set(previous_files)-set(files)), "audit_boundary": audit, "measured_at": timezone.now().isoformat(),
                "rows": {k: len(v) for k, v in db["tables"].items()}, "file_count": len(files), "file_bytes": sum(v["bytes"] for v in files.values())}
    (temporary / "manifest.json").write_bytes(encrypt_component(canonical(manifest)))
    temporary.rename(directory)
    return fingerprint_file(directory / "manifest.json")[1], {k: manifest[k] for k in ("rows", "file_count", "file_bytes", "audit_boundary", "state_hash")}


def restore_backup(job):
    db, files, blobs, manifest = verify_chain(job.parent)
    if "restore" not in settings.DATABASES: raise ValidationError("Отдельная БД восстановления не настроена.")
    source, target = connections["default"], connections["restore"]
    require_postgres(source); require_postgres(target)
    with source.cursor() as cursor:
        cursor.execute("SELECT current_database(), inet_server_addr()::text, inet_server_port()")
        working = cursor.fetchone()
    with target.cursor() as cursor:
        cursor.execute("SELECT current_database(), inet_server_addr()::text, inet_server_port()")
        destination = cursor.fetchone()
        if destination == working or target.settings_dict["NAME"] == source.settings_dict["NAME"]:
            raise ValidationError("Рабочую БД нельзя использовать для восстановления.")
        if target.introspection.table_names(cursor): raise ValidationError("Целевая БД должна быть пустой.")
    if Path(settings.RESTORE_MEDIA_ROOT).is_symlink(): raise ValidationError("Символическая ссылка в цели восстановления.")
    root = Path(settings.RESTORE_MEDIA_ROOT).resolve()
    media = Path(settings.MEDIA_ROOT).resolve()
    if root == media or root in media.parents or media in root.parents:
        raise ValidationError("Каталог восстановления пересекается с рабочими файлами.")
    directory = root / str(job.pk)
    if directory.exists(): raise ValidationError("Каталог цели должен быть новым и пустым.")
    root.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".restore-", dir=root))
    for name, info in files.items():
        safe_relative(name)
        path = temporary / name
        path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(read_component(blobs[name]))
        if fingerprint_file(path) != (info["bytes"], info["sha256"]): raise ValidationError("Файл восстановления повреждён.")
    call_command("migrate", database="restore", interactive=False, verbosity=0, stdout=io.StringIO())
    if schema(target) != db["schema"]: raise ValidationError("Созданная схема несовместима с копией.")
    from psycopg.types.json import Json, Jsonb
    with transaction.atomic(using="restore"):
        with target.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")
            cursor.execute("TRUNCATE " + ",".join(map(target.ops.quote_name, sorted(db["tables"]))) + " RESTART IDENTITY")
            for table, rows in db["tables"].items():
                columns = db["schema"][table]["columns"]
                sql = "INSERT INTO " + target.ops.quote_name(table) + " (" + ",".join(target.ops.quote_name(c[0]) for c in columns) + ") VALUES (" + ",".join(["%s"] * len(columns)) + ")"
                values = []
                for row in rows.values():
                    decoded = [unpack(v) for v in row]
                    decoded = [Jsonb(v) if c[1] == 3802 and v is not None else Json(v) if c[1] == 114 and v is not None else v for c, v in zip(columns, decoded)]
                    values.append(decoded)
                if values: cursor.executemany(sql, values)
            for sequence, (last_value, called) in db["sequences"].items():
                cursor.execute("SELECT setval(%s::regclass, %s, %s)", [target.ops.quote_name(sequence), last_value, called])
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    actual = capture_database("restore")
    if actual != db: raise ValidationError("Содержимое восстановленной БД не совпадает с контрольным состоянием.")
    validate_audit(actual)
    temporary.rename(directory)
    return {"state_hash": manifest["state_hash"], "database_equal": True, "files_equal": True, "audit_equal": True,
            "rows": {k: len(v) for k, v in actual["tables"].items()}, "files": len(files), "media_directory": str(directory),
            "restored_backup": str(job.parent_id), "audit_boundary": manifest["audit_boundary"]}


def run_storage_job(job_id):
    with exclusive_operation():
        with transaction.atomic():
            job = StorageJob.objects.select_for_update().get(pk=job_id)
            if job.state == "done": return job.report
            if job.state != "queued": raise ValidationError("Операция уже запускалась; создайте новую после устранения причины.")
            job.state, job.started_at = "running", timezone.now()
            job.save(update_fields=["state", "started_at", "updated_at"])
        try:
            if not job.requested_by.is_active or not has_role(job.requested_by, "Администратор"): raise PermissionDenied
            if job.operation not in ("full", "incremental", "restore") or (job.operation == "full" and job.parent_id):
                raise ValidationError("Недопустимый вид операции или родитель полной копии.")
            if job.operation != "full" and (not job.parent_id or job.parent.operation not in ("full", "incremental") or job.parent.state != "done"):
                raise ValidationError("Требуется успешная родительская копия.")
            if job.operation == "restore":
                report = restore_backup(job); checksum = ""
            else:
                checksum, report = build_backup(job)
            with transaction.atomic():
                job.state, job.finished_at, job.manifest_sha256, job.report = "done", timezone.now(), checksum, report
                job.save(update_fields=["state", "finished_at", "manifest_sha256", "report", "updated_at"])
                append_event(actor=job.requested_by, action="RESTORE_COMPLETED" if job.operation == "restore" else "BACKUP_COMPLETED",
                             entity_type="StorageJob", entity_id=job.pk, after=report)
            return report
        except Exception as exc:
            with transaction.atomic():
                job.state, job.finished_at = "failed", timezone.now()
                job.error_message = " ".join(exc.messages)[:500] if isinstance(exc, ValidationError) else "Операция не завершена. Проверьте доступность отдельного окружения, права и целостность копии."
                job.save(update_fields=["state", "finished_at", "error_message", "updated_at"])
                append_event(actor=job.requested_by, action="STORAGE_JOB_FAILED", entity_type="StorageJob", entity_id=job.pk, after={"error": job.error_message})
            raise
