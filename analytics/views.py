from datetime import datetime, time
import threading

from django.core.cache import cache
from django.db import connection as _db_connection
from django.db.models import Count, Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime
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


def _async_create_visit(ip, session_key):
    """Write SiteVisit on a daemon thread so the request never blocks
    on MySQL. Each thread owns its own connection."""
    try:
        SiteVisit.objects.create(
            ip_address=ip if ip and ip != 'noip' else None,
            session_key=session_key,
        )
    except Exception:
        pass  # Analytics is non-critical — never propagate.
    finally:
        try:
            _db_connection.close()
        except Exception:
            pass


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

    ALL writes happen on a daemon thread; the response returns in
    microseconds regardless of MySQL health. This is what stopped
    gunicorn workers from dying on `track-visit` once the DB got slow.
    A cache-backed dedupe per (session_key, IP) for 30 min keeps even
    the daemon-thread write load down.
    """
    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [JSONParser]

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

        # Cache fast path — most calls hit this branch.
        if cache.get(cache_key):
            return Response(status=status.HTTP_204_NO_CONTENT)

        try:
            cache.set(cache_key, 1, self.DEDUPE_SECONDS)
        except Exception:
            pass

        # Spawn a thread, return immediately. NEVER block the worker
        # on the DB write even when MySQL is fast — the response time
        # is constant.
        try:
            threading.Thread(
                target=_async_create_visit,
                args=(ip, session_key),
                daemon=True,
            ).start()
        except Exception:
            pass
        return Response(status=status.HTTP_202_ACCEPTED)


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



class SidebarCountsView(APIView):
    """
    GET /api/admin/sidebar-counts/

    Live badge counts for the admin sidebar. Two flavours of count:

      * "New since seen" — users, products, drivers. The frontend passes
        the timestamp it last opened each section (ISO-8601) via the
        <key>_since query params; the badge then reflects rows created
        after that moment and clears once the admin opens the section.
        When a param is omitted the count is 0 (baseline), so badges only
        start counting from the first poll rather than showing the entire
        historical total.

      * "Work queue" — vendors / subscriptions / orders. These reflect the
        outstanding backlog awaiting admin action (pending approvals /
        pending orders) regardless of when the section was last opened.

    Optional query params (ISO-8601):
        users_since, products_since, drivers_since
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        from django.contrib.auth import get_user_model
        from products.models import Product
        from users.models import VendorSubscription
        User = get_user_model()

        def parse_since(key):
            raw = request.query_params.get(key)
            if not raw:
                return None
            dt = parse_datetime(raw)
            if dt and timezone.is_naive(dt):
                dt = timezone.make_aware(dt, timezone.get_current_timezone())
            return dt

        users_since = parse_since('users_since')
        products_since = parse_since('products_since')
        drivers_since = parse_since('drivers_since')

        new_users = (
            User.objects.filter(date_joined__gt=users_since).count()
            if users_since else 0
        )
        new_products = (
            Product.objects.filter(created_at__gt=products_since).count()
            if products_since else 0
        )
        new_drivers = (
            DeliveryDriver.objects.filter(created_at__gt=drivers_since).count()
            if drivers_since else 0
        )

        pending_vendors = VendorProfile.objects.filter(is_approved=False).count()
        pending_subscriptions = VendorSubscription.objects.filter(status='PENDING').count()
        pending_orders = Order.objects.filter(status='PENDING').count()

        return Response({
            'users': new_users,
            'products': new_products,
            'drivers': new_drivers,
            'vendors': pending_vendors,
            'subscriptions': pending_subscriptions,
            'orders': pending_orders,
            'server_time': timezone.now().isoformat(),
        })
