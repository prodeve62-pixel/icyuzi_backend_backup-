from django.urls import path
from .views import CurrentPriceView, BuySharesView, PortfolioView

urlpatterns = [
    path('shares/current-price/', CurrentPriceView.as_view(), name='share-current-price'),
    path('shares/buy/', BuySharesView.as_view(), name='share-buy'),
    path('shares/portfolio/', PortfolioView.as_view(), name='share-portfolio'),
]
