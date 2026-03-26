from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import OrderViewSet
from .whatsapp_views import TrackWhatsAppOrderView

router = DefaultRouter()
router.register(r'orders', OrderViewSet, basename='order')

urlpatterns = [
    # Explicit paths MUST come before include(router.urls).
    # The router generates orders/<pk>/ which matches any string (including
    # "track-whatsapp"), so if the router is listed first it will swallow
    # this URL and TrackWhatsAppOrderView will never be reached.
    path('orders/track-whatsapp/', TrackWhatsAppOrderView.as_view(), name='track_whatsapp_order'),
    path('', include(router.urls)),
]
