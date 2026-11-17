"""
Admin dashboard endpoints under /api/admin/dashboard/.

Implements the contract in BACKEND_ADMIN_DASHBOARD_SPEC.md:
- 10 endpoints powering the redesigned /dashboard/admin page
- IsAdminRole only (ADMIN role + superuser)
- All monetary values in whole RWF (no decimals)
- change_pct = ((curr - prev) / prev) * 100, rounded to 1 dp; null when prev=0
- 60-second cache per endpoint, keyed by query params
"""

from datetime import datetime, time, timedelta

from django.conf import settings as dj_settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import Count, DecimalField, F, Q, Sum
from django.db.models.functions import Coalesce, TruncDate, TruncMonth, TruncWeek
from django.utils import timezone
from rest_framework import status as drf_status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from delivery.models import DeliveryDriver
from orders.models import Order, OrderItem
from users.models import VendorProfile, VendorSubscription
from users.permissions import IsAdminRole
from analytics.cloudflare import fetch_traffic as fetch_cloudflare_traffic
from analytics.models import SiteVisit, AppDownloadRecord

User = get_user_model()

_CACHE_TTL = 60  # spec: "TTL ≈ 60s"

# In-progress order statuses are bucketed under "Pending" for the donut so the
# three buckets sum to total_orders, matching the spec example math.
_PENDING_STATUSES = ['PENDING', 'CONFIRMED', 'PROCESSING', 'SHIPPED']
_SYSTEM_SOURCES = ['WEBSITE', 'MANUAL']


# ─── helpers ─────────────────────────────────────────────────────────────── #

def _parse_window(request, *, required=True):
    """Returns (curr_start, curr_end, prev_start, prev_end, err_response)."""
    start_str = (request.query_params.get('start_date') or '').strip()
    end_str = (request.query_params.get('end_date') or '').strip()

    if not start_str or not end_str:
        if required:
            return None, None, None, None, Response(
                {'detail': 'start_date and end_date are required (YYYY-MM-DD).'},
                status=drf_status.HTTP_400_BAD_REQUEST,
            )
        end_d = timezone.now().date()
        start_d = end_d - timedelta(days=6)
    else:
        try:
            start_d = datetime.strptime(start_str, '%Y-%m-%d').date()
            end_d = datetime.strptime(end_str, '%Y-%m-%d').date()
        except ValueError:
            return None, None, None, None, Response(
                {'detail': 'Dates must be YYYY-MM-DD.'},
                status=drf_status.HTTP_400_BAD_REQUEST,
            )

    if end_d < start_d:
        return None, None, None, None, Response(
            {'detail': 'end_date must be >= start_date.'},
            status=drf_status.HTTP_400_BAD_REQUEST,
        )

    days = (end_d - start_d).days + 1
    prev_end_d = start_d - timedelta(days=1)
    prev_start_d = prev_end_d - timedelta(days=days - 1)

    curr_start = timezone.make_aware(datetime.combine(start_d, time.min))
    curr_end = timezone.make_aware(datetime.combine(end_d, time.max))
    prev_start = timezone.make_aware(datetime.combine(prev_start_d, time.min))
    prev_end = timezone.make_aware(datetime.combine(prev_end_d, time.max))
    return curr_start, curr_end, prev_start, prev_end, None


def _pct_change(curr, prev):
    """Period-over-period change %. Returns None when prev is 0/None — the UI
    hides the delta line on null."""
    if not prev:
        return None
    return round(((curr - prev) / prev) * 100, 1)


def _cached(key, build_fn):
    """Read-through cache helper for the heavy aggregation paths."""
    cached = cache.get(key)
    if cached is not None:
        return Response(cached)
    payload = build_fn()
    cache.set(key, payload, _CACHE_TTL)
    return Response(payload)


def _qs_key(request, prefix):
    return f'{prefix}:{request.META.get("QUERY_STRING", "")}'


def _revenue_in(start, end):
    """Whole-RWF revenue from DELIVERED orders in the window."""
    return int(
        Order.objects
        .filter(status='DELIVERED', created_at__gte=start, created_at__lte=end)
        .aggregate(s=Sum('total_amount'))['s'] or 0
    )


