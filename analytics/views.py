from datetime import datetime, time
import re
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


def _async_create_visit(ip, session_key, visitor_id='', host='', path=''):
    """Write SiteVisit on a daemon thread so the request never blocks
    on MySQL. Each thread owns its own connection."""
    try:
        SiteVisit.objects.create(
            ip_address=ip if ip and ip != 'noip' else None,
            session_key=session_key,
            visitor_id=visitor_id,
            host=host,
            path=path,
        )
    except Exception:
        pass  # Analytics is non-critical — never propagate.
    finally:
        try:
            _db_connection.close()
        except Exception:
            pass


# The browser's anonymous id (crypto.randomUUID() or a fallback) — never
# trust it beyond "looks like an id".
_VISITOR_ID_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')

# Crawlers that run JavaScript (Googlebot renders pages, so it fires the
# beacon). Not exhaustive — Cloudflare's own bot score is the real filter —
# but it keeps the obvious ones out of "visitors".
_BOT_UA_RE = re.compile(
    r'bot|crawl|spider|slurp|headless|lighthouse|pagespeed|preview|facebookexternalhit|'
    r'whatsapp|telegram|bingpreview|python-requests|curl|wget|httpclient|monitor|uptime',
    re.IGNORECASE,
)


def _clip(value, length):
    return str(value or '').strip()[:length]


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
        # A bot's visit is not a visitor. 204 so a crawler sees nothing odd.
        if _BOT_UA_RE.search(request.META.get('HTTP_USER_AGENT', '') or ''):
            return Response(status=status.HTTP_204_NO_CONTENT)

        ip = (
            request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
            or request.META.get('REMOTE_ADDR')
            or 'noip'
        )
        data = request.data if isinstance(request.data, dict) else {}
        session_key = _clip(data.get('session_key'), 40)
        visitor_id = _clip(data.get('visitor_id'), 64)
        if not _VISITOR_ID_RE.match(visitor_id):
            visitor_id = ''
        host = _clip(data.get('host'), 100).lower()
        path = _clip(data.get('path'), 255)

        # Dedupe per BROWSER when it sent its id. Keying on the IP alone
        # counted a whole mobile network as one visitor: Rwandan carriers put
        # thousands of phones behind a handful of public IPs (CGNAT), so the
        # dashboard showed a fraction of the people Cloudflare saw.
        cache_key = f'sv:v:{visitor_id}' if visitor_id else f'sv:{session_key or "anon"}:{ip}'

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
                args=(ip, session_key, visitor_id, host, path),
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

    Live "today (and after)" badge counts for the admin sidebar. Every
    badge counts items that arrived since the start of the current day in
    Rwanda (Africa/Kigali), clamped forward to the moment the admin last
    opened that section — so opening a section clears its badge, and it
    then only counts items arriving afterwards. Counts reset each new day.

    Badges:
        users         — new user signups
        products       — new products that have at least one image
        vendors        — new stores still pending approval (is_approved=False)
        orders         — new orders
        finance        — new still-unapproved (PENDING) subscriptions
        drivers        — new drivers

    Optional query params (ISO-8601) — the timestamp the section was last
    opened: users_since, products_since, vendors_since, orders_since,
    finance_since, drivers_since.
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        from zoneinfo import ZoneInfo
        from django.contrib.auth import get_user_model
        from products.models import Product
        from users.models import VendorSubscription
        User = get_user_model()

        # Start of "today" in Rwanda, regardless of the server's UTC clock.
        kigali = ZoneInfo('Africa/Kigali')
        start_of_today = timezone.now().astimezone(kigali).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        def since(key):
            """Effective lower bound = max(start of today, last-opened)."""
            raw = request.query_params.get(key)
            dt = parse_datetime(raw) if raw else None
            if dt and timezone.is_naive(dt):
                dt = timezone.make_aware(dt, ZoneInfo('UTC'))
            return dt if (dt and dt > start_of_today) else start_of_today

        new_users = User.objects.filter(
            date_joined__gt=since('users_since')
        ).count()
        new_products = Product.objects.filter(
            created_at__gt=since('products_since'),
            images__isnull=False,
        ).distinct().count()
        new_vendors = VendorProfile.objects.filter(
            is_approved=False,
            created_at__gt=since('vendors_since'),
        ).count()
        new_orders = Order.objects.filter(
            created_at__gt=since('orders_since')
        ).count()
        new_subscriptions = VendorSubscription.objects.filter(
            status='PENDING',
            created_at__gt=since('finance_since'),
        ).count()
        new_drivers = DeliveryDriver.objects.filter(
            created_at__gt=since('drivers_since')
        ).count()

        return Response({
            'users': new_users,
            'products': new_products,
            'vendors': new_vendors,
            'orders': new_orders,
            'finance': new_subscriptions,
            'drivers': new_drivers,
            'server_time': timezone.now().isoformat(),
        })


class PlatformStatsView(APIView):
    """Headline totals for the public About page.

    GET /api/analytics/platform-stats/ — public and unauthenticated.

    This deliberately counts EVERY vendor and EVERY product, including shops
    whose subscription has lapsed and shops still waiting on approval.
    ``_public_shop_q()`` answers "what may a shopper browse?"; this answers
    "how big is the platform?", and they are not the same question. Running
    the About page off the browse-filtered endpoints understated the
    marketplace — the page advertised 59 sellers when far more had signed up.

    Only aggregate numbers are returned, never rows, so counting shops that
    are hidden from the catalogue does not expose them. Do not add a list
    endpoint alongside this one.
    """
    permission_classes = [AllowAny]

    CACHE_KEY = 'platform_stats_v1'
    CACHE_TTL = 300  # 5 minutes — a public page, and the numbers move slowly.

    def get(self, request):
        cached = cache.get(self.CACHE_KEY)
        if cached is not None:
            return Response(cached)

        from products.models import Product

        vendors = VendorProfile.objects.count()
        products = Product.objects.count()
        districts = (
            VendorProfile.objects
            .filter(district__isnull=False)
            .values('district_id')
            .distinct()
            .count()
        )

        payload = {
            'vendors': vendors,
            'products': products,
            'districts': districts,
        }
        cache.set(self.CACHE_KEY, payload, self.CACHE_TTL)
        return Response(payload)
