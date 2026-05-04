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


def _pct_change(curr, prev):
    """Percent change of curr vs prev. Returns None when prev is 0 so the
    frontend can render '—' rather than a misleading '+∞%'."""
    if prev in (0, None):
        return None
    return round(((curr - prev) / prev) * 100, 2)


class DashboardStatsView(APIView):
    """
    GET /api/admin/dashboard-stats/

    Heavy single-payload admin dashboard. 15-min cache. Admin-role only.

    Sections
        top_kpis              dict[name -> {value, change_pct}]
                              change_pct compares last 7d vs the prior 7d
        charts.sales_over_time         [{date, system_orders, whatsapp_orders}]
        charts.orders_by_source        [{label, count, percentage}]
        charts.order_status_distribution [{label, count, percentage}]
        tables.latest_vendors          5 most recent vendor signups
        tables.top_vendors_by_revenue  top 5 by DELIVERED revenue
        tables.top_selling_products    top 5 by units sold
        operational_metrics.finance    revenue / pending payments / payouts
        operational_metrics.support    placeholder (no support app yet)
        operational_metrics.moderation reports + blocked vendors + reviews
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    _CACHE_TTL = 60 * 15
    _CACHE_KEY = 'admin:dashboard-stats:v1'

    def get(self, request):
        cached = cache.get(self._CACHE_KEY)
        if cached is not None:
            return Response(cached)
        payload = self._build_payload()
        cache.set(self._CACHE_KEY, payload, self._CACHE_TTL)
        return Response(payload)

    # ------------------------------------------------------------------ #
    def _build_payload(self):
        from django.contrib.auth import get_user_model
        from django.db.models import F, DecimalField
        from django.db.models.functions import Coalesce
        User = get_user_model()

        now = timezone.now()
        end_date = now.date()
        # Last 7 days: end_date - 6 .. end_date  (inclusive, 7 calendar days)
        curr_start_date = end_date - timedelta(days=6)
        prev_start_date = end_date - timedelta(days=13)
        prev_end_date = end_date - timedelta(days=7)

        curr_start = timezone.make_aware(datetime.combine(curr_start_date, time.min))
        prev_start = timezone.make_aware(datetime.combine(prev_start_date, time.min))
        prev_end = timezone.make_aware(datetime.combine(prev_end_date, time.max))

        # ------------------------------------------------------------- #
        #  Helpers
        # ------------------------------------------------------------- #
        def _orders_in(window_start, window_end=None, source=None):
            """Distinct order count via OrderItem (project rule)."""
            q = Q(order__created_at__gte=window_start)
            if window_end is not None:
                q &= Q(order__created_at__lte=window_end)
            if source == 'SYSTEM':
                q &= Q(order__order_source__in=['WEBSITE', 'MANUAL'])
            elif source is not None:
                q &= Q(order__order_source=source)
            return (OrderItem.objects.filter(q)
                    .values('order_id').distinct().count())

        def _revenue_in(window_start, window_end=None):
            q = Q(status='DELIVERED', created_at__gte=window_start)
            if window_end is not None:
                q &= Q(created_at__lte=window_end)
            return float(
                Order.objects.filter(q).aggregate(s=Sum('total_amount'))['s']
                or 0
            )

        # ------------------------------------------------------------- #
        #  1. top_kpis (current 7d + delta vs prior 7d)
        # ------------------------------------------------------------- #
        kpi_specs = [
            ('total_revenue',
             _revenue_in(curr_start),
             _revenue_in(prev_start, prev_end)),
            ('total_orders',
             _orders_in(curr_start),
             _orders_in(prev_start, prev_end)),
            ('system_orders',
             _orders_in(curr_start, source='SYSTEM'),
             _orders_in(prev_start, prev_end, source='SYSTEM')),
            ('whatsapp_orders',
             _orders_in(curr_start, source='WHATSAPP'),
             _orders_in(prev_start, prev_end, source='WHATSAPP')),
            ('whatsapp_clicks',
             VendorProfile.objects.aggregate(s=Sum('whatsapp_order_count'))['s'] or 0,
             None),  # not date-trackable — running total
            ('active_vendors',
             VendorProfile.objects.filter(
                 is_approved=True,
                 subscription_expiry__gte=end_date,
             ).count(),
             None),
            ('new_vendors',
             VendorProfile.objects.filter(created_at__gte=curr_start).count(),
             VendorProfile.objects.filter(
                 created_at__gte=prev_start, created_at__lte=prev_end
             ).count()),
            ('active_users',
             User.objects.filter(is_active=True).count(),
             None),
        ]
        top_kpis = {
            name: {'value': curr, 'change_pct': _pct_change(curr, prev)}
            for (name, curr, prev) in kpi_specs
        }

        # ------------------------------------------------------------- #
        #  2. charts.sales_over_time (system + whatsapp per day, 7 days)
        # ------------------------------------------------------------- #
        sales_rows = (
            OrderItem.objects
            .filter(order__created_at__gte=curr_start)
            .annotate(day=TruncDate('order__created_at'))
            .values('day')
            .annotate(
                system_orders=Count(
                    'order_id',
                    filter=Q(order__order_source__in=['WEBSITE', 'MANUAL']),
                    distinct=True,
                ),
                whatsapp_orders=Count(
                    'order_id',
                    filter=Q(order__order_source='WHATSAPP'),
                    distinct=True,
                ),
            )
            .order_by('day')
        )
        by_day = {r['day']: r for r in sales_rows}
        sales_over_time = []
        for i in range(7):
            d = curr_start_date + timedelta(days=i)
            row = by_day.get(d, {})
            sales_over_time.append({
                'date': d.strftime('%b %d'),
                'system_orders': row.get('system_orders', 0) or 0,
                'whatsapp_orders': row.get('whatsapp_orders', 0) or 0,
            })

        # 2b. orders_by_source (all-time)
        source_rows = list(
            Order.objects.values('order_source')
            .annotate(count=Count('id')).order_by('-count')
        )
        src_total = sum(r['count'] for r in source_rows)
        orders_by_source = _percentages(
            [{'label': r['order_source'], 'count': r['count']} for r in source_rows],
            src_total,
        )

        # 2c. order_status_distribution (all-time)
        status_rows = list(
            Order.objects.values('status')
            .annotate(count=Count('id')).order_by('-count')
        )
        status_total = sum(r['count'] for r in status_rows)
        order_status_distribution = _percentages(
            [{'label': r['status'], 'count': r['count']} for r in status_rows],
            status_total,
        )

        # ------------------------------------------------------------- #
        #  3. tables
        # ------------------------------------------------------------- #
        # 3a. Latest 5 vendors
        latest_vendors = []
        for v in (VendorProfile.objects
                  .select_related('user', 'category', 'district', 'province')
                  .order_by('-created_at')[:5]):
            latest_vendors.append({
                'id': v.id,
                'name': v.shop_name,
                'owner': v.user.get_full_name() or v.user.username,
                'category': getattr(v.category, 'name_en', None),
                'location': (
                    f'{v.district.name_en}, {v.province.name_en}'
                    if v.district and v.province else None
                ),
                'joined_date': v.created_at.date().isoformat(),
            })

        # 3b. Top 5 vendors by DELIVERED-order revenue.
        # OrderItem.price is the at-purchase unit price; sum quantity*price.
        top_vendor_rows = (
            VendorProfile.objects
            .annotate(
                revenue=Coalesce(
                    Sum(
                        F('user__products__orderitem__price') *
                        F('user__products__orderitem__quantity'),
                        filter=Q(user__products__orderitem__order__status='DELIVERED'),
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    ),
                    0,
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
                orders_count=Count(
                    'user__products__orderitem__order',
                    filter=Q(user__products__orderitem__order__status='DELIVERED'),
                    distinct=True,
                ),
            )
            .values('id', 'shop_name', 'revenue', 'orders_count')
            .order_by('-revenue')[:5]
        )
        top_vendors_by_revenue = [
            {
                'vendor_id': r['id'],
                'shop_name': r['shop_name'],
                'revenue': float(r['revenue'] or 0),
                'delivered_orders': r['orders_count'],
            }
            for r in top_vendor_rows
        ]

        # 3c. Top 5 selling products (by units sold across DELIVERED orders)
        product_rows = (
            OrderItem.objects
            .filter(order__status='DELIVERED')
            .values('product_id', 'product__name_en')
            .annotate(
                units_sold=Sum('quantity'),
                revenue=Sum(F('price') * F('quantity'),
                            output_field=DecimalField(max_digits=14, decimal_places=2)),
                order_count=Count('order_id', distinct=True),
            )
            .order_by('-units_sold')[:5]
        )
        top_selling_products = [
            {
                'product_id': r['product_id'],
                'name': r['product__name_en'],
                'units_sold': r['units_sold'] or 0,
                'revenue': float(r['revenue'] or 0),
                'order_count': r['order_count'],
            }
            for r in product_rows
        ]

        # ------------------------------------------------------------- #
        #  4. operational_metrics
        # ------------------------------------------------------------- #
        # Finance: lifetime revenue + pending payment count.
        # Commission rate is configurable via settings.PLATFORM_COMMISSION_RATE
        # (decimal, e.g. 0.05). If unset, commission_earned defaults to 0
        # and the entire revenue is treated as a vendor payout.
        from django.conf import settings as _dj_settings
        lifetime_revenue = float(
            Order.objects.filter(status='DELIVERED')
            .aggregate(s=Sum('total_amount'))['s'] or 0
        )
        pending_payments = Order.objects.filter(payment_status='PENDING').count()
        commission_rate = float(getattr(_dj_settings, 'PLATFORM_COMMISSION_RATE', 0) or 0)
        commission_earned = round(lifetime_revenue * commission_rate, 2)
        vendor_payouts = round(lifetime_revenue - commission_earned, 2)

        # Reports app — moderation queue.
        try:
            from reports.models import Report
            reported_products = Report.objects.filter(
                product__isnull=False, status='PENDING'
            ).count()
        except Exception:
            reported_products = 0

        operational_metrics = {
            'finance': {
                'total_revenue': lifetime_revenue,
                'pending_payments': pending_payments,
                'vendor_payouts': vendor_payouts,
                'commission_earned': commission_earned,
                'commission_rate': commission_rate,
            },
            'support': {
                # No support-ticket app exists yet. Keys returned with zero
                # values so the frontend can wire the UI now and the values
                # will populate once a Ticket model lands.
                'open_tickets': 0,
                'resolved_tickets': 0,
                'avg_response_time_hours': None,
            },
            'moderation': {
                'reported_products': reported_products,
                # No is_blocked field on VendorProfile; treat deactivated
                # user accounts as the closest equivalent.
                'blocked_vendors': VendorProfile.objects.filter(
                    user__is_active=False
                ).count(),
                # Review model has no moderation status — return 0 until
                # a `status`/`is_approved` field is added.
                'pending_reviews': 0,
            },
        }

        return {
            'top_kpis': top_kpis,
            'charts': {
                'sales_over_time': sales_over_time,
                'orders_by_source': orders_by_source,
                'order_status_distribution': order_status_distribution,
            },
            'tables': {
                'latest_vendors': latest_vendors,
                'top_vendors_by_revenue': top_vendors_by_revenue,
                'top_selling_products': top_selling_products,
            },
            'operational_metrics': operational_metrics,
            'meta': {
                'window_start': curr_start_date.isoformat(),
                'window_end': end_date.isoformat(),
                'previous_window_start': prev_start_date.isoformat(),
                'previous_window_end': prev_end_date.isoformat(),
                'generated_at': now.isoformat(),
                'cache_ttl_seconds': self._CACHE_TTL,
            },
        }