def _subscription_revenue_in(start, end):
    """
    Whole-RWF subscription revenue in the window.

    Mirrors the Subscriptions admin page (users/views.py) — sums APPROVED
    VendorSubscription rows and uses approved_at when available, falling
    back to created_at for legacy rows where approved_at is null.
    """
    in_window = (
        Q(approved_at__gte=start, approved_at__lte=end)
        | Q(approved_at__isnull=True, created_at__gte=start, created_at__lte=end)
    )
    return int(
        VendorSubscription.objects
        .filter(in_window, status='APPROVED')
        .aggregate(s=Sum('amount'))['s'] or 0
    )


def _visits_in(start, end):
    """SiteVisit rows in the window — visits (a browser counts again after
    30 minutes away)."""
    return SiteVisit.objects.filter(
        timestamp__gte=start, timestamp__lte=end,
    ).count()


def _unique_visitors_in(start, end):
    """Distinct browsers in the window.

    Each browser keeps one random visitor_id, so this is people (well,
    devices), not IP addresses. Rows from before visitor_id existed have ''
    and each counts as one — the closest those old rows can get.
    """
    qs = SiteVisit.objects.filter(timestamp__gte=start, timestamp__lte=end)
    with_id = (
        qs.exclude(visitor_id='')
        .aggregate(n=Count('visitor_id', distinct=True))['n'] or 0
    )
    return with_id + qs.filter(visitor_id='').count()


def _downloads_in(start, end):
    """AppDownloadRecord count (Android APK downloads) in the window."""
    return AppDownloadRecord.objects.filter(
        timestamp__gte=start, timestamp__lte=end,
    ).count()


def _whatsapp_clicks_total():
    """
    Lifetime WhatsApp engagement across all vendors.

    Sums BOTH counters on VendorProfile so we capture every tap regardless
    of where it was tracked (product/order page vs. vendor profile). Coerces
    to int and clamps at zero to defend against the rare negative-counter
    drift that produced the `-1` value seen on the dashboard.
    """
    agg = VendorProfile.objects.aggregate(
        clicks=Sum('whatsapp_clicks'),
        orders=Sum('whatsapp_order_count'),
    )
    total = (agg.get('clicks') or 0) + (agg.get('orders') or 0)
    return max(int(total), 0)


_TRUNC_BY_GROUP = {'day': TruncDate, 'week': TruncWeek, 'month': TruncMonth}
_GROUP_ORDER = ['day', 'week', 'month']
# Above this, a line chart is unreadable and the payload is pointless — the
# granularity is stepped down (day → week → month) until it fits.
_MAX_BUCKETS = 120


def _bucket_count(start_d, end_d, group_by):
    days = (end_d - start_d).days + 1
    if group_by == 'week':
        return days // 7 + 1
    if group_by == 'month':
        return (end_d.year - start_d.year) * 12 + (end_d.month - start_d.month) + 1
    return days


def _parse_group_by(request, curr_start, curr_end):
    """
    Chart granularity: 'day' | 'week' | 'month'.

    The caller's choice is honoured unless the window is long enough that it
    would blow past _MAX_BUCKETS, in which case we coarsen it. Anything
    unrecognised (including 'auto') starts at 'day' and coarsens the same way,
    so a 12-month range returns ~52 weekly points instead of 365 daily ones.
    """
    requested = (request.query_params.get('group_by') or '').strip().lower()
    idx = _GROUP_ORDER.index(requested) if requested in _GROUP_ORDER else 0
    start_d, end_d = curr_start.date(), curr_end.date()
    while idx < len(_GROUP_ORDER) - 1 and _bucket_count(start_d, end_d, _GROUP_ORDER[idx]) > _MAX_BUCKETS:
        idx += 1
    return _GROUP_ORDER[idx]


def _as_date(value):
    """TruncWeek/TruncMonth hand back datetimes; TruncDate hands back dates."""
    return value.date() if hasattr(value, 'date') else value


def _buckets(start_d, end_d, group_by):
    """Every bucket start in the window, so gaps render as zeroes."""
    if group_by == 'month':
        cur = start_d.replace(day=1)
        while cur <= end_d:
            yield cur
            cur = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
        return
    if group_by == 'week':
        cur = start_d - timedelta(days=start_d.weekday())  # Monday, like TruncWeek
        while cur <= end_d:
            yield cur
            cur += timedelta(days=7)
        return
    cur = start_d
    while cur <= end_d:
        yield cur
        cur += timedelta(days=1)


