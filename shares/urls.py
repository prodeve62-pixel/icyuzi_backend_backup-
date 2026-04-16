from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import CurrentPriceView, BuySharesView, PortfolioView, AdminShareViewSet

router = DefaultRouter()
router.register(r'admin/shares', AdminShareViewSet, basename='admin-shares')

urlpatterns = [
    # Public / user-facing endpoints
    path('shares/current-price/', CurrentPriceView.as_view(), name='share-current-price'),
    path('shares/buy/', BuySharesView.as_view(), name='share-buy'),
    path('shares/portfolio/', PortfolioView.as_view(), name='share-portfolio'),

    # Admin ViewSet — registers:
    #   GET  /api/admin/shares/            list + ?status= filter
    #   GET  /api/admin/shares/<pk>/       retrieve single transaction
    #   GET  /api/admin/shares/metrics/    platform metrics
    path('', include(router.urls)),
]
