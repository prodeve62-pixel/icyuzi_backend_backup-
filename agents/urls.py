from django.urls import path
from . import application_views
from .views import (
    territories, today_territories, vendors, agent_dashboard, agent_earnings, sign_contract,
    TerritoryListView, TerritoryDetailView,
    ShopVisitListView, ShopVisitDetailView,
)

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

    # Territory definitions (admin CRUD, agent read-only).
    path('territories-list/', TerritoryListView.as_view(), name='territory_list'),
    path('territories-list/<int:pk>/', TerritoryDetailView.as_view(), name='territory_detail'),

    # Shop visits (agent logs + status tracking).
    path('shop-visits/', ShopVisitListView.as_view(), name='shop_visit_list'),
    path('shop-visits/<int:pk>/', ShopVisitDetailView.as_view(), name='shop_visit_detail'),

    # Field agent recruitment: public application submit + agent referral dashboard.
    path('apply/', application_views.submit_application, name='agent-apply'),
    path('referral/dashboard/', application_views.agent_referral_dashboard, name='agent-referral-dashboard'),
]