def _bucket_label(d, group_by):
    if group_by == 'month':
        return d.strftime('%b %Y')
    if group_by == 'week':
        return d.strftime('%d %b')
    return d.strftime('%b %d')


def _orders_in(start, end, *, source=None):
    """Distinct order count via OrderItem (project rule: see CLAUDE.md
    Analytics Counting Pattern)."""
    q = Q(order__created_at__gte=start, order__created_at__lte=end)
    if source == 'system':
        q &= Q(order__order_source__in=_SYSTEM_SOURCES)
    elif source == 'whatsapp':
        q &= Q(order__order_source='WHATSAPP')
    return OrderItem.objects.filter(q).values('order_id').distinct().count()


# ─── 1. /overview/ ──────────────────────────────────────────────────────── #

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def dashboard_overview(request):
    curr_start, curr_end, prev_start, prev_end, err = _parse_window(request)
    if err:
        return err

    def build():
        # Total revenue = approved VendorSubscription amounts in the window,
        # matching the Subscriptions/Finance page total.
        curr_revenue = _subscription_revenue_in(curr_start, curr_end)
        prev_revenue = _subscription_revenue_in(prev_start, prev_end)

        curr_total = _orders_in(curr_start, curr_end)
        prev_total = _orders_in(prev_start, prev_end)
        curr_sys = _orders_in(curr_start, curr_end, source='system')
        prev_sys = _orders_in(prev_start, prev_end, source='system')
        curr_wa = _orders_in(curr_start, curr_end, source='whatsapp')
        prev_wa = _orders_in(prev_start, prev_end, source='whatsapp')

        # whatsapp_clicks lives on VendorProfile as a running counter — we
        # cannot slice it by date without a per-event log. Return the
        # combined lifetime sum (clicks + order taps), clamped to zero.
        wa_clicks = _whatsapp_clicks_total()

        # Web visitors — date-filtered SiteVisit count.
        curr_visitors = _unique_visitors_in(curr_start, curr_end)
        prev_visitors = _unique_visitors_in(prev_start, prev_end)
        curr_visits = _visits_in(curr_start, curr_end)
        prev_visits = _visits_in(prev_start, prev_end)

        # App downloads — date-filtered AppDownloadRecord count.
        curr_downloads = _downloads_in(curr_start, curr_end)
        prev_downloads = _downloads_in(prev_start, prev_end)

        new_vendors_curr = VendorProfile.objects.filter(
            created_at__gte=curr_start, created_at__lte=curr_end).count()
        new_vendors_prev = VendorProfile.objects.filter(
            created_at__gte=prev_start, created_at__lte=prev_end).count()

        new_users_curr = User.objects.filter(
            date_joined__gte=curr_start, date_joined__lte=curr_end).count()
        new_users_prev = User.objects.filter(
            date_joined__gte=prev_start, date_joined__lte=prev_end).count()

        # State counts — no historical snapshot, so change_pct stays null.
        active_vendors = VendorProfile.objects.filter(user__is_active=True).count()
        active_users = User.objects.filter(is_active=True).count()

        return {
            'total_revenue': curr_revenue,
            'total_revenue_change': _pct_change(curr_revenue, prev_revenue),

            'total_orders': curr_total,
            'total_orders_change': _pct_change(curr_total, prev_total),

            'system_orders': curr_sys,
            'system_orders_change': _pct_change(curr_sys, prev_sys),

            'whatsapp_orders': curr_wa,
            'whatsapp_orders_change': _pct_change(curr_wa, prev_wa),

            'whatsapp_clicks': wa_clicks,
            'whatsapp_clicks_change': None,

            'whatsapp_conversion_change': None,

            # Unique browsers (was: raw rows, deduped per IP — see TrackVisitView).
            'web_visitors': curr_visitors,
            'web_visitors_change': _pct_change(curr_visitors, prev_visitors),
            'web_visits': curr_visits,
            'web_visits_change': _pct_change(curr_visits, prev_visits),

            # Cloudflare's count for the same window (None when not configured
            # or unreachable) — every IP that hit the zone, bots included.
            'cloudflare': fetch_cloudflare_traffic(curr_start, curr_end),

            'app_downloads': curr_downloads,
            'app_downloads_change': _pct_change(curr_downloads, prev_downloads),

            'active_vendors': active_vendors,
            'active_vendors_change': None,

            'new_vendors': new_vendors_curr,
            'new_vendors_change': _pct_change(new_vendors_curr, new_vendors_prev),

            'active_users': active_users,
            'active_users_change': None,

            'new_users': new_users_curr,
            'new_users_change': _pct_change(new_users_curr, new_users_prev),
        }

    return _cached(_qs_key(request, 'admin:dash:overview'), build)


