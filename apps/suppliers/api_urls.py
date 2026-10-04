from rest_framework.routers import DefaultRouter
from .api import GoldenSupplierViewSet
router = DefaultRouter()
router.register("suppliers", GoldenSupplierViewSet)
urlpatterns = router.urls
