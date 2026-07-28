"""
Routes for the MCP server's data access — mounted at /api/internal/assistant/.

Not part of the public API surface. Every route is gated on the
`X-Internal-Token` shared secret (see chat/internal_views.py) and returns only
publicly-visible catalogue data.
"""
from django.urls import path

from . import internal_views

urlpatterns = [
    path('search-products/', internal_views.search_products, name='internal-search-products'),
    path('products/<int:product_id>/', internal_views.product_details, name='internal-product-details'),
    path('compare/', internal_views.compare_products, name='internal-compare-products'),
    path('find-shops/', internal_views.find_shops, name='internal-find-shops'),
    path('vendors/<int:vendor_id>/', internal_views.vendor_profile, name='internal-vendor-profile'),
    path('categories/', internal_views.list_categories, name='internal-list-categories'),
    path('recommendations/', internal_views.recommendations, name='internal-recommendations'),
    path('platform-info/', internal_views.platform_info, name='internal-platform-info'),
]
