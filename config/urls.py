from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from apps.quality.views import dashboard
urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/login/", auth_views.LoginView.as_view(), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", dashboard, name="dashboard"),
    path("sources/", include("apps.sources.urls")),
    path("suppliers/", include("apps.suppliers.urls")),
    path("api/", include("apps.suppliers.api_urls")),
]
handler404 = "apps.quality.views.error_404"
handler500 = "apps.quality.views.error_500"
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
