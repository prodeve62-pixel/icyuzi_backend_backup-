from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    DeliveryDriverViewSet, DeliveryViewSet, DeliveryRatingViewSet,
    DeliveryDashboardView
)

router = DefaultRouter()
router.register(r'drivers', DeliveryDriverViewSet, basename='driver')
router.register(r'deliveries', DeliveryViewSet, basename='delivery')
router.register(r'ratings', DeliveryRatingViewSet, basename='rating')

urlpatterns = [
    path('', include(router.urls)),
    path('dashboard/', DeliveryDashboardView.as_view(), name='delivery-dashboard'),
]
