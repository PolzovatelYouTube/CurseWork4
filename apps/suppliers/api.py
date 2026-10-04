from rest_framework import serializers, viewsets
from .models import GoldenSupplier
class GoldenSupplierSerializer(serializers.ModelSerializer):
    class Meta:
        model = GoldenSupplier
        fields = ("id", "name", "inn", "kpp", "ogrn", "address", "phone", "email", "bank_details", "status", "last_verified_at", "updated_at")
        read_only_fields = fields
class GoldenSupplierViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = GoldenSupplier.objects.all().order_by("name")
    serializer_class = GoldenSupplierSerializer
    search_fields = ("name", "inn", "email")
