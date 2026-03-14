from django.urls import path
from .views import like_product

urlpatterns = [
    path('products/<int:product_id>/like/', like_product, name='product-like'),
]
