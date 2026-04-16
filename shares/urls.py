from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import CurrentPriceView, BuySharesView, PortfolioView, AdminShareViewSet, ShareViewSet

# AdminShareViewSet uses the router (has a real queryset, needs list + detail + metrics)
router = DefaultRouter()
router.register(r'admin/shares', AdminShareViewSet, basename='admin-shares')

urlpatterns = [
    # ── User-facing APIView endpoints ──────────────────────────────────────
    path('shares/current-price/', CurrentPriceView.as_view(), name='share-current-price'),
    path('shares/buy/', BuySharesView.as_view(), name='share-buy'),
    path('shares/portfolio/', PortfolioView.as_view(), name='share-portfolio'),

    # ── ShareViewSet actions wired explicitly (avoids router queryset issues) ──
    #   GET /api/shares/price/
    path('shares/price/', ShareViewSet.as_view({'get': 'price'}), name='share-price'),
    #   GET /api/shares/price-history/
    path('shares/price-history/', ShareViewSet.as_view({'get': 'price_history'}), name='share-price-history'),
    #   GET /api/shares/my-transactions/
    path('shares/my-transactions/', ShareViewSet.as_view({'get': 'my_transactions'}), name='share-my-transactions'),

    # ── Admin router endpoints ──────────────────────────────────────────────
    #   GET /api/admin/shares/          (?status= / ?user_id= filters)
    #   GET /api/admin/shares/<pk>/
    #   GET /api/admin/shares/metrics/
    path('', include(router.urls)),
]
