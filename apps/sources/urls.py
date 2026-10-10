from django.urls import path
from . import views
from . import deletion_views
from . import backup_views
urlpatterns = [path("", views.import_list, name="import_list"), path("upload/", views.upload, name="upload"), path("api/<int:source_id>/", views.import_api, name="import_api"), path("<int:batch_id>/retry/", views.retry_import, name="retry_import")]
urlpatterns += [path("catalog/", views.source_list, name="source_list"), path("catalog/new/", views.source_edit, name="source_create"), path("catalog/<int:source_id>/edit/", views.source_edit, name="source_edit"), path("<int:batch_id>/", views.batch_detail, name="batch_detail"), path("<int:batch_id>/download/", views.batch_download, name="batch_download")]
urlpatterns += [path("users/roles/", views.user_roles, name="user_roles")]
urlpatterns += [
    path("retention/", views.retention_rules, name="retention_rules"),
    path("retention/new/", views.retention_rule_create, name="retention_rule_create"),
    path("retention/check/", views.archive_check, name="archive_check"),
    path("archives/copies/", views.archive_copies, name="archive_copies"),
    path("archives/batch/<int:object_id>/restore/", views.archive_restore, {"kind": "batch"}, name="batch_archive_restore"),
    path("archives/asset/<int:object_id>/restore/", views.archive_restore, {"kind": "asset"}, name="asset_archive_restore"),
]
urlpatterns += [path("storage/", backup_views.storage_jobs, name="storage_jobs"), path("storage/status/", backup_views.storage_status, name="storage_status")]
urlpatterns += [path("storage/<uuid:job_id>/recover/", backup_views.storage_recover, name="storage_recover")]
urlpatterns += [
    path("deletions/", deletion_views.deletion_list, name="deletion_list"),
    path("deletions/batch/<int:object_id>/request/", deletion_views.deletion_create, {"kind": "batch"}, name="batch_deletion_create"),
    path("deletions/asset/<int:object_id>/request/", deletion_views.deletion_create, {"kind": "asset"}, name="asset_deletion_create"),
    *[path("deletions/<int:request_id>/" + action + "/", deletion_views.deletion_action, {"action": action}, name="deletion_" + action) for action in ("confirm", "reject", "execute", "cancel")],
]
