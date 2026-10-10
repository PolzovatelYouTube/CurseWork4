from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from apps.quality.views import dashboard, refresh_snapshot, configuration_create, asset_create, report_csv
from apps.common.views import about_author
urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/login/", auth_views.LoginView.as_view(), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", dashboard, name="dashboard"),
    path("about/", about_author, name="about_author"),
    path("quality/refresh/", refresh_snapshot, name="refresh_snapshot"),
    path("quality/configuration/new/", configuration_create, name="configuration_create"),
    path("quality/assets/new/", asset_create, name="asset_create"),
    path("quality/report.csv", report_csv, name="report_csv"),
    path("sources/", include("apps.sources.urls")),
    path("suppliers/", include("apps.suppliers.urls")),
    path("api/", include("apps.suppliers.api_urls")),
]
handler404 = "apps.quality.views.error_404"
handler500 = "apps.quality.views.error_500"
# Исходные файлы выдаются только через авторизованный batch_download.
