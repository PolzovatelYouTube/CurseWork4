import csv
import io
from django.contrib import messages
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import render, redirect
from django.views.decorators.http import require_POST
from django.utils import timezone
from apps.audit.services import append_event
from apps.sources.models import ImportBatch
from apps.common.permissions import role_required, ROLES, can_view_all, can_manage_data, visible_imports
from .models import EcologySnapshot, MetricConfiguration, FileAsset
from .forms import ConfigurationForm, FileAssetForm
from .services import calculate_snapshot, get_configuration, index_components, METHOD


def snapshots_for(user, limit=30):
    rows = EcologySnapshot.objects.filter(owner=None if can_view_all(user) else user, methodology_version=METHOD).order_by("-created_at", "-pk")
    if can_view_all(user):
        return list(rows[:limit]) if limit else list(rows)
    allowed = set(visible_imports(user, ImportBatch.objects.all()).values_list("pk", flat=True))
    # Ownership can change after a snapshot: do not disclose the previous owner's rows.
    result = [row for row in rows if set(row.metrics.get("batch_ids", [])).issubset(allowed)]
    return result[:limit] if limit else result


@role_required(*ROLES)
def dashboard(request):
    history = snapshots_for(request.user)
    snapshot = history[0] if history else None
    reference_view = snapshot.metrics.get("reference_view") if snapshot else None
    reference_unavailable_reason = None
    reference_coverage_percent = None
    if reference_view:
        coverage = reference_view["coverage"]
        if coverage["source_row_ratio"] is not None:
            reference_coverage_percent = 100 * coverage["source_row_ratio"]
        if not coverage["source_rows"]:
            reference_unavailable_reason = "В области снимка нет исходных записей."
        elif not coverage["complete_closed_domain"]:
            reasons = []
            if coverage["unlinked_rows"]:
                reasons.append("Не все исходные строки связаны с действующими эталонами.")
            if coverage["external_source_rows"]:
                reasons.append("Эталоны также связаны со строками за границей этой области.")
            reference_unavailable_reason = " ".join(reasons)
    comparisons = []
    if snapshot:
        for config in MetricConfiguration.objects.order_by("-pk")[:20]:
            if (config.stale_days != snapshot.configuration_values["stale_days"] or
                    config.unused_days != snapshot.configuration_values["unused_days"]):
                continue
            _, _, index = index_components(snapshot.total_records, snapshot.total_bytes, snapshot.metrics["record_counts"], config)
            comparisons.append({"name": str(config), "index": index})
    chart = {"contributions": [snapshot.metrics["contributions"][key] for key in ("volume", "redundancy", "relevance", "quality")] if snapshot else [],
             "history": [{"date": row.metrics["measured_at"], "index": row.ecology_index, "bytes": row.total_bytes,
                          "configuration": row.configuration_values.get("version")} for row in reversed(history)],
             "distribution": snapshot.metrics["distributions"]["kind"] if snapshot else {}}
    return render(request, "dashboard/index.html", {"snapshot": snapshot, "chart": chart,
        "reference_view": reference_view, "reference_unavailable_reason": reference_unavailable_reason,
        "reference_coverage_percent": reference_coverage_percent,
        "comparisons": comparisons, "can_refresh": can_manage_data(request.user) or request.user.groups.filter(name="Владелец данных").exists(),
        "can_configure": can_manage_data(request.user)})


@role_required("Владелец данных", "Data Steward", "Администратор")
@require_POST
def refresh_snapshot(request):
    owner = None if can_manage_data(request.user) else request.user
    with transaction.atomic():
        snapshot = calculate_snapshot(owner=owner)
        append_event(actor=request.user, action="METRICS_CALCULATED", entity_type="EcologySnapshot", entity_id=snapshot.pk,
                     after={"method": snapshot.methodology_version, "scope_owner": snapshot.owner_id, "index": snapshot.ecology_index})
    return redirect("dashboard")


@role_required("Data Steward", "Администратор")
def configuration_create(request):
    current = get_configuration()
    initial = {field: getattr(current, field) for field in ConfigurationForm.Meta.fields}
    initial.update({key + "_weight": value for group in (current.weights, current.quality_weights) for key, value in group.items()})
    form = ConfigurationForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            config = form.save(commit=False)
            config.created_by = request.user
            config.save()
            from .services import configuration_values
            append_event(actor=request.user, action="METRIC_CONFIGURATION_CREATED", entity_type="MetricConfiguration",
                         entity_id=config.pk, after=configuration_values(config))
        messages.success(request, "Создана неизменяемая версия. Старые снимки не пересчитаны.")
        return redirect("dashboard")
    return render(request, "quality/form.html", {"form": form, "title": "Новая версия методики и коэффициентов"})


