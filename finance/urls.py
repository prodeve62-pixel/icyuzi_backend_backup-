from rest_framework.routers import DefaultRouter

from .views import BusinessExpenseViewSet


router = DefaultRouter()
router.register(r'expenses', BusinessExpenseViewSet, basename='finance-expenses')

urlpatterns = router.urls
