from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import ProductViewSet, CategoryViewSet, ShopViewSet, ProductCommentsView, ReviewListCreateView, sitemap_data

router = DefaultRouter()
router.register(r'shops', ShopViewSet, basename='shop')
router.register(r'products', ProductViewSet, basename='product')
router.register(r'categories', CategoryViewSet, basename='category')

urlpatterns = [
    path('products/<int:product_id>/comments/', ProductCommentsView.as_view(), name='product-comments'),
    path('products/<int:product_id>/reviews/', ReviewListCreateView.as_view(), name='product-reviews'),
    path('seo/sitemap-data/', sitemap_data, name='sitemap-data'),
    path('', include(router.urls)),
]
