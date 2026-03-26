from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.permissions import IsAdminRole
from orders.models import Order
from delivery.models import DeliveryDriver
from .models import AppDownloadRecord


class TrackDownloadView(APIView):
    """
    POST /api/analytics/track-download/  — public.

    Call this when the user taps the app download button.
    Attaches the authenticated user if a valid JWT is present;
    otherwise records the event as Anonymous.
    """
    permission_classes = [AllowAny]
    parser_classes = [JSONParser]

    def post(self, request):
        user = request.user if request.user.is_authenticated else None
        AppDownloadRecord.objects.create(user=user)
        return Response({'message': 'Download recorded.'}, status=status.HTTP_201_CREATED)


class AnalyticsDashboardView(APIView):
    """
    GET /api/admin/analytics/  — admin-only.

    Returns:
        total_downloads        — total AppDownloadRecord rows
        downloaders            — last 50 records (name/email or "Anonymous" + timestamp)
        whatsapp_orders_count  — Order rows where order_source='WHATSAPP'
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        records = AppDownloadRecord.objects.select_related('user')[:50]
        downloaders = []
        for r in records:
            if r.user:
                name = r.user.get_full_name() or r.user.username
                email = r.user.email
                identifier = f'{name} ({email})' if email else name
            else:
                identifier = 'Anonymous'
            downloaders.append({'user': identifier, 'timestamp': r.timestamp})

        return Response({
            'total_downloads': AppDownloadRecord.objects.count(),
            'downloaders': downloaders,
            'whatsapp_orders_count': Order.objects.filter(order_source='WHATSAPP').count(),
            'total_drivers': DeliveryDriver.objects.filter(is_active=True).count(),
            'active_drivers': DeliveryDriver.objects.filter(is_online=True, is_active=True).count(),
        })
