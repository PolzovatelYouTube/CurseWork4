from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q, Max, OuterRef, Subquery, BigIntegerField, Value
from django.db.models.functions import Coalesce
from django.db import IntegrityError
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from apps.common.permissions import role_required, ROLES, visible_suppliers, visible_imports
from apps.common.catalog import CatalogFilter, filter_metadata, page_context
from apps.sources.models import ImportBatch, SourceRecord
from .forms import GoldenSupplierForm, SourcePromotionForm
from .models import GoldenSupplier, MergeCandidate
from .services import approve_candidate, reject_candidate, merge_fields, save_supplier, promote_source_record

@role_required(*ROLES)
def supplier_list(request):
    rows = visible_suppliers(request.user, GoldenSupplier.objects.filter(merged_into__isnull=True))
    batches = visible_imports(request.user, ImportBatch.objects.all()).filter(records__golden_record_id=OuterRef("pk")).order_by()
    rows = rows.annotate(dataset_size=Coalesce(Subquery(batches.values("records__golden_record_id").annotate(v=Max("size_bytes")).values("v")[:1], output_field=BigIntegerField()), Value(0), output_field=BigIntegerField()), accessed=Subquery(batches.values("records__golden_record_id").annotate(v=Max("last_accessed_at")).values("v")[:1]))
    sorts = {"name": ("name", "Название"), "-name": ("-name", "Название ↓"), "inn": ("inn", "ИНН"), "date": ("-updated_at", "Обновление"), "size": ("-dataset_size", "Размер наибольшего набора"), "access": ("-accessed", "Обращение")}
    form = CatalogFilter(request.GET, sorts=sorts)
    ordering = "name"
    if form.is_valid():
        data = form.cleaned_data
        if data["q"]:
            rows = rows.filter(Q(name__icontains=data["q"]) | Q(inn__icontains=data["q"]) | Q(email__icontains=data["q"]) | Q(phone__icontains=data["q"]) | Q(address__icontains=data["q"]))
        if data["kind"]:
            allowed_batches = visible_imports(request.user, ImportBatch.objects.filter(source__kind=data["kind"]))
            rows = rows.filter(source_records__batch__in=allowed_batches).distinct()
        rows = filter_metadata(rows, data, "dataset_size", "accessed")
        ordering = sorts.get(data["sort"], (ordering, ""))[0]
    return render(request, "suppliers/list.html", page_context(request, rows.order_by(ordering, "pk"), form))

@role_required("Data Steward", "Администратор")
def candidates(request):
    rows = MergeCandidate.objects.select_related("left_record__source", "right_record__source", "left_record__batch", "right_record__batch").filter(state=MergeCandidate.State.PENDING).order_by("-confidence", "pk")
    page = Paginator(rows, 25).get_page(request.GET.get("page"))
    for item in page:
        item.fields_to_merge = merge_fields(item)
        item.archive_blocked = bool(item.left_record.batch.archived_at or item.right_record.batch.archived_at)
        if not item.archive_blocked:
            goldens = {value for value in (item.left_record.golden_record_id, item.right_record.golden_record_id) if value}
            item.archive_blocked = SourceRecord.objects.filter(golden_record_id__in=goldens, batch__archived_at__isnull=False).exists()
    return render(request, "suppliers/candidates.html", {"candidates": page, "page": page, "page_query": ""})

@role_required("Data Steward", "Администратор")
def decide(request, candidate_id, decision):
    if request.method != "POST": return redirect("candidates")
    get_object_or_404(MergeCandidate, pk=candidate_id)
    comment = request.POST.get("comment", "")[:1000]
    try:
        if decision == "approve":
            choices = {key[7:]: value for key, value in request.POST.items() if key.startswith("choose_")}
            approve_candidate(candidate_id, request.user, comment, choices=choices, survivor_id=request.POST.get("survivor_id"))
            messages.success(request, "Записи объединены.")
        elif decision == "reject":
            reject_candidate(candidate_id, request.user, comment)
            messages.info(request, "Кандидат отклонён.")
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    except IntegrityError:
        messages.error(request, "Слияние не выполнено: конфликт уникальности эталонной записи. Обновите список и проверьте ИНН.")
    except MergeCandidate.DoesNotExist:
        messages.error(request, "Решение по этому кандидату уже принято.")
    return redirect("candidates")

@role_required("Data Steward", "Администратор")
def supplier_edit(request, supplier_id=None):
    golden = get_object_or_404(GoldenSupplier, pk=supplier_id, merged_into__isnull=True) if supplier_id else None
    form = GoldenSupplierForm(request.POST if request.method == "POST" else None, instance=golden)
    if request.method == "POST" and form.is_valid():
        try:
            save_supplier(form, request.user)
            return redirect("supplier_list")
        except ValidationError as exc:
            form.add_error(None, " ".join(exc.messages))
        except IntegrityError:
            form.add_error(None, "ИНН уже принадлежит другому действующему эталону.")
    return render(request, "common/edit.html", {"form": form, "heading": "Эталонный поставщик"})

@role_required(*ROLES)
def supplier_detail(request, supplier_id):
    golden = get_object_or_404(visible_suppliers(request.user, GoldenSupplier.objects.all()), pk=supplier_id)
    batches = visible_imports(request.user, ImportBatch.objects.filter(records__golden_record=golden)).distinct().order_by("pk")
    return render(request, "suppliers/detail.html", {"golden": golden, "batches": batches, "versions": golden.versions.order_by("-version")})


@role_required("Data Steward", "Администратор")
def source_promote(request, record_id):
    record = get_object_or_404(SourceRecord.objects.select_related("batch","source","golden_record"), pk=record_id)
    form = SourcePromotionForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            golden = promote_source_record(record.pk, request.user, form.cleaned_data["comment"])
            messages.success(request, "Эталон создан из проверенной исходной записи. Происхождение полей сохранено.")
            return redirect("supplier_detail", supplier_id=golden.pk)
        except ValidationError as exc:
            form.add_error(None, " ".join(exc.messages))
        except IntegrityError:
            form.add_error(None, "Эталон с этим ИНН уже создан другим запросом; обновите данные и проверьте связи.")
    return render(request, "suppliers/promote.html", {"record":record,"form":form})
