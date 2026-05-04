from datetime import datetime, time, timedelta

from django.core.cache import cache
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.permissions import IsAdminRole, IsStaffRole
from users.models import VendorProfile
from orders.models import Order, OrderItem
from delivery.models import DeliveryDriver
from products.models import Product, Category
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


def _percentages(rows, total):
    """Attach a percentage field to each row of an aggregation result."""
    if not total:
        for r in rows:
            r['percentage'] = 0.0
        return rows
    for r in rows:
        r['percentage'] = round((r['count'] / total) * 100, 2)
    return rows


class DashboardSummaryView(APIView):
    """
    GET /api/admin/analytics/dashboard-summary/?days=30

    Single high-density payload that powers the New Relic-style admin
    dashboard. Restricted to staff roles. Cached for 5 minutes per
    `days` value to keep the heavy aggregations off the hot path.

    Query params
        days: int, 7..90 (default 30) — window for time series & revenue.

    Response
        kpi_metrics              dict of headline numbers
        time_series_data         list[{date, orders, signups}] — zero-filled
        categorical_distribution {orders_by_status, vendors_by_district,
                                  products_by_category}
        recent_activity          list[{id, status, created_at, total_amount}]
        meta                     {window_start, window_end, days, generated_at}
    """
    permission_classes = [IsAuthenticated, IsStaffRole]

    _CACHE_TTL = 60 * 5

    def get(self, request):
        try:
            days = int(request.query_params.get('days', 30))
        except (TypeError, ValueError):
            return Response({'detail': '`days` must be an integer.'},
                            status=status.HTTP_400_BAD_REQUEST)
        days = max(7, min(days, 90))

        cache_key = f'admin:dashboard-summary:days={days}'
        cached = cache.get(cache_key)
        if cached is not None:
            return Response(cached)

        payload = self._build_payload(days)
        cache.set(cache_key, payload, self._CACHE_TTL)
        return Response(payload)

    # ------------------------------------------------------------------ #
    #  Internals
    # ------------------------------------------------------------------ #
    def _build_payload(self, days):
        from django.contrib.auth import get_user_model
        User = get_user_model()

        end_dt = timezone.now()
        # Window start = midnight `days-1` days ago, so the response covers
        # exactly `days` calendar days including today.
        start_date = (end_dt - timedelta(days=days - 1)).date()
        start_dt = timezone.make_aware(datetime.combine(start_date, time.min))

        # ------------------------------------------------------------- #
        #  1. KPI metrics
        # ------------------------------------------------------------- #
        # Revenue = sum(total_amount) of DELIVERED orders. This avoids
        # double-counting refunded/cancelled orders and matches "money in
        # hand" semantics for cash-on-delivery + paid online orders.
        total_revenue = (
            Order.objects
            .filter(status='DELIVERED')
            .aggregate(s=Sum('total_amount'))['s']
            or 0
        )

        kpi_metrics = {
            'total_active_users': User.objects.filter(is_active=True).count(),
            'total_vendors': VendorProfile.objects.count(),
            'total_revenue': float(total_revenue),
            'pending_orders': Order.objects.filter(status='PENDING').count(),
        }

        # ------------------------------------------------------------- #
        #  2. Time series — orders & signups per day
        # ------------------------------------------------------------- #
        # Orders are counted via the OrderItem→Order join (project rule:
        # see CLAUDE.md "Analytics Counting Pattern") — direct Order
        # filtering on created_at races the timezone boundary.
        order_rows = (
            OrderItem.objects
            .filter(order__created_at__gte=start_dt)
            .annotate(day=TruncDate('order__created_at'))
            .values('day')
            .annotate(orders=Count('order_id', distinct=True))
            .order_by('day')
        )
        orders_by_day = {r['day']: r['orders'] for r in order_rows}

        signup_rows = (
            User.objects
            .filter(date_joined__gte=start_dt)
            .annotate(day=TruncDate('date_joined'))
            .values('day')
            .annotate(signups=Count('id'))
            .order_by('day')
        )
        signups_by_day = {r['day']: r['signups'] for r in signup_rows}

        # Zero-fill the window so the chart never has visual gaps.
        time_series_data = []
        for i in range(days):
            d = start_date + timedelta(days=i)
            time_series_data.append({
                'date': d.isoformat(),
                'orders': orders_by_day.get(d, 0),
                'signups': signups_by_day.get(d, 0),
            })

        # ------------------------------------------------------------- #
        #  3. Categorical distribution
        # ------------------------------------------------------------- #
        status_rows = list(
            Order.objects
            .values('status')
            .annotate(count=Count('id'))
            .order_by('-count')
        )
        orders_by_status_total = sum(r['count'] for r in status_rows)
        orders_by_status = _percentages(
            [{'label': r['status'], 'count': r['count']} for r in status_rows],
            orders_by_status_total,
        )

        district_rows = list(
            VendorProfile.objects
            .filter(district__isnull=False)
            .values('district__name_en')
            .annotate(count=Count('id'))
            .order_by('-count')[:10]
        )
        district_total = sum(r['count'] for r in district_rows)
        vendors_by_district = _percentages(
            [{'label': r['district__name_en'], 'count': r['count']}
             for r in district_rows],
            district_total,
        )

        category_rows = list(
            Product.objects
            .filter(category__isnull=False)
            .values('category__name_en')
            .annotate(count=Count('id'))
            .order_by('-count')[:10]
        )
        category_total = sum(r['count'] for r in category_rows)
        products_by_category = _percentages(
            [{'label': r['category__name_en'], 'count': r['count']}
             for r in category_rows],
            category_total,
        )

        categorical_distribution = {
            'orders_by_status': orders_by_status,
            'vendors_by_district': vendors_by_district,
            'products_by_category': products_by_category,
        }

        # ------------------------------------------------------------- #
        #  4. Recent activity — last 5 orders
        # ------------------------------------------------------------- #
        recent_activity = list(
            Order.objects
            .order_by('-created_at')
            .values('id', 'status', 'created_at', 'total_amount')[:5]
        )
        for r in recent_activity:
            r['created_at'] = r['created_at'].isoformat()
            r['total_amount'] = float(r['total_amount'])

        return {
            'kpi_metrics': kpi_metrics,
            'time_series_data': time_series_data,
            'categorical_distribution': categorical_distribution,
            'recent_activity': recent_activity,
            'meta': {
                'window_start': start_date.isoformat(),
                'window_end': end_dt.date().isoformat(),
                'days': days,
                'generated_at': end_dt.isoformat(),
                'cache_ttl_seconds': self._CACHE_TTL,
            },
        }
