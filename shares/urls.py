from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import CurrentPriceView, BuySharesView, PortfolioView, AdminShareViewSet, ShareViewSet

router = DefaultRouter()
router.register(r'shares', ShareViewSet, basename='shares')
router.register(r'admin/shares', AdminShareViewSet, basename='admin-shares')

urlpatterns = [
    # Legacy user-facing endpoints (kept for backwards compatibility)
    path('shares/current-price/', CurrentPriceView.as_view(), name='share-current-price'),
    path('shares/buy/', BuySharesView.as_view(), name='share-buy'),
    path('shares/portfolio/', PortfolioView.as_view(), name='share-portfolio'),

    # Router-registered actions:
    #   GET /api/shares/price/
    #   GET /api/shares/price-history/
    #   GET /api/shares/my-transactions/
    #   GET /api/admin/shares/          (?status= / ?user_id= filters)
    #   GET /api/admin/shares/<pk>/
    #   GET /api/admin/shares/metrics/
    path('', include(router.urls)),
]
