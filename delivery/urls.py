from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    DeliveryDriverViewSet, DeliveryViewSet, DeliveryRatingViewSet,
    DeliveryDashboardView,
    AvailableDriversView, MyTasksView, ToggleStatusView, DriverMeView,
    VendorDriverRosterView, NearbyDriversView,
    register_driver, my_driver_profile, delivery_by_order,
)

router = DefaultRouter()
router.register(r'drivers', DeliveryDriverViewSet, basename='driver')
router.register(r'deliveries', DeliveryViewSet, basename='delivery')
router.register(r'ratings', DeliveryRatingViewSet, basename='rating')

urlpatterns = [
    # Explicit paths before router to avoid pk-pattern shadowing
    # Public driver self-registration. MUST come before the router's
    # /drivers/ routes so DefaultRouter doesn't shadow this URL.
    path('drivers/register/',  register_driver,                 name='driver-register'),
    # Driver self-profile and availability toggle.
    path('drivers/me/',        DriverMeView.as_view(),          name='driver-me'),
    # Logged-in driver fetches their own profile (is_approved + documents).
    path('my-driver/',         my_driver_profile,               name='my-driver'),
    # Customer fetches the delivery row attached to one of their orders.
    path('by-order/<int:order_id>/', delivery_by_order,          name='delivery-by-order'),
    # Vendor-facing nearby-drivers matchmaker. GET with ?lat=&lng=&radius=.
    path('nearby-drivers/',    NearbyDriversView.as_view(),     name='nearby-drivers'),
    path('available-drivers/', AvailableDriversView.as_view(), name='available-drivers'),
    # Permissive driver roster — every authenticated vendor sees the full list,
    # regardless of subscription tier or whether drivers have coordinates set.
    path('vendor-roster/',     VendorDriverRosterView.as_view(), name='vendor-driver-roster'),
    path('my-tasks/',          MyTasksView.as_view(),          name='driver-my-tasks'),
    path('toggle-status/',     ToggleStatusView.as_view(),     name='driver-toggle-status'),
    path('dashboard/',         DeliveryDashboardView.as_view(), name='delivery-dashboard'),
    path('', include(router.urls)),
]
