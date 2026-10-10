from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError, PermissionDenied
from django.db import IntegrityError
from django.db.models import Q
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_POST
from django.core.paginator import Paginator
from apps.common.permissions import role_required, ROLES, has_role, can_manage_data, visible_imports
from apps.quality.models import FileAsset
from .models import ImportBatch, DeletionRequest
from .deletion import request_deletion, decide_deletion, execute_deletion, cancel_deletion


@role_required(*ROLES)
def deletion_list(request):
    rows = DeletionRequest.objects.select_related("batch__source", "asset__batch__source", "requested_by", "confirmed_by").order_by("-pk")
    if not has_role(request.user, "Data Steward", "Администратор", "Аудитор"):
        rows = rows.filter(Q(batch__source__owner=request.user) | Q(asset__batch__source__owner=request.user))
    page = Paginator(rows, 30).get_page(request.GET.get("page"))
    for item in page:
        item.can_decide = can_manage_data(request.user) and item.state == "pending"
        item.can_confirm = item.can_decide and item.requested_by_id != request.user.pk
        item.can_execute = has_role(request.user, "Администратор") and item.state in ("confirmed", "failed", "executing")
        item.can_cancel = (can_manage_data(request.user) or item.requested_by_id == request.user.pk) and item.state in ("pending", "confirmed", "failed")
    return render(request, "sources/deletions.html", {"page": page})


@role_required("Владелец данных", "Data Steward", "Администратор")
def deletion_create(request, object_id, kind):
    batches = visible_imports(request.user, ImportBatch.objects.all())
    obj = get_object_or_404(FileAsset.objects.filter(batch__in=batches) if kind == "asset" else batches, pk=object_id)
    class RequestForm(forms.Form):
        reason = forms.CharField(max_length=500, label="Основание удаления")
    form = RequestForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            request_deletion(obj.pk, request.user, form.cleaned_data["reason"], asset=kind == "asset")
        except ValidationError as exc:
            form.add_error(None, " ".join(exc.messages))
        except IntegrityError:
            form.add_error(None, "Для файла уже существует открытый запрос.")
        else:
            return redirect("deletion_list")
    return render(request, "common/edit.html", {"form": form, "heading": "Запрос удаления архивного файла"})


@role_required("Владелец данных", "Data Steward", "Администратор")
@require_POST
def deletion_action(request, request_id, action):
    if action in ("confirm", "reject") and not can_manage_data(request.user):
        raise PermissionDenied
    if action == "execute" and not has_role(request.user, "Администратор"):
        raise PermissionDenied
    get_object_or_404(DeletionRequest, pk=request_id)
    if action in ("confirm", "execute") and request.POST.get("acknowledge") != "yes":
        messages.error(request, "Требуется явное подтверждение действия.")
        return redirect("deletion_list")
    try:
        if action == "confirm":
            decide_deletion(request_id, request.user, confirm=True)
        elif action == "reject":
            decide_deletion(request_id, request.user, confirm=False)
        elif action == "execute":
            execute_deletion(request_id, request.user)
        elif action == "cancel":
            cancel_deletion(request_id, request.user)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("deletion_list")
