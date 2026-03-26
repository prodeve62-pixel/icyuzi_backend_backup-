from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import OrderViewSet
from .whatsapp_views import TrackWhatsAppOrderView

router = DefaultRouter()
router.register(r'orders', OrderViewSet, basename='order')

urlpatterns = [
    path('', include(router.urls)),
    path('orders/track-whatsapp/', TrackWhatsAppOrderView.as_view(), name='track_whatsapp_order'),
]
