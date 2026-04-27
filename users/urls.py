from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    RegisterView, UserProfileView, EmailTokenObtainPairView, google_login,
    get_subscription_status, request_subscription, get_my_subscriptions,
    approve_subscription, reject_subscription,
    get_all_subscriptions, get_finance_stats, get_admin_stats, get_all_users, get_all_vendors,
    approve_vendor, toggle_vendor_verify, manage_vendor, update_subscription_status,
    apply_for_vendor, my_shop,
    get_staff_list, update_staff_role,
    request_password_reset, verify_reset_code, reset_password,
    delete_account,
    TargetedBrandAdminViewSet,
)
from rest_framework_simplejwt.views import TokenRefreshView

_admin_router = DefaultRouter()
_admin_router.register(r'admin/targeted-brands', TargetedBrandAdminViewSet, basename='targeted-brands')

urlpatterns = [
    path('register/', RegisterView.as_view(), name='register'),
    path('login/', EmailTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('google-login/', google_login, name='google_login'),
    path('profile/', UserProfileView.as_view(), name='user_profile'),
    path('token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    
    # Password Reset endpoints
    path('request-password-reset/', request_password_reset, name='request_password_reset'),
    path('verify-reset-code/', verify_reset_code, name='verify_reset_code'),
    path('reset-password/', reset_password, name='reset_password'),
    
    # Subscription endpoints
    path('subscription/status/', get_subscription_status, name='subscription_status'),
    path('subscription/request/', request_subscription, name='request_subscription'),
    path('subscription/my-subscriptions/', get_my_subscriptions, name='my_subscriptions'),
    path('subscription/<int:subscription_id>/approve/', approve_subscription, name='approve_subscription'),
    path('subscription/<int:subscription_id>/reject/', reject_subscription, name='reject_subscription'),
    # Finance/Admin: update status directly (APPROVED → REJECTED → PENDING)
    path('subscription/<int:subscription_id>/status/', update_subscription_status, name='update_subscription_status'),
    
    # Finance endpoints
    path('finance/stats/', get_finance_stats, name='finance_stats'),

    # Admin endpoints
    path('admin/subscriptions/', get_all_subscriptions, name='admin_subscriptions'),
    path('admin/stats/', get_admin_stats, name='admin_stats'),
    path('admin/users/', get_all_users, name='admin_users'),
    path('admin/vendors/', get_all_vendors, name='admin_vendors'),
    path('admin/vendors/<int:vendor_id>/approve/', approve_vendor, name='approve_vendor'),
    path('admin/vendors/<int:vendor_id>/toggle-verify/', toggle_vendor_verify, name='toggle_vendor_verify'),
    path('admin/vendors/<int:vendor_id>/', manage_vendor, name='manage_vendor'),

    # Staff management (Admin only)
    path('admin/staff/', get_staff_list, name='staff_list'),
    path('admin/staff/<int:user_id>/role/', update_staff_role, name='update_staff_role'),
    # Alias matching the frontend call: PUT /api/users/admin/users/:id/role/
    path('admin/users/<int:user_id>/role/', update_staff_role, name='admin_user_role_v2'),

    # Vendor application (customer → vendor upgrade)
    path('vendor/apply/', apply_for_vendor, name='apply_for_vendor'),

    # Vendor shop self-service — matches /api/users/vendors/my_shop/
    # Also exposed at /api/vendors/my_shop/ via config/urls.py alias
    path('vendors/my_shop/', my_shop, name='my_shop'),

    # Account deletion — GDPR / privacy compliance
    path('delete-account/', delete_account, name='delete_account'),

    # Admin: Targeted Premium Brands CRUD
    path('', include(_admin_router.urls)),
]
