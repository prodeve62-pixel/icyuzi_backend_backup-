from datetime import datetime, time

from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.permissions import IsAdminRole
from users.models import VendorProfile
from orders.models import Order
from delivery.models import DeliveryDriver
from .models import AppDownloadRecord, SiteVisit


class TrackDownloadView(APIView):
    """POST /api/analytics/track-download/ — public."""
    permission_classes = [AllowAny]
    parser_classes = [JSONParser]

    def post(self, request):
        user = request.user if request.user.is_authenticated else None
        AppDownloadRecord.objects.create(user=user)
        return Response({'message': 'Download recorded.'}, status=status.HTTP_201_CREATED)


class TrackVisitView(APIView):
    """
    POST /api/analytics/track-visit/ — public, unauthenticated.

    Creates one SiteVisit row per call.  The client should pass either
    an IP address (server-side proxy) or a session key (client-side).
    Both fields are optional — the call still succeeds if neither is sent.
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [JSONParser]

    def post(self, request):
        # Prefer the real IP from a forwarding header, fall back to REMOTE_ADDR
        ip = (
            request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
            or request.META.get('REMOTE_ADDR')
            or None
        )
        session_key = (request.data.get('session_key') or '').strip()[:40]
        SiteVisit.objects.create(ip_address=ip or None, session_key=session_key)
        return Response({'message': 'Visit recorded.'}, status=status.HTTP_201_CREATED)


def _parse_date_range(request):
    """
    Extract start_date / end_date from query params.
    Returns (start_dt, end_dt) as timezone-aware datetimes, or (None, None).
    Accepts YYYY-MM-DD strings.  Returns a 400-friendly error string on bad input.
    """
    start_str = request.query_params.get('start_date', '').strip()
    end_str = request.query_params.get('end_date', '').strip()

    try:
        start_dt = (
            timezone.make_aware(datetime.combine(datetime.strptime(start_str, '%Y-%m-%d'), time.min))
            if start_str else None
        )
        end_dt = (
            timezone.make_aware(datetime.combine(datetime.strptime(end_str, '%Y-%m-%d'), time.max))
            if end_str else None
        )
    except ValueError:
        return None, None, 'Dates must be in YYYY-MM-DD format.'

    return start_dt, end_dt, None


class AnalyticsDashboardView(APIView):
    """
    GET /api/admin/analytics/ — admin-only.

    Query params (both optional):
        start_date  YYYY-MM-DD
        end_date    YYYY-MM-DD

    Response:
        total_visits           — SiteVisit count in range
        total_downloads        — AppDownloadRecord count in range
        total_system_orders    — Orders where order_source in (WEBSITE, MANUAL) in range
        total_whatsapp_orders  — Orders where order_source=WHATSAPP in range
        total_drivers          — active DeliveryDriver count (not date-filtered)
        active_drivers         — currently online active drivers (not date-filtered)
        vendor_performance     — per-vendor order breakdown in range
        downloaders            — last 50 download records
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        start_dt, end_dt, err = _parse_date_range(request)
        if err:
            return Response({'detail': err}, status=status.HTTP_400_BAD_REQUEST)

        # ── Date-range filters ──────────────────────────────────────────────
        visit_qs = SiteVisit.objects.all()
        order_qs = Order.objects.all()
        download_qs = AppDownloadRecord.objects.all()

        if start_dt:
            visit_qs = visit_qs.filter(timestamp__gte=start_dt)
            order_qs = order_qs.filter(created_at__gte=start_dt)
            download_qs = download_qs.filter(timestamp__gte=start_dt)
        if end_dt:
            visit_qs = visit_qs.filter(timestamp__lte=end_dt)
            order_qs = order_qs.filter(created_at__lte=end_dt)
            download_qs = download_qs.filter(timestamp__lte=end_dt)

        # ── Aggregates ──────────────────────────────────────────────────────
        total_visits = visit_qs.count()
        total_downloads = download_qs.count()
        total_system_orders = order_qs.filter(
            order_source__in=['WEBSITE', 'MANUAL']
        ).count()
        total_whatsapp_orders = order_qs.filter(order_source='WHATSAPP').count()
        total_whatsapp_button_clicks = (
            VendorProfile.objects.aggregate(total=Sum('whatsapp_order_count'))['total'] or 0
        )

        # ── Vendor performance ──────────────────────────────────────────────
        # Annotate each VendorProfile with system and whatsapp order counts
        # in the selected date range.  Uses conditional aggregation so both
        # counts come from a single query.
        vendor_qs = VendorProfile.objects.select_related('user').annotate(
            system_orders=Count(
                'user__products__orderitem__order',
                filter=Q(
                    user__products__orderitem__order__order_source__in=['WEBSITE', 'MANUAL'],
                    **({'user__products__orderitem__order__created_at__gte': start_dt} if start_dt else {}),
                    **({'user__products__orderitem__order__created_at__lte': end_dt} if end_dt else {}),
                ),
                distinct=True,
            ),
            whatsapp_orders=Count(
                'user__products__orderitem__order',
                filter=Q(
                    user__products__orderitem__order__order_source='WHATSAPP',
                    **({'user__products__orderitem__order__created_at__gte': start_dt} if start_dt else {}),
                    **({'user__products__orderitem__order__created_at__lte': end_dt} if end_dt else {}),
                ),
                distinct=True,
            ),
        ).values('id', 'shop_name', 'system_orders', 'whatsapp_orders', 'whatsapp_order_count')

        vendor_performance = [
            {
                'vendor_id': v['id'],
                'shop_name': v['shop_name'],
                'system_orders': v['system_orders'],
                'whatsapp_orders': v['whatsapp_orders'],
                'total_orders': v['system_orders'] + v['whatsapp_orders'],
                'whatsapp_button_clicks': v['whatsapp_order_count'] or 0,
            }
            for v in vendor_qs
        ]
        vendor_performance.sort(key=lambda v: v['total_orders'], reverse=True)

        # ── Recent download records (not date-filtered) ─────────────────────
        recent_downloads = AppDownloadRecord.objects.select_related('user').order_by('-timestamp')[:50]
        downloaders = []
        for r in recent_downloads:
            if r.user:
                name = r.user.get_full_name() or r.user.username
                email = r.user.email
                identifier = f'{name} ({email})' if email else name
            else:
                identifier = 'Anonymous'
            downloaders.append({'user': identifier, 'timestamp': r.timestamp})

        return Response({
            'total_visits': total_visits,
            'total_downloads': total_downloads,
            'total_system_orders': total_system_orders,
            'total_whatsapp_orders': total_whatsapp_orders,
            'total_whatsapp_button_clicks': total_whatsapp_button_clicks,
            'total_drivers': DeliveryDriver.objects.filter(is_active=True).count(),
            'active_drivers': DeliveryDriver.objects.filter(is_online=True, is_active=True).count(),
            'vendor_performance': vendor_performance,
            'downloaders': downloaders,
        })
