from django.urls import path
from . import views
urlpatterns = [path("", views.import_list, name="import_list"), path("upload/", views.upload, name="upload"), path("api/<int:source_id>/", views.import_api, name="import_api"), path("<int:batch_id>/retry/", views.retry_import, name="retry_import")]
urlpatterns += [path("catalog/", views.source_list, name="source_list"), path("catalog/new/", views.source_edit, name="source_create"), path("catalog/<int:source_id>/edit/", views.source_edit, name="source_edit"), path("<int:batch_id>/", views.batch_detail, name="batch_detail"), path("<int:batch_id>/download/", views.batch_download, name="batch_download")]
urlpatterns += [path("users/roles/", views.user_roles, name="user_roles")]
