from django.urls import path
from .admin_people_views import admin_user_detail
from .views import (
    RegisterView, UserProfileView, EmailTokenObtainPairView, google_login,
    checkout_account,
    get_subscription_status, request_subscription, get_my_subscriptions,
    approve_subscription, reject_subscription,
    get_all_subscriptions, get_finance_stats, get_admin_stats, get_all_users, get_all_vendors,
    approve_vendor, toggle_vendor_verify, toggle_vendor_featured, manage_vendor, update_subscription_status,
    bulk_vendor_action,
    revoke_subscription,
    apply_for_vendor, my_shop, user_settings,
    get_staff_list, update_staff_role,
    request_password_reset, verify_reset_code, reset_password,
    verify_email, resend_verification_email,
    delete_account,
)
from rest_framework_simplejwt.views import TokenRefreshView

urlpatterns = [
    path('register/', RegisterView.as_view(), name='register'),
    path('login/', EmailTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('google-login/', google_login, name='google_login'),
    path('checkout-account/', checkout_account, name='checkout_account'),
    path('profile/', UserProfileView.as_view(), name='user_profile'),
    path('settings/', user_settings, name='user_settings'),
    path('token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),

    # Password Reset endpoints
    path('request-password-reset/', request_password_reset, name='request_password_reset'),
    path('verify-reset-code/', verify_reset_code, name='verify_reset_code'),
    path('reset-password/', reset_password, name='reset_password'),

    # Email verification endpoints (gate for newly registered accounts)
    path('verify-email/', verify_email, name='verify_email'),
    path('resend-verification-email/', resend_verification_email, name='resend_verification_email'),

    # Subscription endpoints
    path('subscription/status/', get_subscription_status, name='subscription_status'),
    path('subscription/request/', request_subscription, name='request_subscription'),
    path('subscription/my-subscriptions/', get_my_subscriptions, name='my_subscriptions'),
    path('subscription/<int:subscription_id>/approve/', approve_subscription, name='approve_subscription'),
    path('subscription/<int:subscription_id>/reject/', reject_subscription, name='reject_subscription'),
    path('subscription/<int:subscription_id>/revoke/', revoke_subscription, name='revoke_subscription'),
    path('subscription/<int:subscription_id>/status/', update_subscription_status, name='update_subscription_status'),

    # Finance endpoints
    path('finance/stats/', get_finance_stats, name='finance_stats'),

    # Admin endpoints
    path('admin/subscriptions/', get_all_subscriptions, name='admin_subscriptions'),
    path('admin/stats/', get_admin_stats, name='admin_stats'),
    path('admin/users/', get_all_users, name='admin_users'),
    path('admin/users/<int:user_id>/', admin_user_detail, name='admin_user_detail'),
    path('admin/vendors/', get_all_vendors, name='admin_vendors'),
    # Must stay above the <int:vendor_id> routes — 'bulk-action' isn't an int so
    # the converter wouldn't match it, but keeping it first documents intent.
    path('admin/vendors/bulk-action/', bulk_vendor_action, name='bulk_vendor_action'),
    path('admin/vendors/<int:vendor_id>/approve/', approve_vendor, name='approve_vendor'),
    path('admin/vendors/<int:vendor_id>/toggle-verify/', toggle_vendor_verify, name='toggle_vendor_verify'),
    path('admin/vendors/<int:vendor_id>/toggle-featured/', toggle_vendor_featured, name='toggle_vendor_featured'),
    path('admin/vendors/<int:vendor_id>/', manage_vendor, name='manage_vendor'),

    # Staff management (Admin only)
    path('admin/staff/', get_staff_list, name='staff_list'),
    path('admin/staff/<int:user_id>/role/', update_staff_role, name='update_staff_role'),
    path('admin/users/<int:user_id>/role/', update_staff_role, name='admin_user_role_v2'),

    # Vendor application (customer → vendor upgrade)
    path('vendor/apply/', apply_for_vendor, name='apply_for_vendor'),

    # Vendor shop self-service
    path('vendors/my_shop/', my_shop, name='my_shop'),

    # Account deletion — GDPR / privacy compliance
    path('delete-account/', delete_account, name='delete_account'),
]
