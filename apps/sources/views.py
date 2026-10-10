import hashlib
import json
from django.contrib import messages
from django.core.files.base import ContentFile
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import FileResponse, Http404
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.shortcuts import get_object_or_404, redirect, render
from apps.audit.services import append_event
from apps.common.permissions import role_required, ROLES, visible_imports, visible_sources, can_manage_data, has_role
from apps.common.catalog import CatalogFilter, filter_metadata, page_context
from .forms import UploadForm, DataSourceForm, BatchMetadataForm
from .metadata import save_source
from .models import DataSource, ImportBatch
from .services import checksum, fetch_api_payload
from .tasks import enqueue_import

def _can_manage_source(user, source):
    return user.is_superuser or source.owner_id == user.pk or user.groups.filter(name__in=("Data Steward", "Администратор")).exists()

def _queue_message(request, batch, retry=False):
    if enqueue_import(batch.pk, request.user, retry=retry):
        messages.success(request, "Импорт поставлен в очередь.")
    else:
        messages.error(request, "Не удалось отправить импорт. Проверьте статус партии и повторите отправку позже.")

@role_required(*ROLES)
def import_list(request):
    imports = visible_imports(request.user, ImportBatch.objects.select_related("source__owner", "uploaded_by"))
    archived = request.GET.get("archive") == "1"
    imports = imports.filter(archived_at__isnull=not archived)
    sorts = {"date": ("-created_at", "Новые сначала"), "name": ("original_name", "Название"), "size": ("size_bytes", "Объём ↑"), "-size": ("-size_bytes", "Объём ↓"), "access": ("-last_accessed_at", "Последнее обращение"), "status": ("status", "Статус")}
    form = CatalogFilter(request.GET, sorts=sorts)
    ordering = "-created_at"
    if form.is_valid():
        data = form.cleaned_data
        if data["q"]:
            imports = imports.filter(Q(original_name__icontains=data["q"]) | Q(source__name__icontains=data["q"]) | Q(checksum_sha256__icontains=data["q"]) | Q(records__name__icontains=data["q"]) | Q(records__inn__icontains=data["q"]) | Q(source__owner__username__icontains=data["q"])).distinct()
        if data["kind"]:
            imports = imports.filter(source__kind=data["kind"])
        imports = filter_metadata(imports, data, "size_bytes", "last_accessed_at")
        ordering = sorts.get(data["sort"], (ordering, ""))[0]
    context = page_context(request, imports.order_by(ordering, "pk"), form)
    context["archived"] = archived
    manager = can_manage_data(request.user)
    uploader = has_role(request.user, "Владелец данных", "Data Steward", "Администратор")
    for batch in context["page"]:
        batch.can_retry = not batch.archived_at and uploader and (manager or batch.source.owner_id == request.user.pk)
    return render(request, "sources/import_list.html", context)

