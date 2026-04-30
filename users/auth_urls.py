from django.urls import path
from .views import twofa_generate, twofa_verify_setup, twofa_login, twofa_disable

urlpatterns = [
    path('2fa/generate/', twofa_generate, name='2fa_generate'),
    path('2fa/verify-setup/', twofa_verify_setup, name='2fa_verify_setup'),
    path('2fa/login/', twofa_login, name='2fa_login'),
    path('2fa/disable/', twofa_disable, name='2fa_disable'),
]