# ─── 2. /timeseries/ ────────────────────────────────────────────────────── #

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def dashboard_timeseries(request):
    curr_start, curr_end, _, _, err = _parse_window(request)
    if err:
        return err

    group_by = _parse_group_by(request, curr_start, curr_end)
    trunc = _TRUNC_BY_GROUP[group_by]

    def build():
        order_rows = (
            OrderItem.objects.filter(
                order__created_at__gte=curr_start,
                order__created_at__lte=curr_end,
            )
            .annotate(day=trunc('order__created_at'))
            .values('day')
            .annotate(
                system_orders=Count(
                    'order_id',
                    filter=Q(order__order_source__in=_SYSTEM_SOURCES),
                    distinct=True,
                ),
                whatsapp_orders=Count(
                    'order_id',
                    filter=Q(order__order_source='WHATSAPP'),
                    distinct=True,
                ),
            )
        )
        by_day = {_as_date(r['day']): r for r in order_rows}

        user_rows = (
            User.objects
            .filter(date_joined__gte=curr_start, date_joined__lte=curr_end)
            .annotate(day=trunc('date_joined'))
            .values('day')
            .annotate(c=Count('id'))
        )
        users_by_day = {_as_date(r['day']): r['c'] for r in user_rows}

        out = []
        for d in _buckets(curr_start.date(), curr_end.date(), group_by):
            row = by_day.get(d) or {}
            out.append({
                'date': _bucket_label(d, group_by),
                'system_orders': row.get('system_orders', 0) or 0,
                'whatsapp_orders': row.get('whatsapp_orders', 0) or 0,
                # No per-day click model — return 0 so the chart renders a flat
                # line rather than disappearing entirely.
                'whatsapp_clicks': 0,
                'new_users': users_by_day.get(d, 0),
            })
        return out

    return _cached(_qs_key(request, 'admin:dash:timeseries'), build)


# ─── 3. /order-status/ ──────────────────────────────────────────────────── #

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def dashboard_order_status(request):
    curr_start, curr_end, _, _, err = _parse_window(request)
    if err:
        return err

    def build():
        qs = Order.objects.filter(
            created_at__gte=curr_start, created_at__lte=curr_end)
        return [
            {'status': 'Pending',
             'count': qs.filter(status__in=_PENDING_STATUSES).count()},
            {'status': 'Completed',
             'count': qs.filter(status='DELIVERED').count()},
            {'status': 'Cancelled',
             'count': qs.filter(status='CANCELLED').count()},
        ]

    return _cached(_qs_key(request, 'admin:dash:order_status'), build)


# ─── 4. /recent-vendors/ ────────────────────────────────────────────────── #

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def dashboard_recent_vendors(request):
    try:
        limit = max(1, min(int(request.query_params.get('limit', 5)), 50))
    except (TypeError, ValueError):
        limit = 5

    def build():
        vendors = (
            VendorProfile.objects
            .select_related('user', 'category', 'district')
            .order_by('-user__date_joined')[:limit]
        )
        out = []
        for v in vendors:
            full = f'{v.user.first_name} {v.user.last_name}'.strip() or v.user.username
            joined = (
                v.user.date_joined.strftime('%b %d, %Y')
                if v.user.date_joined else '—'
            )
            out.append({
                'id': v.id,
                'name': v.shop_name or full,
                'category': getattr(v.category, 'name_en', None) or '—',
                'location': getattr(v.district, 'name_en', None) or '—',
                'joinedOn': joined,
            })
        return out

    return _cached(_qs_key(request, 'admin:dash:recent_vendors'), build)


