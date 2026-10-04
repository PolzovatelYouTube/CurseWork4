from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from apps.common.permissions import role_required
from .models import GoldenSupplier, MergeCandidate
from .services import approve_candidate, reject_candidate

@login_required
def supplier_list(request):
    query = request.GET.get("q", "").strip()
    rows = GoldenSupplier.objects.all().order_by("name")
    if query: rows = rows.filter(Q(name__icontains=query) | Q(inn__icontains=query) | Q(email__icontains=query))
    return render(request, "suppliers/list.html", {"page": Paginator(rows, 30).get_page(request.GET.get("page")), "query": query})

@role_required("Data Steward", "Администратор")
def candidates(request):
    rows = MergeCandidate.objects.select_related("left_record", "right_record").filter(state=MergeCandidate.State.PENDING).order_by("-confidence")
    return render(request, "suppliers/candidates.html", {"candidates": rows[:200]})

@role_required("Data Steward", "Администратор")
def decide(request, candidate_id, decision):
    if request.method != "POST": return redirect("candidates")
    get_object_or_404(MergeCandidate, pk=candidate_id, state=MergeCandidate.State.PENDING)
    comment = request.POST.get("comment", "")[:1000]
    if decision == "approve": approve_candidate(candidate_id, request.user, comment); messages.success(request, "Записи объединены.")
    elif decision == "reject": reject_candidate(candidate_id, request.user, comment); messages.info(request, "Кандидат отклонён.")
    return redirect("candidates")
