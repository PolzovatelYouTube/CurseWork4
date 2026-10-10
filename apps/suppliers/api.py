from rest_framework import serializers, viewsets
from .models import GoldenSupplier
from rest_framework.permissions import BasePermission
from apps.common.permissions import has_role, ROLES, visible_suppliers

class SupplierReadPermission(BasePermission):
    def has_permission(self, request, view):
        return has_role(request.user, *ROLES) and request.method in ("GET", "HEAD", "OPTIONS")
class GoldenSupplierSerializer(serializers.ModelSerializer):
    class Meta:
        model = GoldenSupplier
        fields = ("id", "name", "inn", "kpp", "ogrn", "address", "phone", "email", "bank_details", "status", "last_verified_at", "updated_at")
        read_only_fields = fields
class GoldenSupplierViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = GoldenSupplier.objects.all().order_by("name")
    serializer_class = GoldenSupplierSerializer
    search_fields = ("name", "inn", "email")
    permission_classes = [SupplierReadPermission]

    def get_queryset(self):
        return visible_suppliers(self.request.user, super().get_queryset().filter(merged_into__isnull=True))
