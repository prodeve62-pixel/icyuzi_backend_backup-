from datetime import datetime, time

from django.core.cache import cache
from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.permissions import IsAdminRole
from users.models import VendorProfile
from orders.models import Order, OrderItem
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

    Fires on EVERY page load from EVERY visitor — this used to be a
    direct INSERT per call, which hammered MySQL when the volume was
    tight and stretched the response past Railway's proxy timeout
    (browser then reported a CORS error because no headers came back).

    Now: debounce by (session_key, IP) using the Django cache. The
    first call from a given session/IP within the dedupe window writes
    a SiteVisit row; subsequent calls inside the window return 204 in
    microseconds and never touch the DB.

    The DB write is also wrapped so a slow/dead DB returns 202 instead
    of hanging — visitors should NEVER experience a slow page because
    analytics is degraded.
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [JSONParser]

    # Half-hour dedupe window. Adjust to taste; the goal is roughly one
    # write per unique visitor per 30 min, not per pageview.
    DEDUPE_SECONDS = 30 * 60

    def post(self, request):
        ip = (
            request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
            or request.META.get('REMOTE_ADDR')
            or 'noip'
        )
        try:
            session_key = (request.data.get('session_key') or '').strip()[:40]
        except Exception:
            session_key = ''
        cache_key = f'sv:{session_key or "anon"}:{ip}'

        # Already counted within the window — skip the write entirely.
        if cache.get(cache_key):
            return Response(status=status.HTTP_204_NO_CONTENT)

        # Mark seen FIRST so a slow DB write doesn't lead to duplicate
        # rows when the client retries before the response arrives.
        try:
            cache.set(cache_key, 1, self.DEDUPE_SECONDS)
        except Exception:
            pass  # No cache backend? Just continue — DB write still runs.

        try:
            SiteVisit.objects.create(
                ip_address=ip if ip != 'noip' else None,
                session_key=session_key,
            )
        except Exception:
            # DB unhappy (locked, disk full, etc.) — never block the
            # browser on analytics. Accept the call and move on.
            return Response(status=status.HTTP_202_ACCEPTED)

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
        download_qs = AppDownloadRecord.objects.all()

        if start_dt:
            visit_qs = visit_qs.filter(timestamp__gte=start_dt)
            download_qs = download_qs.filter(timestamp__gte=start_dt)
        if end_dt:
            visit_qs = visit_qs.filter(timestamp__lte=end_dt)
            download_qs = download_qs.filter(timestamp__lte=end_dt)

        # ── Order counts via OrderItem (same path as vendor breakdown) ───────
        # Using OrderItem → Order instead of querying Order directly keeps
        # the timezone handling identical to the per-vendor annotation queries,
        # which prevents the summary totals from diverging from the row sums.
        oi_date_q = Q()
        if start_dt:
            oi_date_q &= Q(order__created_at__gte=start_dt)
        if end_dt:
            oi_date_q &= Q(order__created_at__lte=end_dt)

        def _distinct_orders(extra_q):
            return (
                OrderItem.objects
                .filter(oi_date_q & extra_q)
                .values('order_id')
                .distinct()
                .count()
            )

        total_orders = _distinct_orders(Q(order__order_source__in=['WEBSITE', 'MANUAL']))
        total_whatsapp_orders = _distinct_orders(Q(order__order_source='WHATSAPP'))
        total_whatsapp_button_clicks = (
            VendorProfile.objects.aggregate(total=Sum('whatsapp_order_count'))['total'] or 0
        )
        total_visits = visit_qs.count()
        total_downloads = download_qs.count()

        # ── Vendor performance ──────────────────────────────────────────────
        # Single query: annotate each VendorProfile with system/whatsapp order
        # counts for the date range using the same OrderItem join path.
        date_filter = {}
        if start_dt:
            date_filter['user__products__orderitem__order__created_at__gte'] = start_dt
        if end_dt:
            date_filter['user__products__orderitem__order__created_at__lte'] = end_dt

        vendor_qs = (
            VendorProfile.objects
            .select_related('user')
            .annotate(
                system_orders=Count(
                    'user__products__orderitem__order',
                    filter=Q(
                        user__products__orderitem__order__order_source__in=['WEBSITE', 'MANUAL'],
                        **date_filter,
                    ),
                    distinct=True,
                ),
                whatsapp_orders=Count(
                    'user__products__orderitem__order',
                    filter=Q(
                        user__products__orderitem__order__order_source='WHATSAPP',
                        **date_filter,
                    ),
                    distinct=True,
                ),
            )
            .values(
                'id', 'shop_name', 'whatsapp_order_count',
                'user__first_name', 'user__last_name', 'user__username', 'user__email',
                'system_orders', 'whatsapp_orders',
            )
        )

        vendor_performance = []
        for v in vendor_qs:
            first = (v['user__first_name'] or '').strip()
            last = (v['user__last_name'] or '').strip()
            vendor_name = f'{first} {last}'.strip() or v['user__username'] or ''
            sys_orders = v['system_orders'] or 0
            wa_orders = v['whatsapp_orders'] or 0
            vendor_performance.append({
                'vendor_id': v['id'],
                'shop_name': v['shop_name'],
                'vendor_name': vendor_name,
                'vendor_email': v['user__email'] or '',
                'system_orders': sys_orders,
                'whatsapp_orders': wa_orders,
                'whatsapp_button_clicks': v['whatsapp_order_count'] or 0,
                'total_orders': sys_orders + wa_orders,
            })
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
            'total_orders': total_orders,
            'total_system_orders': total_orders,          # backward-compat alias
            'total_whatsapp_orders': total_whatsapp_orders,
            'total_whatsapp_button_clicks': total_whatsapp_button_clicks,
            'total_drivers': DeliveryDriver.objects.filter(is_active=True).count(),
            'active_drivers': DeliveryDriver.objects.filter(is_online=True, is_active=True).count(),
            'vendor_performance': vendor_performance,
            'downloaders': downloaders,
        })

