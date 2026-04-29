from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import ProductViewSet, CategoryViewSet, ShopViewSet, ProductCommentsView, ReviewListCreateView, sitemap_data

router = DefaultRouter()
router.register(r'shops', ShopViewSet, basename='shop')
router.register(r'products', ProductViewSet, basename='product')
router.register(r'categories', CategoryViewSet, basename='category')

urlpatterns = [
    # Explicit fixed paths must come before the router's wildcard patterns
    path('products/<int:product_id>/comments/', ProductCommentsView.as_view(), name='product-comments'),
    path('products/<int:product_id>/reviews/', ReviewListCreateView.as_view(), name='product-reviews'),
    path('seo/sitemap-data/', sitemap_data, name='sitemap-data'),
    # /api/vendors/ — frontend-facing alias for the shops list (supports ?category= filter and pagination)
    path('vendors/', ShopViewSet.as_view({'get': 'list'}), name='vendor-list'),
    # /api/vendors/premium-brands/ — frontend-facing alias (router generates /api/shops/premium-brands/)
    path('vendors/premium-brands/', ShopViewSet.as_view({'get': 'premium_brands'}), name='vendor-premium-brands'),
    # /api/vendors/<username>/ — case-insensitive lookup by User.username (e.g. /@4bsolution → 4bsolution)
    path('vendors/<str:username>/', ShopViewSet.as_view({'get': 'by_username'}), name='vendor-by-username'),
    path('', include(router.urls)),
]
