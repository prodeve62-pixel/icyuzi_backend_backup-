from django.urls import path
from .views import claim_territory, today_territories, vendors, agent_dashboard, agent_earnings

urlpatterns = [
    # Territory endpoints (singular and plural aliases for frontend compatibility)
    path('territory/', claim_territory, name='agent_claim_territory'),
    path('territory/today/', today_territories, name='agent_today_territories'),
    path('territories/', claim_territory, name='agent_claim_territory_plural'),
    path('territories/today/', today_territories, name='agent_today_territories_plural'),

    # Vendors: GET to list, POST to register
    path('vendors/', vendors, name='agent_vendors'),

    # Earnings breakdown
    path('earnings/', agent_earnings, name='agent_earnings'),

    # Full dashboard summary
    path('dashboard/', agent_dashboard, name='agent_dashboard'),
]
