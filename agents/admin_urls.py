from django.urls import path
from .admin_views import admin_agent_list, admin_agent_detail, admin_agent_payout

urlpatterns = [
    path('agents/', admin_agent_list, name='admin_agent_list'),
    path('agents/<int:agent_id>/', admin_agent_detail, name='admin_agent_detail'),
    path('agents/<int:agent_id>/payout/', admin_agent_payout, name='admin_agent_payout'),
]
