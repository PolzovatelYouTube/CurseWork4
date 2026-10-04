from django.contrib import admin
from .models import GoldenSupplier, GoldenSupplierVersion, MergeCandidate
admin.site.register(GoldenSupplier)
admin.site.register(GoldenSupplierVersion)
admin.site.register(MergeCandidate)
