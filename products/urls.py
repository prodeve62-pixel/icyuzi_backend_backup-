from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import ProductViewSet, CategoryViewSet, ShopViewSet, ProductCommentsView, sitemap_data

router = DefaultRouter()
router.register(r'shops', ShopViewSet, basename='shop')
router.register(r'products', ProductViewSet, basename='product')
router.register(r'categories', CategoryViewSet, basename='category')

urlpatterns = [
    path('products/<int:product_id>/comments/', ProductCommentsView.as_view(), name='product-comments'),
    path('seo/sitemap-data/', sitemap_data, name='sitemap-data'),
    # Explicit alias so /api/vendors/premium-brands/ resolves (router generates /api/shops/premium-brands/)
    path('vendors/premium-brands/', ShopViewSet.as_view({'get': 'premium_brands'}), name='vendor-premium-brands'),
    path('', include(router.urls)),
]
