from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    DeliveryDriverViewSet, DeliveryViewSet, DeliveryRatingViewSet,
    DeliveryDashboardView,
    AvailableDriversView, MyTasksView, ToggleStatusView, VendorDriverRosterView,
)

router = DefaultRouter()
router.register(r'drivers', DeliveryDriverViewSet, basename='driver')
router.register(r'deliveries', DeliveryViewSet, basename='delivery')
router.register(r'ratings', DeliveryRatingViewSet, basename='rating')

urlpatterns = [
    # Explicit paths before router to avoid pk-pattern shadowing
    path('available-drivers/', AvailableDriversView.as_view(), name='available-drivers'),
    # Permissive driver roster — every authenticated vendor sees the full list,
    # regardless of subscription tier or whether drivers have coordinates set.
    path('vendor-roster/',     VendorDriverRosterView.as_view(), name='vendor-driver-roster'),
    path('my-tasks/',          MyTasksView.as_view(),          name='driver-my-tasks'),
    path('toggle-status/',     ToggleStatusView.as_view(),     name='driver-toggle-status'),
    path('dashboard/',         DeliveryDashboardView.as_view(), name='delivery-dashboard'),
    path('', include(router.urls)),
]