@role_required("Data Steward", "Администратор")
def asset_create(request):
    form = FileAssetForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        from apps.sources.services import checksum
        asset = form.save(commit=False)
        asset.created_by = request.user
        asset.name = asset.file.name
        asset.size_bytes = asset.file.size
        asset.checksum_sha256 = checksum(asset.file)
        asset.last_verified_at = timezone.now()
        try:
            with transaction.atomic():
                batch = ImportBatch.objects.select_for_update().get(pk=asset.batch_id)
                if batch.archived_at:
                    form.add_error("batch", "Архивный набор доступен только для чтения.")
                    return render(request, "quality/form.html", {"form": form, "title": "Учёт отдельной копии файла"})
                asset.save()
                append_event(actor=request.user, action="FILE_ASSET_REGISTERED", entity_type="FileAsset", entity_id=asset.pk,
                             after={"batch_id": asset.batch_id, "name": asset.name, "role": asset.role,
                                    "bytes": asset.size_bytes, "sha256": asset.checksum_sha256,
                                    "created": asset.source_created_at.isoformat() if asset.source_created_at else None,
                                    "modified": asset.source_modified_at.isoformat() if asset.source_modified_at else None,
                                    "verified": asset.last_verified_at.isoformat(),
                                    "accessed": asset.last_accessed_at.isoformat() if asset.last_accessed_at else None,
                                    "retention_days": asset.retention_days})
        except Exception:
            # File storage is outside DB transactions; remove only this newly uploaded object.
            if asset.file and asset.file._committed:
                asset.file.delete(save=False)
            raise
        messages.success(request, "Копия учтена. Её наличие не подтверждает восстановление резервной копии.")
        return redirect("dashboard")
    return render(request, "quality/form.html", {"form": form, "title": "Учёт отдельной копии файла"})


def safe_csv(value):
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return value
    value = str(value)
    offset = 0
    while offset < len(value) and (value[offset].isspace() or ord(value[offset]) < 32 or value[offset] == "\ufeff"):
        offset += 1
    probe = value[offset:]
    if probe.startswith(("=", "+", "-", "@")) or (value and ord(value[0]) < 32):
        return "'" + value
    return value


@role_required(*ROLES)
def report_csv(request):
    rows = snapshots_for(request.user, limit=None if request.GET.get("snapshot") else 30)
    snapshot = next((row for row in rows if str(row.pk) == request.GET.get("snapshot")), None) if request.GET.get("snapshot") else (rows[0] if rows else None)
    if snapshot is None:
        return HttpResponse("Нет доступного снимка для экспорта.", status=404, content_type="text/plain; charset=utf-8")
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    def write(*values):
        writer.writerow([safe_csv(value) for value in values])
    write("Показатель", "Значение", "Единица / пояснение")
    write("Снимок", snapshot.pk, snapshot.metrics["measured_at"])
    write("Область", f"owner:{snapshot.owner_id}" if snapshot.owner_id else "global", snapshot.methodology_version)
    for key, value in snapshot.configuration_values.items():
        import json
        write("Конфигурация: " + key, json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(value, dict) else value)
    write("Индекс", snapshot.ecology_index, "баллы / 100")
    write("Объём", snapshot.total_bytes, "байт учтённых файлов")
    write("Записи", snapshot.total_records, "шт.")
    for key, value in snapshot.metrics.items():
        if key not in ("files", "record_ids", "batch_ids"):
            write(key, json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(value, (dict, list)) else value)
    write("Объект", "Имя", "Байт", "SHA-256", "Роль", "Тип", "Категория", "Подразделение", "Создание", "Изменение", "Проверка", "Обращение")
    for obj in snapshot.metrics["files"]:
        write(*[obj[key] for key in ("id", "name", "bytes", "sha256", "role", "kind", "category", "department", "created", "modified", "verified", "accessed")])
    for rec in snapshot.recommendations:
        write("Прогноз", rec["action"], json.dumps(rec, ensure_ascii=False, sort_keys=True))
    response = HttpResponse("\ufeff" + output.getvalue(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="metrics-{snapshot.pk}.csv"'
    return response


def error_404(request, exception):
    return render(request, "errors/404.html", status=404)


def error_500(request):
    return render(request, "errors/500.html", status=500)
