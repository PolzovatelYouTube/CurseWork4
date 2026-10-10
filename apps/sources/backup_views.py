from django import forms
from django.contrib import messages
from django.db import transaction
from django.shortcuts import render, redirect
from django.shortcuts import get_object_or_404
from django.core.paginator import Paginator
from django.views.decorators.http import require_POST
from kombu.exceptions import OperationalError
from apps.audit.services import append_event
from apps.common.permissions import role_required
from .models import StorageJob


class StorageForm(forms.Form):
    operation = forms.ChoiceField(choices=[("full", "Полная копия"), ("incremental", "Инкрементальная копия"), ("restore", "Восстановление в отдельное окружение")], label="Операция")
    parent = forms.ModelChoiceField(queryset=StorageJob.objects.none(), required=False, label="Предыдущая копия / точка восстановления")
    acknowledge = forms.BooleanField(label="Подтверждаю запуск; на время операции изменения будут заблокированы")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["parent"].queryset = StorageJob.objects.filter(state="done", operation__in=("full", "incremental")).order_by("-created_at")

    def clean(self):
        data = super().clean()
        if data.get("operation") in ("incremental", "restore") and not data.get("parent"):
            self.add_error("parent", "Выберите успешную копию.")
        if data.get("operation") == "full" and data.get("parent"):
            self.add_error("parent", "Полная копия начинает новую цепочку без родителя.")
        return data


@role_required("Администратор")
def storage_jobs(request):
    from .tasks import process_storage_job
    form = StorageForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            job = StorageJob.objects.create(operation=form.cleaned_data["operation"], parent=form.cleaned_data["parent"], requested_by=request.user)
            append_event(actor=request.user, action="STORAGE_JOB_REQUESTED", entity_type="StorageJob", entity_id=job.pk,
                         after={"operation": job.operation, "parent": str(job.parent_id) if job.parent_id else None})
        try:
            process_storage_job.delay(str(job.pk))
        except (OperationalError, OSError):
            with transaction.atomic():
                job.state, job.error_message = "failed", "Очередь недоступна. Операция не запущена; создайте новый запрос позже."
                job.save(update_fields=["state", "error_message", "updated_at"])
                append_event(actor=request.user, action="STORAGE_QUEUE_FAILED", entity_type="StorageJob", entity_id=job.pk)
            messages.error(request, job.error_message)
        return redirect("storage_jobs")
    page = Paginator(StorageJob.objects.select_related("parent", "requested_by").order_by("-created_at"), 30).get_page(request.GET.get("page"))
    return render(request, "sources/storage_jobs.html", {"form": form, "page": page})


@role_required("Администратор")
def storage_status(request):
    return render(request, "sources/storage_status.html", {"jobs": StorageJob.objects.order_by("-created_at")[:30]})


@role_required("Администратор")
@require_POST
def storage_recover(request, job_id):
    from .storage_guard import exclusive_operation
    if request.POST.get("acknowledge") != "yes":
        messages.error(request, "Подтвердите завершение зависшей операции.")
        return redirect("storage_jobs")
    with exclusive_operation(), transaction.atomic():
        job = get_object_or_404(StorageJob.objects.select_for_update(), pk=job_id)
        if job.state == "running":
            job.state = "failed"
            job.error_message = "Рабочий процесс прерван. Артефакты не публикуются как успешная копия; для повтора создайте новую операцию."
            job.save(update_fields=["state", "error_message", "updated_at"])
            append_event(actor=request.user, action="STORAGE_JOB_INTERRUPTED", entity_type="StorageJob", entity_id=job.pk)
    return redirect("storage_jobs")
