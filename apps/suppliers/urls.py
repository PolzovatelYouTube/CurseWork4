from django.urls import path
from . import views
urlpatterns = [path("", views.supplier_list, name="supplier_list"), path("candidates/", views.candidates, name="candidates"), path("candidates/<int:candidate_id>/<str:decision>/", views.decide, name="decide_candidate")]
