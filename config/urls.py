"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include, re_path
from django.conf import settings
from django.conf.urls.static import static
from django.http import JsonResponse
from django.views.static import serve
from rest_framework.routers import DefaultRouter
from users.views import my_shop, update_staff_role, accept_vendor_contract, TargetedBrandAdminViewSet
from analytics.views import AnalyticsDashboardView, DashboardSummaryView, DashboardStatsView
from delivery.views import AdminDriverListView, AdminDriverStatusView

_admin_router = DefaultRouter()
_admin_router.register(r'targeted-brands', TargetedBrandAdminViewSet, basename='targeted-brands')


def health(_request):
    """Lightweight liveness check — no DB, no templates, no auth."""
    return JsonResponse({'status': 'ok'})


urlpatterns = [
    path('api/health/', health, name='health'),
    path('icyuzi-secure-portal-77X/', admin.site.urls),
    path('api/users/', include('users.urls')),
    path('api/auth/', include('users.auth_urls')),
    # Alias so /api/vendors/my_shop/ resolves for frontend compatibility
    path('api/vendors/my_shop/', my_shop, name='vendors_my_shop'),
    # Icyuzi Market Vendor Partner Agreement acceptance
    path('api/vendor/accept-contract/', accept_vendor_contract, name='accept_vendor_contract'),
    # Frontend admin dashboard role-update endpoint
    path('api/admin/users/<int:user_id>/role/', update_staff_role, name='admin_user_role'),
    path('api/', include('products.urls')),
    path('api/', include('orders.urls')),
    path('api/', include('locations.urls')),
    path('api/', include('cart.urls')),
    path('api/delivery/', include('delivery.urls')),
    path('api/', include('likes.urls')),
    path('api/agent/', include('agents.urls')),
    path('api/admin/', include('agents.admin_urls')),
    path('api/', include('chat.urls')),
    path('api/settings/', include('app_settings.urls')),
    path('api/notifications/', include('notifications.urls')),
    path('api/analytics/', include('analytics.urls')),
    path('api/', include('shares.urls')),
    path('api/', include('reports.urls')),
    path('api/admin/analytics/', AnalyticsDashboardView.as_view(), name='admin_analytics'),
    path('api/admin/analytics/dashboard-summary/', DashboardSummaryView.as_view(), name='admin_dashboard_summary'),
    path('api/admin/dashboard-stats/', DashboardStatsView.as_view(), name='admin_dashboard_stats'),
    # Driver management
    path('api/admin/drivers/', AdminDriverListView.as_view(), name='admin_driver_list'),
    path('api/admin/drivers/<int:pk>/status/', AdminDriverStatusView.as_view(), name='admin_driver_status'),
    # Admin CRUD routers — must be declared AFTER the explicit paths above
    path('api/admin/', include(_admin_router.urls)),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# Force serve media files in production (Required for Railway without S3)
urlpatterns += [
    re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT}),
]
