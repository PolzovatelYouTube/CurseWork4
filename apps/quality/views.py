from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from apps.audit.models import AuditEvent
from apps.sources.models import ImportBatch, SourceRecord
from apps.suppliers.models import GoldenSupplier, MergeCandidate
from .models import EcologySnapshot
from .services import calculate_snapshot
@login_required
def dashboard(request):
    snapshot = EcologySnapshot.objects.order_by("-created_at").first() or calculate_snapshot()
    history = list(EcologySnapshot.objects.order_by("created_at").values("created_at", "ecology_index")[:30])
    context = {"snapshot": snapshot, "history": history, "imports": ImportBatch.objects.order_by("-created_at")[:5], "golden_count": GoldenSupplier.objects.count(), "source_count": SourceRecord.objects.count(), "pending_count": MergeCandidate.objects.filter(state="pending").count(), "audit_events": AuditEvent.objects.count()}
    return render(request, "dashboard/index.html", context)
def error_404(request, exception): return render(request, "errors/404.html", status=404)
def error_500(request): return render(request, "errors/500.html", status=500)
