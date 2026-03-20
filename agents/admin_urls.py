from django.urls import path
from .admin_views import (
    admin_agent_list, admin_agent_detail, admin_agent_payout,
    admin_vendor_list, admin_grant_trial,
)

urlpatterns = [
    # Field Agent management
    path('agents/', admin_agent_list, name='admin_agent_list'),
    path('agents/<int:agent_id>/', admin_agent_detail, name='admin_agent_detail'),
    path('agents/<int:agent_id>/payout/', admin_agent_payout, name='admin_agent_payout'),

    # Vendor listing (with ?status=inactive filter for trial dropdown)
    path('vendors/', admin_vendor_list, name='admin_vendor_list'),

    # Free trial grant
    path('subscriptions/grant-trial/', admin_grant_trial, name='admin_grant_trial'),
]
