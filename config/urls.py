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
from django.views.generic import RedirectView
from rest_framework.routers import DefaultRouter
from users.views import my_shop, update_staff_role, accept_vendor_contract, TargetedBrandAdminViewSet, remind_vendor_renewal
from users.admin_people_views import admin_order_customer, admin_user_detail
from analytics.views import AnalyticsDashboardView, SidebarCountsView
from analytics.kpi_details import kpi_detail
from analytics.admin_dashboard import (
    dashboard_overview,
    dashboard_timeseries,
    dashboard_order_status,
    dashboard_recent_vendors,
    dashboard_top_vendors,
    dashboard_top_products,
    dashboard_drivers,
    dashboard_finance,
    dashboard_support,
    dashboard_moderation,
)
from delivery.views import AdminDriverListView, AdminDriverStatusView, admin_driver_approve

_admin_router = DefaultRouter()
_admin_router.register(r'targeted-brands', TargetedBrandAdminViewSet, basename='targeted-brands')


def health(_request):
    """Lightweight liveness check — no DB, no templates, no auth."""
    return JsonResponse({'status': 'ok'})


urlpatterns = [
    path('', RedirectView.as_view(pattern_name='admin:index', permanent=False), name='root'),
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
    path('api/admin/users/<int:user_id>/', admin_user_detail, name='admin_user_detail_v2'),
    path('api/admin/orders/<int:order_id>/customer/', admin_order_customer, name='admin_order_customer'),
    # Finance — per-vendor subscription renewal reminder email
    path('api/finance/subscriptions/<int:vendor_id>/remind/', remind_vendor_renewal, name='finance_remind_renewal'),
    # Finance — OpEx ledger (BusinessExpense CRUD + monthly summary)
    path('api/finance/', include('finance.urls')),
    path('api/', include('store_templates.urls')),
    path('api/', include('products.urls')),
    path('api/', include('orders.urls')),
    path('api/', include('locations.urls')),
    path('api/', include('cart.urls')),
    path('api/delivery/', include('delivery.urls')),
    path('api/', include('likes.urls')),
    path('api/agent/', include('agents.urls')),
    path('api/admin/', include('agents.admin_urls')),
    path('api/admin/', include('audit.urls')),
    path('api/', include('chat.urls')),
    # Service-to-service data API for the MCP server. Shared-secret gated,
    # not part of the public surface — see chat/internal_views.py.
    path('api/internal/assistant/', include('chat.internal_urls')),
    path('api/settings/', include('app_settings.urls')),
    path('api/notifications/', include('notifications.urls')),
    path('api/analytics/', include('analytics.urls')),
    path('api/', include('shares.urls')),
    path('api/', include('reports.urls')),
    # Service bookings — distinct from orders (orders=physical goods, bookings=services)
    path('api/', include('bookings.urls')),
    path('api/support/', include('support.urls')),
    path('api/admin/analytics/', AnalyticsDashboardView.as_view(), name='admin_analytics'),
    path('api/admin/sidebar-counts/', SidebarCountsView.as_view(), name='admin_sidebar_counts'),
    # New per-widget admin dashboard endpoints (BACKEND_ADMIN_DASHBOARD_SPEC.md)
    path('api/admin/dashboard/overview/',        dashboard_overview,        name='admin_dash_overview'),
    path('api/admin/dashboard/kpi/<str:metric>/', kpi_detail,                name='admin_dash_kpi_detail'),
    path('api/admin/dashboard/timeseries/',      dashboard_timeseries,      name='admin_dash_timeseries'),
    path('api/admin/dashboard/order-status/',    dashboard_order_status,    name='admin_dash_order_status'),
    path('api/admin/dashboard/recent-vendors/',  dashboard_recent_vendors,  name='admin_dash_recent_vendors'),
    path('api/admin/dashboard/top-vendors/',     dashboard_top_vendors,     name='admin_dash_top_vendors'),
    path('api/admin/dashboard/top-products/',    dashboard_top_products,    name='admin_dash_top_products'),
    path('api/admin/dashboard/drivers/',         dashboard_drivers,         name='admin_dash_drivers'),
    path('api/admin/dashboard/finance/',         dashboard_finance,         name='admin_dash_finance'),
    path('api/admin/dashboard/support/',         dashboard_support,         name='admin_dash_support'),
    path('api/admin/dashboard/moderation/',      dashboard_moderation,      name='admin_dash_moderation'),
    # Driver management
    path('api/admin/drivers/', AdminDriverListView.as_view(), name='admin_driver_list'),
    path('api/admin/drivers/<int:pk>/status/', AdminDriverStatusView.as_view(), name='admin_driver_status'),
    path('api/admin/drivers/<int:pk>/approve/', admin_driver_approve, name='admin_driver_approve'),
    # Admin CRUD routers — must be declared AFTER the explicit paths above
    path('api/admin/', include(_admin_router.urls)),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

# Force serve media files in production (Required for Railway without S3)
urlpatterns += [
    re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT}),
]
