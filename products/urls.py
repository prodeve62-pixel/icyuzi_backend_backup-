from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import ProductViewSet, CategoryViewSet, PublicCategoryViewSet, AdminCategoryViewSet, ShopViewSet, ProductCommentsView, ReviewListCreateView, VendorReviewListCreateView, sitemap_data, bulk_upload_products
from . import price_admin_views, price_views, seller_activity, storefront

router = DefaultRouter()
router.register(r'shops', ShopViewSet, basename='shop')
router.register(r'products', ProductViewSet, basename='product')
# /api/categories/ — admin/staff only (full, unpaginated list for forms)
router.register(r'categories', CategoryViewSet, basename='category')
# /api/admin/categories/ — authenticated CRUD for admin / catalog-manager
router.register(r'admin/categories', AdminCategoryViewSet, basename='admin-category')
# /api/public-categories/ — public storefront (filtered to active-product categories)
router.register(r'public-categories', PublicCategoryViewSet, basename='public-category')

urlpatterns = [
    # Admin CSV bulk upload — must be before the router's wildcard patterns
    path('products/bulk-upload/', bulk_upload_products, name='product-bulk-upload'),
    # Keeping prices current (products/price_views.py)
    path('vendor/prices/', price_views.vendor_prices, name='vendor-prices'),
    path('vendor/prices/confirm/', price_views.vendor_prices_confirm, name='vendor-prices-confirm'),
    path('vendor/prices/confirm-link/', price_views.vendor_prices_confirm_link, name='vendor-prices-confirm-link'),
    path('admin/price-reminders/', price_admin_views.price_reminders_preview, name='admin-price-reminders'),
    path('admin/seller-activity/', seller_activity.seller_activity, name='admin-seller-activity'),
    path('admin/seller-activity/remind/', seller_activity.seller_activity_remind, name='admin-seller-activity-remind'),
    path('admin/price-reminders/send/', price_admin_views.price_reminders_send, name='admin-price-reminders-send'),
    # Explicit fixed paths must come before the router's wildcard patterns
    path('products/<int:product_id>/comments/', ProductCommentsView.as_view(), name='product-comments'),
    path('products/<int:product_id>/reviews/', ReviewListCreateView.as_view(), name='product-reviews'),
    path('seo/sitemap-data/', sitemap_data, name='sitemap-data'),
    # /api/vendors/ — frontend-facing alias for the shops list (supports ?category= filter and pagination)
    path('vendors/', ShopViewSet.as_view({'get': 'list'}), name='vendor-list'),
    # /api/vendors/premium-brands/ — frontend-facing alias (router generates /api/shops/premium-brands/)
    path('vendors/premium-brands/', ShopViewSet.as_view({'get': 'premium_brands'}), name='vendor-premium-brands'),
    # /api/vendors/<pk>/track-whatsapp-click/ — hyphen form (DRF convention)
    path('vendors/<int:pk>/track-whatsapp-click/', ShopViewSet.as_view({'post': 'track_whatsapp_click'}), name='vendor-track-whatsapp'),
    # /api/vendors/<pk>/track_whatsapp_click/ — underscore form (matches frontend call)
    path('vendors/<int:pk>/track_whatsapp_click/', ShopViewSet.as_view({'post': 'track_whatsapp_click'}), name='vendor-track-whatsapp-us'),
    # /api/vendors/<pk>/track-brand-visit/ — premium-brand interaction counter
    # (homepage Trusted Brands CTA / website / booking / social-icon clicks).
    path('vendors/<int:pk>/track-brand-visit/', ShopViewSet.as_view({'post': 'track_brand_visit'}), name='vendor-track-brand-visit'),
    # Underscore alias so the frontend can use either form.
    path('vendors/<int:pk>/track_brand_visit/', ShopViewSet.as_view({'post': 'track_brand_visit'}), name='vendor-track-brand-visit-us'),
    # ── Storefront (premium shop-details page) ────────────────────────────
    # One call returns every section the page renders. The handle variant
    # resolves the vanity URL and fetches the page in a single round trip.
    # These must precede the router so /shops/<pk>/… isn't swallowed by the
    # ViewSet's detail route.
    path('shops/<int:pk>/storefront/', storefront.storefront_by_id, name='shop-storefront'),
    path('shops/handle/<str:handle>/storefront/', storefront.storefront_by_handle, name='shop-storefront-by-handle'),
    path('shops/<int:pk>/storefront/content/', storefront.storefront_content, name='shop-storefront-content'),
    path('shops/<int:pk>/gallery/', storefront.gallery_collection, name='shop-gallery'),
    path('shops/<int:pk>/gallery/<int:image_pk>/', storefront.gallery_item, name='shop-gallery-item'),
    path('shops/<int:pk>/promotions/<int:promotion_pk>/image/', storefront.promotion_image, name='shop-promotion-image'),
    path('shops/<int:pk>/follow/', storefront.toggle_follow, name='shop-follow'),
    path('shops/<int:pk>/newsletter/', storefront.newsletter_subscribe, name='shop-newsletter'),
    # /api/vendors/ aliases so either namespace works, matching the existing
    # review / whatsapp-tracking endpoints.
    path('vendors/<int:pk>/storefront/', storefront.storefront_by_id, name='vendor-storefront'),
    path('vendors/<int:pk>/follow/', storefront.toggle_follow, name='vendor-follow'),
    path('vendors/<int:pk>/newsletter/', storefront.newsletter_subscribe, name='vendor-newsletter'),
    # Shop (vendor) reviews — <pk> is the VendorProfile id. Exposed under both
    # /shops/ (canonical) and /vendors/ (alias) so either namespace works.
    path('shops/<int:pk>/reviews/', VendorReviewListCreateView.as_view(), name='shop-reviews'),
    path('vendors/<int:pk>/reviews/', VendorReviewListCreateView.as_view(), name='vendor-reviews'),
    # /api/vendors/<username>/ — case-insensitive lookup by User.username (e.g. /@4bsolution → 4bsolution)
    path('vendors/<str:username>/', ShopViewSet.as_view({'get': 'by_username'}), name='vendor-by-username'),
    path('', include(router.urls)),
]
