from django.urls import path
from . import views
urlpatterns = [path("", views.import_list, name="import_list"), path("upload/", views.upload, name="upload"), path("api/<int:source_id>/", views.import_api, name="import_api")]
