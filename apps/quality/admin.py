from django.contrib import admin
from .models import QualityIssue, EcologySnapshot, MetricConfiguration, FileAsset
from apps.common.admin import ReadOnlyRoleAdmin
admin.site.register(QualityIssue, ReadOnlyRoleAdmin)
admin.site.register(EcologySnapshot, ReadOnlyRoleAdmin)
admin.site.register(MetricConfiguration, ReadOnlyRoleAdmin)
admin.site.register(FileAsset, ReadOnlyRoleAdmin)
