from django.urls import path
from .views import claim_territory, today_territories, register_vendor, agent_dashboard

urlpatterns = [
    path('territory/', claim_territory, name='agent_claim_territory'),
    path('territory/today/', today_territories, name='agent_today_territories'),
    path('vendors/', register_vendor, name='agent_register_vendor'),
    path('dashboard/', agent_dashboard, name='agent_dashboard'),
]
