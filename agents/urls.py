from django.urls import path
from .views import territories, today_territories, vendors, agent_dashboard, agent_earnings, sign_contract

urlpatterns = [
    # Territory: GET lists today's agent claims, POST claims a new one.
    # Both singular and plural paths are supported for frontend compatibility.
    path('territory/', territories, name='agent_territory'),
    path('territory/today/', today_territories, name='agent_territory_today'),
    path('territories/', territories, name='agent_territories'),
    path('territories/today/', today_territories, name='agent_territories_today'),

    # Vendors: GET lists agent's onboarded vendors, POST registers a new one.
    path('vendors/', vendors, name='agent_vendors'),

    # Earnings breakdown with commission math.
    path('earnings/', agent_earnings, name='agent_earnings'),

    # Full dashboard summary (territories + vendors + earnings).
    path('dashboard/', agent_dashboard, name='agent_dashboard'),

    # Digital contract signing.
    path('contract/sign/', sign_contract, name='agent_contract_sign'),
]
