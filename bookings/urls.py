from rest_framework.routers import DefaultRouter

from .views import ServiceBookingViewSet

router = DefaultRouter()
router.register(r'service-bookings', ServiceBookingViewSet, basename='service-booking')

urlpatterns = router.urls
