from django.urls import path
from .views import (
    twofa_generate, twofa_verify_setup, twofa_login, twofa_disable,
    csrf_token, CookieTokenRefreshView, LogoutView,
)

urlpatterns = [
    path('2fa/generate/', twofa_generate, name='2fa_generate'),
    path('2fa/verify-setup/', twofa_verify_setup, name='2fa_verify_setup'),
    path('2fa/login/', twofa_login, name='2fa_login'),
    path('2fa/disable/', twofa_disable, name='2fa_disable'),

    # Cookie-auth endpoints (Phase 1)
    path('csrf/', csrf_token, name='csrf_token'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('token/refresh/', CookieTokenRefreshView.as_view(), name='cookie_token_refresh'),
]