@role_required("Владелец данных", "Data Steward", "Администратор")
def upload(request):
    form = UploadForm(request.POST or None, request.FILES or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        source, file = form.cleaned_data["source"], form.cleaned_data["file"]
        if not _can_manage_source(request.user, source):
            form.add_error("source", "Можно загружать только в собственный источник.")
        else:
            digest = checksum(file)
            try:
                with transaction.atomic():
                    batch = ImportBatch.objects.create(source=source, uploaded_by=request.user, original_name=file.name, file=file, checksum_sha256=digest, size_bytes=file.size)
            except IntegrityError:
                form.add_error("file", "Эта выгрузка уже была импортирована: SHA-256 совпадает.")
            else:
                append_event(actor=request.user, action="IMPORT_CREATED", entity_type="ImportBatch", entity_id=batch.id, after={"source": source.code, "name": file.name, "sha256": digest, "bytes": file.size})
                _queue_message(request, batch)
                return redirect("import_list")
    return render(request, "sources/upload.html", {"form": form})

@role_required("Владелец данных", "Data Steward", "Администратор")
def import_api(request, source_id):
    source = get_object_or_404(DataSource, pk=source_id, kind=DataSource.Kind.API, active=True)
    if not _can_manage_source(request.user, source):
        raise PermissionDenied("Можно импортировать только собственный источник.")
    if request.method != "POST": return redirect("import_list")
    try:
        content, rows = fetch_api_payload(source.endpoint_url)
        # Inventory and deletion verify the stored file, not the API wrapper/encoding.
        content = json.dumps(rows, ensure_ascii=False).encode()
        digest = hashlib.sha256(content).hexdigest()
        batch = ImportBatch(source=source, uploaded_by=request.user, original_name=f"{source.code}.json", checksum_sha256=digest, size_bytes=len(content))
        batch.file.save(f"{source.code}.json", ContentFile(content), save=False)
        with transaction.atomic():
            batch.save()
        _queue_message(request, batch)
    except (ValueError, IntegrityError, OSError) as exc:
        messages.error(request, f"Не удалось импортировать API: {exc}")
    return redirect("import_list")

@role_required("Владелец данных", "Data Steward", "Администратор")
def retry_import(request, batch_id):
    batch = get_object_or_404(ImportBatch.objects.select_related("source"), pk=batch_id)
    if not _can_manage_source(request.user, batch.source):
        raise PermissionDenied("Можно повторять только собственный импорт.")
    if request.method == "POST":
        if batch.archived_at or batch.status != ImportBatch.Status.FAILED or not batch.source.active:
            messages.error(request, "Повтор доступен только для неудачного импорта активного источника.")
        else:
            _queue_message(request, batch, retry=True)
    return redirect("import_list")

@role_required(*ROLES)
def source_list(request):
    sources = visible_sources(request.user, DataSource.objects.select_related("owner")).order_by("name", "pk")
    from django.core.paginator import Paginator
    page = Paginator(sources, 30).get_page(request.GET.get("page"))
    manager = can_manage_data(request.user)
    owner = has_role(request.user, "Владелец данных")
    for source in page:
        source.can_edit = manager or (owner and source.owner_id == request.user.pk)
    return render(request, "sources/list.html", {"page": page})

@role_required("Владелец данных", "Data Steward", "Администратор")
def source_edit(request, source_id=None):
    source = get_object_or_404(visible_sources(request.user, DataSource.objects.all()), pk=source_id) if source_id else None
    if source and not _can_manage_source(request.user, source):
        raise PermissionDenied
    form = DataSourceForm(request.POST if request.method == "POST" else None, instance=source, user=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            save_source(form, request.user)
            return redirect("source_list")
        except ValidationError as exc:
            form.add_error(None, " ".join(exc.messages))
        except IntegrityError:
            form.add_error(None, "Название или код источника уже заняты.")
    return render(request, "common/edit.html", {"form": form, "heading": "Источник данных"})

def _record_access(batch, user, action):
    with transaction.atomic():
        now = timezone.now()
        ImportBatch.objects.filter(pk=batch.pk).update(last_accessed_at=now)
        DataSource.objects.filter(pk=batch.source_id).update(last_accessed_at=now)
        append_event(actor=user, action=action, entity_type="ImportBatch", entity_id=batch.pk)
    batch.last_accessed_at = now

@role_required(*ROLES)
def batch_detail(request, batch_id):
    batch = get_object_or_404(visible_imports(request.user, ImportBatch.objects.select_related("source__owner", "uploaded_by")), pk=batch_id)
    can_edit = has_role(request.user, "Владелец данных", "Data Steward", "Администратор") and _can_manage_source(request.user, batch.source)
    can_edit = can_edit and not batch.archived_at
    if request.method == "POST" and not can_edit:
        raise PermissionDenied
    form = BatchMetadataForm(request.POST if request.method == "POST" else None, instance=batch)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            current = ImportBatch.objects.select_for_update().get(pk=batch.pk)
            if current.archived_at:
                raise PermissionDenied("Архивный набор доступен только для чтения.")
            fields = ("source_created_at", "source_modified_at")
            before = {field: getattr(current, field).isoformat() if getattr(current, field) else None for field in fields}
            for field in fields:
                setattr(current, field, form.cleaned_data[field])
            current.save(update_fields=[*fields, "updated_at"])
            after = {field: getattr(current, field).isoformat() if getattr(current, field) else None for field in fields}
            append_event(actor=request.user, action="IMPORT_METADATA_UPDATED", entity_type="ImportBatch", entity_id=current.pk, before=before, after=after)
        return redirect("batch_detail", batch_id=batch.pk)
    if request.method == "GET":
        _record_access(batch, request.user, "IMPORT_VIEWED")
    from .lifecycle import retention_preview
    batch.retention_preview = retention_preview(batch, batch.source, timezone.now())
    from django.core.paginator import Paginator
    page = Paginator(batch.records.order_by("pk"), 30).get_page(request.GET.get("page"))
    return render(request, "sources/detail.html", {"batch": batch, "page": page, "form": form, "can_edit": can_edit,
        "can_restore": can_manage_data(request.user), "archive_actions": batch.archive_actions.order_by("-checked_at"),
        "can_request_delete": has_role(request.user, "Владелец данных", "Data Steward", "Администратор")})


@role_required(*ROLES)
def retention_rules(request):
    from .models import RetentionRule
    return render(request, "sources/retention_rules.html", {"rules": RetentionRule.objects.order_by("category", "-version"),
                                                          "can_manage": can_manage_data(request.user)})


@role_required("Data Steward", "Администратор")
def retention_rule_create(request):
    from .forms import RetentionRuleForm
    from .lifecycle import create_rule
    form = RetentionRuleForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            create_rule(form, request.user)
        except (ValidationError, IntegrityError) as exc:
            form.add_error(None, " ".join(exc.messages) if isinstance(exc, ValidationError) else "Версия уже создана. Обновите форму и повторите.")
        else:
            return redirect("retention_rules")
    return render(request, "common/edit.html", {"form": form, "heading": "Новая версия правила хранения"})


@role_required("Data Steward", "Администратор")
@require_POST
def archive_check(request):
    from kombu.exceptions import OperationalError
    from .tasks import archive_expired
    try:
        archive_expired.delay()
    except (OperationalError, OSError):
        append_event(actor=request.user, action="ARCHIVE_QUEUE_FAILED", entity_type="RetentionRule", entity_id="all")
        messages.error(request, "Очередь недоступна. Повторите проверку сроков позже.")
    else:
        append_event(actor=request.user, action="ARCHIVE_CHECK_REQUESTED", entity_type="RetentionRule", entity_id="all")
        messages.success(request, "Проверка сроков отправлена. Результаты появятся в архивном каталоге и аудите.")
    return redirect("retention_rules")


@role_required("Data Steward", "Администратор")
@require_POST
def archive_restore(request, object_id, kind):
    from apps.quality.models import FileAsset
    from .lifecycle import restore_archive
    get_object_or_404(FileAsset if kind == "asset" else ImportBatch, pk=object_id)
    try:
        restore_archive(object_id, request.user, asset=kind == "asset")
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, "Объект возвращён в активный каталог. При следующей проверке срока он может быть архивирован снова.")
    return redirect("archive_copies" if kind == "asset" else "import_list")


@role_required(*ROLES)
def archive_copies(request):
    from django.core.paginator import Paginator
    from apps.quality.models import FileAsset
    batches = visible_imports(request.user, ImportBatch.objects.all())
    copies = FileAsset.objects.filter(batch__in=batches).select_related("batch__source").prefetch_related("archive_actions").order_by("-pk")
    page = Paginator(copies, 30).get_page(request.GET.get("page"))
    from .lifecycle import retention_preview
    now = timezone.now()
    for item in page:
        item.retention_preview = retention_preview(item, item.batch.source, now, asset=True)
    return render(request, "sources/archive_copies.html", {"page": page,
                                                          "can_restore": can_manage_data(request.user),
        "can_request_delete": has_role(request.user, "Владелец данных", "Data Steward", "Администратор")})

@role_required(*ROLES)
def batch_download(request, batch_id):
    batch = get_object_or_404(visible_imports(request.user, ImportBatch.objects.select_related("source")), pk=batch_id)
    if not batch.file or batch.file_deleted_at:
        raise Http404("Файл отсутствует.")
    try:
        file = batch.file.open("rb")
    except OSError:
        raise Http404("Файл недоступен.")
    try:
        _record_access(batch, request.user, "IMPORT_DOWNLOADED")
    except Exception:
        file.close()
        raise
    return FileResponse(file, as_attachment=True, filename=batch.original_name)

@role_required("Администратор")
def user_roles(request):
    from django import forms
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    class RoleForm(forms.Form):
        user = forms.ModelChoiceField(queryset=get_user_model().objects.order_by("username"), label="Пользователь")
        roles = forms.MultipleChoiceField(choices=[(role, role) for role in ROLES], required=False, label="Роли")
    form = RoleForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            user = get_user_model().objects.select_for_update().get(pk=form.cleaned_data["user"].pk)
            before = list(user.groups.filter(name__in=ROLES).values_list("name", flat=True))
            user.groups.remove(*user.groups.filter(name__in=ROLES))
            for name in form.cleaned_data["roles"]:
                user.groups.add(Group.objects.get_or_create(name=name)[0])
            append_event(actor=request.user, action="USER_ROLES_UPDATED", entity_type="User", entity_id=user.pk, before={"roles": before}, after={"roles": form.cleaned_data["roles"]})
        messages.success(request, "Роли сохранены.")
        return redirect("user_roles")
    return render(request, "common/edit.html", {"form": form, "heading": "Роли пользователей"})
