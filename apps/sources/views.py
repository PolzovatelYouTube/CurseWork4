import hashlib
import json
from django.contrib import messages
from django.core.files.base import ContentFile
from django.db import IntegrityError
from django.shortcuts import redirect, render
from apps.audit.services import append_event
from apps.common.permissions import role_required
from .forms import UploadForm
from .models import DataSource, ImportBatch
from .services import checksum, fetch_api_payload
from .tasks import process_import

@role_required("Владелец данных", "Data Steward", "Администратор")
def import_list(request):
    imports = ImportBatch.objects.select_related("source", "uploaded_by")
    if request.user.groups.filter(name="Владелец данных").exists() and not request.user.is_superuser:
        imports = imports.filter(source__owner=request.user)
    return render(request, "sources/import_list.html", {"imports": imports[:100]})

@role_required("Владелец данных", "Data Steward", "Администратор")
def upload(request):
    form = UploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        source, file = form.cleaned_data["source"], form.cleaned_data["file"]
        if request.user.groups.filter(name="Владелец данных").exists() and source.owner_id != request.user.id and not request.user.is_superuser:
            form.add_error("source", "Можно загружать только в собственный источник.")
        else:
            digest = checksum(file)
            try:
                batch = ImportBatch.objects.create(source=source, uploaded_by=request.user, original_name=file.name, file=file, checksum_sha256=digest, size_bytes=file.size)
            except IntegrityError:
                form.add_error("file", "Эта выгрузка уже была импортирована: SHA-256 совпадает.")
            else:
                append_event(actor=request.user, action="IMPORT_CREATED", entity_type="ImportBatch", entity_id=batch.id, after={"source": source.code, "name": file.name, "sha256": digest, "bytes": file.size})
                process_import.delay(batch.id)
                messages.success(request, "Импорт поставлен в очередь.")
                return redirect("import_list")
    return render(request, "sources/upload.html", {"form": form})

@role_required("Владелец данных", "Data Steward", "Администратор")
def import_api(request, source_id):
    source = DataSource.objects.get(pk=source_id, kind=DataSource.Kind.API, active=True)
    if request.method != "POST": return redirect("import_list")
    try:
        content, rows = fetch_api_payload(source.endpoint_url)
        digest = hashlib.sha256(content).hexdigest()
        batch = ImportBatch(source=source, uploaded_by=request.user, original_name=f"{source.code}.json", checksum_sha256=digest, size_bytes=len(content))
        batch.file.save(f"{source.code}.json", ContentFile(json.dumps(rows, ensure_ascii=False).encode()), save=False)
        batch.save()
        process_import.delay(batch.id)
        messages.success(request, "API-импорт поставлен в очередь.")
    except (ValueError, IntegrityError, OSError) as exc:
        messages.error(request, f"Не удалось импортировать API: {exc}")
    return redirect("import_list")