# ─── 5. /top-vendors/ ───────────────────────────────────────────────────── #

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def dashboard_top_vendors(request):
    curr_start, curr_end, _, _, err = _parse_window(request)
    if err:
        return err
    try:
        limit = max(1, min(int(request.query_params.get('limit', 5)), 50))
    except (TypeError, ValueError):
        limit = 5

    def build():
        rows = (
            VendorProfile.objects
            .annotate(
                revenue=Coalesce(
                    Sum(
                        F('user__products__orderitem__price') *
                        F('user__products__orderitem__quantity'),
                        filter=Q(
                            user__products__orderitem__order__status='DELIVERED',
                            user__products__orderitem__order__created_at__gte=curr_start,
                            user__products__orderitem__order__created_at__lte=curr_end,
                        ),
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    ),
                    0,
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
            )
            .values('id', 'shop_name', 'revenue')
            .order_by('-revenue')[:limit]
        )
        return [
            {'id': r['id'], 'name': r['shop_name'], 'revenue': int(r['revenue'] or 0)}
            for r in rows
        ]

    return _cached(_qs_key(request, 'admin:dash:top_vendors'), build)


# ─── 6. /top-products/ ──────────────────────────────────────────────────── #

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def dashboard_top_products(request):
    curr_start, curr_end, _, _, err = _parse_window(request)
    if err:
        return err
    try:
        limit = max(1, min(int(request.query_params.get('limit', 5)), 50))
    except (TypeError, ValueError):
        limit = 5

    def build():
        rows = (
            OrderItem.objects.filter(
                order__status='DELIVERED',
                order__created_at__gte=curr_start,
                order__created_at__lte=curr_end,
            )
            .values('product_id', 'product__name_en')
            .annotate(
                orders=Sum('quantity'),
                revenue=Sum(
                    F('price') * F('quantity'),
                    output_field=DecimalField(max_digits=14, decimal_places=2),
                ),
            )
            .order_by('-revenue')[:limit]
        )
        return [
            {
                'id': r['product_id'],
                'name': r['product__name_en'],
                'orders': r['orders'] or 0,
                'revenue': int(r['revenue'] or 0),
            }
            for r in rows
        ]

    return _cached(_qs_key(request, 'admin:dash:top_products'), build)


# ─── 7. /drivers/ ───────────────────────────────────────────────────────── #

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def dashboard_drivers(request):
    def build():
        active = DeliveryDriver.objects.filter(
            is_active=True, is_online=True).count()
        in_delivery = Order.objects.filter(
            status__in=['PROCESSING', 'SHIPPED']).count()

        # No explicit dispatch/delivery timestamps — use Order.updated_at as a
        # proxy for delivery completion. Average over DELIVERED orders.
        delta_seconds = (
            Order.objects.filter(status='DELIVERED')
            .annotate(span=F('updated_at') - F('created_at'))
            .values_list('span', flat=True)
        )
        deltas = [d.total_seconds() / 3600 for d in delta_seconds if d]
        if deltas:
            avg_h = sum(deltas) / len(deltas)
            if avg_h < 1:
                avg_str = f'{int(round(avg_h * 60))} min'
            else:
                avg_str = f'{round(avg_h, 1)} hrs'
        else:
            avg_str = '—'

        return {
            'active_drivers': active,
            'active_drivers_change': None,
            'orders_in_delivery': in_delivery,
            'orders_in_delivery_change': None,
            'avg_delivery_time': avg_str,
            'avg_delivery_time_change': None,
        }

    return _cached('admin:dash:drivers', build)


# ─── 8. /finance/ ───────────────────────────────────────────────────────── #

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def dashboard_finance(request):
    curr_start, curr_end, prev_start, prev_end, err = _parse_window(request)
    if err:
        return err

    def build():
        rate = float(getattr(dj_settings, 'PLATFORM_COMMISSION_RATE', 0) or 0)

        def pending(s, e):
            return int(
                Order.objects.filter(
                    payment_status='PENDING',
                    created_at__gte=s, created_at__lte=e,
                ).aggregate(x=Sum('total_amount'))['x'] or 0
            )

        curr_rev = _revenue_in(curr_start, curr_end)
        prev_rev = _revenue_in(prev_start, prev_end)
        curr_pend = pending(curr_start, curr_end)
        prev_pend = pending(prev_start, prev_end)
        curr_comm = int(curr_rev * rate)
        prev_comm = int(prev_rev * rate)
        curr_pay = curr_rev - curr_comm
        prev_pay = prev_rev - prev_comm

        return {
            'total_revenue': curr_rev,
            'total_revenue_change': _pct_change(curr_rev, prev_rev),
            'pending_payments': curr_pend,
            'pending_payments_change': _pct_change(curr_pend, prev_pend),
            'vendor_payouts': curr_pay,
            'vendor_payouts_change': _pct_change(curr_pay, prev_pay),
            'commission_earned': curr_comm,
            'commission_earned_change': _pct_change(curr_comm, prev_comm),
        }

    return _cached(_qs_key(request, 'admin:dash:finance'), build)


# ─── 9. /support/ ───────────────────────────────────────────────────────── #

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def dashboard_support(request):
    """Support overview card — pulls live counts from the `support` app."""
    from django.db.models import Avg, F, ExpressionWrapper, DurationField
    from support.models import SupportTicket, SupportTicketRating

    now = timezone.now()
    last_30 = now - timedelta(days=30)
    prev_30 = now - timedelta(days=60)

    def pct_change(curr, prev):
        if not prev:
            return None
        return round(((curr - prev) / prev) * 100, 1)

    open_now = SupportTicket.objects.filter(status__in=['OPEN', 'IN_PROGRESS']).count()
    open_prev = SupportTicket.objects.filter(
        status__in=['OPEN', 'IN_PROGRESS'], created_at__lt=last_30
    ).count()

    resolved_30 = SupportTicket.objects.filter(
        status__in=['RESOLVED', 'CLOSED'], resolved_at__gte=last_30
    ).count()
    resolved_prev = SupportTicket.objects.filter(
        status__in=['RESOLVED', 'CLOSED'], resolved_at__gte=prev_30, resolved_at__lt=last_30
    ).count()

    responded_qs = SupportTicket.objects.filter(
        first_response_at__isnull=False, created_at__gte=last_30
    ).annotate(
        response_delta=ExpressionWrapper(F('first_response_at') - F('created_at'), output_field=DurationField())
    )
    avg_resp = responded_qs.aggregate(avg=Avg('response_delta')).get('avg')
    avg_hours = round(avg_resp.total_seconds() / 3600, 1) if avg_resp else None

    responded_prev_qs = SupportTicket.objects.filter(
        first_response_at__isnull=False, created_at__gte=prev_30, created_at__lt=last_30
    ).annotate(
        response_delta=ExpressionWrapper(F('first_response_at') - F('created_at'), output_field=DurationField())
    )
    avg_resp_prev = responded_prev_qs.aggregate(avg=Avg('response_delta')).get('avg')
    avg_hours_prev = round(avg_resp_prev.total_seconds() / 3600, 1) if avg_resp_prev else None

    csat = SupportTicketRating.objects.filter(created_at__gte=last_30).aggregate(avg=Avg('score')).get('avg')
    csat_prev = SupportTicketRating.objects.filter(
        created_at__gte=prev_30, created_at__lt=last_30
    ).aggregate(avg=Avg('score')).get('avg')

    return Response({
        'open_tickets': open_now,
        'open_tickets_change': pct_change(open_now, open_prev),
        'resolved_tickets': resolved_30,
        'resolved_tickets_change': pct_change(resolved_30, resolved_prev),
        'avg_response_time': avg_hours,           # hours
        'avg_response_time_change': pct_change(avg_hours or 0, avg_hours_prev or 0) if avg_hours_prev else None,
        'csat_score': round(float(csat), 2) if csat is not None else None,
        'csat_score_change': pct_change(float(csat or 0), float(csat_prev or 0)) if csat_prev else None,
    })


# ─── 10. /moderation/ ───────────────────────────────────────────────────── #

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def dashboard_moderation(request):
    def build():
        try:
            from reports.models import Report
            reported = Report.objects.filter(
                product__isnull=False, status='PENDING').count()
            flagged_users = (
                Report.objects
                .filter(reporter__isnull=False)
                .values('reporter').distinct().count()
            )
        except Exception:
            reported = 0
            flagged_users = 0

        return {
            'reported_products': reported,
            'blocked_vendors': VendorProfile.objects.filter(
                user__is_active=False).count(),
            'flagged_users': flagged_users,
            # No moderation status on Review yet — return 0 per spec
            'pending_reviews': 0,
        }

    return _cached('admin:dash:moderation', build)
