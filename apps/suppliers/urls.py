from django.urls import path
from . import views
urlpatterns = [path("", views.supplier_list, name="supplier_list"), path("candidates/", views.candidates, name="candidates"), path("candidates/<int:candidate_id>/<str:decision>/", views.decide, name="decide_candidate")]
urlpatterns += [path("new/", views.supplier_edit, name="supplier_create"), path("<uuid:supplier_id>/", views.supplier_detail, name="supplier_detail"), path("<uuid:supplier_id>/edit/", views.supplier_edit, name="supplier_edit")]
urlpatterns += [path("source/<int:record_id>/promote/", views.source_promote, name="source_promote")]
