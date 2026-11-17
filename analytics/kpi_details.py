"""
GET /api/admin/dashboard/kpi/<metric>/?start_date=&end_date=[&group_by=]

What the admin sees after clicking a card in the dashboard's KPI strip: the
card's number over time plus the breakdowns that explain it. Same window,
granularity rules and permission (IsAdminRole) as the other dashboard
endpoints, and the same 60 s cache.

Every response has one shape, so the frontend renders any metric with one
component:

    {
      "metric": "orders", "title": "Total Orders", "unit": "count" | "rwf",
      "total": 14, "note": "…" | null,
      "series": {"group_by": "day", "lines": [{"key","label"}],
                 "points": [{"label": "Nov 16", "date": "2026-11-16", "<key>": n, …}]},
      "stats":  [{"label", "value", "unit"?}],                  # small figures
      "breakdowns": [{"title", "unit"?, "rows": [{"label", "value", "sub"?}]}],
      "recent": {"title", "rows": [{"label", "sub", "value", "unit"?}]} | null
    }

Metrics: revenue, orders, system_orders, whatsapp_orders, whatsapp_clicks,
visitors, cloudflare, downloads, active_sellers, new_sellers, active_users.
"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Coalesce, TruncDate, TruncMonth, TruncWeek
from django.utils import timezone
from rest_framework import status as drf_status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from analytics import cloudflare
from analytics.admin_dashboard import (
    _SYSTEM_SOURCES, _as_date, _bucket_label, _buckets, _cached, _parse_group_by,
    _parse_window, _qs_key, _whatsapp_clicks_total,
)
from analytics.models import AppDownloadRecord, SiteVisit
from orders.models import Order, OrderItem
from users.models import VendorProfile, VendorSubscription
from users.permissions import IsAdminRole

User = get_user_model()

_TRUNC = {'day': TruncDate, 'week': TruncWeek, 'month': TruncMonth}
TOP = 10

_STATUS_LABELS = dict(Order.STATUS_CHOICES)
_PAYMENT_LABELS = dict(Order.PAYMENT_METHOD_CHOICES)
_SOURCE_LABELS = dict(Order.ORDER_SOURCE_CHOICES)
_PACKAGE_LABELS = {
    'STANDARD': 'Basic', 'PREMIUM': 'VIP', 'BUSINESS': 'Enterprise',
    'FREE_TRIAL': 'Free trial', 'BASIC': 'Basic (retired)',
}
_ROLE_LABELS = dict(User.ROLE_CHOICES)


# ─── building blocks ─────────────────────────────────────────────────────── #

class _Window:
    def __init__(self, start, end, group_by):
        self.start, self.end, self.group_by = start, end, group_by

    def series(self, lines):
        """lines: [(key, label, qs, date_field, agg)] → series payload with
        every bucket present (gaps are zero)."""
        trunc = _TRUNC[self.group_by]
        values = {}
        for key, _label, qs, field, agg in lines:
            rows = (
                qs.filter(**{f'{field}__gte': self.start, f'{field}__lte': self.end})
                .annotate(b=trunc(field)).values('b').annotate(v=agg).values_list('b', 'v')
            )
            for b, v in rows:
                values.setdefault(_as_date(b), {})[key] = float(v or 0) if not isinstance(v, int) else v
        points = []
        for d in _buckets(self.start.date(), self.end.date(), self.group_by):
            row = {'label': _bucket_label(d, self.group_by), 'date': d.isoformat()}
            for key, *_ in lines:
                row[key] = values.get(d, {}).get(key, 0)
            points.append(row)
        return {
            'group_by': self.group_by,
            'lines': [{'key': k, 'label': lbl} for k, lbl, *_ in lines],
            'points': points,
        }


def _rows(pairs, labels=None, limit=TOP):
    out = []
    for label, value in pairs:
        if label in (None, ''):
            label = '—'
        out.append({'label': (labels or {}).get(label, label), 'value': float(value) if hasattr(value, 'as_tuple') else (value or 0)})
    out.sort(key=lambda r: -r['value'])
    return out[:limit]


def _breakdown(title, rows, unit=None):
    return {'title': title, 'unit': unit, 'rows': rows} if rows else None


def _payload(metric, title, *, total, unit='count', series=None, stats=None,
             breakdowns=None, recent=None, note=None):
    return {
        'metric': metric, 'title': title, 'unit': unit, 'total': total, 'note': note,
        'series': series, 'stats': stats or [],
        'breakdowns': [b for b in (breakdowns or []) if b],
        'recent': recent,
    }


def _when(dt):
    return dt.isoformat() if dt else None


# ─── metrics ─────────────────────────────────────────────────────────────── #

def _revenue(w):
    approved = VendorSubscription.objects.filter(status='APPROVED').annotate(
        paid_at=Coalesce('approved_at', 'created_at'))
    in_window = approved.filter(paid_at__gte=w.start, paid_at__lte=w.end)
    total = int(in_window.aggregate(s=Sum('amount'))['s'] or 0)
    pending = VendorSubscription.objects.filter(status='PENDING')
    by_package = in_window.values('package').annotate(v=Sum('amount'), n=Count('id'))
    recent = in_window.select_related('vendor').order_by('-paid_at')[:10]
    return _payload(
        'revenue', 'Subscription Revenue', unit='rwf', total=total,
        series=w.series([('revenue', 'Revenue (RWF)', approved, 'paid_at', Sum('amount')),
                         ('count', 'Subscriptions', approved, 'paid_at', Count('id'))]),
        stats=[
            {'label': 'Subscriptions paid', 'value': in_window.count()},
            {'label': 'Average payment', 'value': int(total / in_window.count()) if in_window.count() else 0, 'unit': 'rwf'},
            {'label': 'Awaiting approval', 'value': pending.count()},
            {'label': 'Awaiting (RWF)', 'value': int(pending.aggregate(s=Sum('amount'))['s'] or 0), 'unit': 'rwf'},
        ],
        breakdowns=[_breakdown('By plan', [
            {'label': _PACKAGE_LABELS.get(r['package'], r['package']), 'value': int(r['v'] or 0),
             'sub': f"{r['n']} subscription{'s' if r['n'] != 1 else ''}"}
            for r in sorted(by_package, key=lambda r: -(r['v'] or 0))], unit='rwf')],
        recent={'title': 'Latest payments', 'rows': [{
            'label': s.vendor.shop_name, 'sub': f"{_PACKAGE_LABELS.get(s.package, s.package)} · {s.months} mo",
            'value': int(s.amount or 0), 'unit': 'rwf', 'date': _when(s.paid_at)} for s in recent]},
    )


def _orders(w, metric):
    titles = {'orders': 'Total Orders', 'system_orders': 'System Orders', 'whatsapp_orders': 'WhatsApp Orders'}
    orders = Order.objects.all()
    if metric == 'system_orders':
        orders = orders.filter(order_source__in=_SYSTEM_SOURCES)
    elif metric == 'whatsapp_orders':
        orders = orders.filter(order_source='WHATSAPP')
    # Project rule: count orders through OrderItem (see CLAUDE.md).
    items = OrderItem.objects.filter(order__in=orders)
    win_items = items.filter(order__created_at__gte=w.start, order__created_at__lte=w.end)
    order_ids = win_items.values('order_id').distinct()
    win_orders = Order.objects.filter(id__in=order_ids)
    total = order_ids.count()
    value = int(win_orders.exclude(status='CANCELLED').aggregate(s=Sum('total_amount'))['s'] or 0)
    delivered = win_orders.filter(status='DELIVERED').count()

    shops = (win_items.values('product__vendor__vendor_profile__shop_name')
             .annotate(v=Count('order_id', distinct=True)).values_list('product__vendor__vendor_profile__shop_name', 'v'))
    products = (win_items.values('product__name_en')
                .annotate(v=Sum('quantity')).values_list('product__name_en', 'v'))
    recent = win_orders.select_related('customer').order_by('-created_at')[:10]
    return _payload(
        metric, titles[metric], total=total,
        series=w.series([('orders', 'Orders', items, 'order__created_at', Count('order_id', distinct=True))]),
        stats=[
            {'label': 'Order value (excl. cancelled)', 'value': value, 'unit': 'rwf'},
            {'label': 'Average order', 'value': int(value / total) if total else 0, 'unit': 'rwf'},
            {'label': 'Delivered', 'value': delivered},
            {'label': 'Delivery rate', 'value': f'{round(delivered * 100 / total)}%' if total else '—'},
        ],
        breakdowns=[
            _breakdown('By status', _rows(win_orders.values_list('status').annotate(v=Count('id')), _STATUS_LABELS)),
            _breakdown('By source', _rows(win_orders.values_list('order_source').annotate(v=Count('id')), _SOURCE_LABELS))
            if metric == 'orders' else None,
            _breakdown('By payment method', _rows(win_orders.values_list('payment_method').annotate(v=Count('id')), _PAYMENT_LABELS)),
            _breakdown('Top shops', _rows(shops)),
            _breakdown('Top products (units)', _rows(products)),
        ],
        recent={'title': 'Latest orders', 'rows': [{
            'label': f'#{o.id} · {(o.customer.get_full_name() or o.customer.username) if o.customer else (o.guest_name or "Guest")}',
            'sub': _STATUS_LABELS.get(o.status, o.status), 'value': int(o.total_amount or 0), 'unit': 'rwf',
            'date': _when(o.created_at), 'order_id': o.id} for o in recent]},
    )


def _whatsapp_clicks(w):
    shops = (VendorProfile.objects
             .annotate(v=F('whatsapp_clicks') + F('whatsapp_order_count'))
             .filter(v__gt=0).order_by('-v')[:15])
    wa_orders = OrderItem.objects.filter(order__order_source='WHATSAPP')
    return _payload(
        'whatsapp_clicks', 'WhatsApp Clicks', total=_whatsapp_clicks_total(),
        note='Clicks are a running total per shop (no date is stored per click), so they '
             'are not filtered by the date range. The chart shows WhatsApp orders recorded in the range.',
        series=w.series([('orders', 'WhatsApp orders', wa_orders, 'order__created_at', Count('order_id', distinct=True))]),
        stats=[{'label': 'Shops with clicks', 'value': VendorProfile.objects.filter(
            Q(whatsapp_clicks__gt=0) | Q(whatsapp_order_count__gt=0)).count()}],
        breakdowns=[_breakdown('Most-clicked shops', [
            {'label': s.shop_name, 'value': max(int(s.v), 0)} for s in shops])],
    )


def _visitors(w):
    visits = SiteVisit.objects.all()
    win = visits.filter(timestamp__gte=w.start, timestamp__lte=w.end)
    with_id = win.exclude(visitor_id='')
    uniques = (with_id.aggregate(n=Count('visitor_id', distinct=True))['n'] or 0) + win.filter(visitor_id='').count()
    returning = with_id.values('visitor_id').annotate(n=Count('id')).filter(n__gt=1).count()

    def where(host):
        if not host:
            return 'Unknown (before tracking update)'
        return 'Marketplace (icyuzi.rw)' if host in ('icyuzi.rw', 'www.icyuzi.rw') else host

    hosts = {}
    for host, n in win.values_list('host').annotate(v=Count('id')):
        hosts[where(host)] = hosts.get(where(host), 0) + n
    return _payload(
        'visitors', 'Web Visitors', total=uniques,
        note='Unique browsers that opened the site (bots excluded). Visits from before the '
             'tracking update have no browser id, so each of those counts as one visitor.',
        series=w.series([('visits', 'Visits', visits, 'timestamp', Count('id')),
                         ('visitors', 'Unique visitors', visits.exclude(visitor_id=''), 'timestamp',
                          Count('visitor_id', distinct=True))]),
        stats=[
            {'label': 'Visits', 'value': win.count()},
            {'label': 'Returning visitors', 'value': returning},
            {'label': 'Visits per visitor', 'value': round(win.count() / uniques, 2) if uniques else 0},
        ],
        breakdowns=[
            _breakdown('Where they landed (site)', _rows(hosts.items())),
            _breakdown('First page opened', _rows(win.exclude(path='').values_list('path').annotate(v=Count('id')))),
        ],
    )


def _cloudflare(w):
    traffic = cloudflare.fetch_traffic(w.start, w.end)
    details = cloudflare.fetch_details(w.start, w.end)
    if traffic is None and details is None:
        return _payload('cloudflare', 'Cloudflare', total=None,
                        note='Cloudflare analytics is not configured or unreachable '
                             '(CLOUDFLARE_API_TOKEN / CLOUDFLARE_ZONE_ID on the backend).')
    points = []
    for row in (details or {}).get('series', []):
        t = row['t']
        label = t[11:16] if 'T' in t else _bucket_label(timezone.datetime.fromisoformat(t).date(), 'day')
        points.append({'label': label, 'date': t, 'visitors': row['unique_visitors'],
                       'page_views': row['page_views']})
    bots = {'GoogleBot', 'BingBot', 'AppleBot', 'Curl', 'ChromeHeadless', 'Unknown'}
    browsers = (details or {}).get('browsers', [])
    bot_views = sum(b['value'] for b in browsers if b['label'] in bots)
    all_views = sum(b['value'] for b in browsers)
    return _payload(
        'cloudflare', 'Cloudflare', total=(traffic or {}).get('unique_visitors'),
        note="Cloudflare's own count of distinct IP addresses that reached icyuzi.rw and the "
             'shop websites — search-engine bots, link previews and tools included, and phones '
             "sharing a mobile network's IP counted once.",
        series={'group_by': (details or {}).get('granularity', 'daily'),
                'lines': [{'key': 'visitors', 'label': 'Unique IPs'}, {'key': 'page_views', 'label': 'Page views'}],
                'points': points} if points else None,
        stats=[
            {'label': 'Page views', 'value': (traffic or {}).get('page_views', 0)},
            {'label': 'Requests', 'value': (traffic or {}).get('requests', 0)},
            {'label': 'Page views from bots / unidentified', 'value': f'{round(bot_views * 100 / all_views)}%' if all_views else '—'},
        ],
        breakdowns=[
            {**_breakdown('Countries (requests)', (details or {}).get('countries', [])), 'kind': 'country'} if (details or {}).get('countries') else None,
            _breakdown('Browsers & bots (page views)', browsers),
        ],
    )


def _downloads(w):
    qs = AppDownloadRecord.objects.all()
    win = qs.filter(timestamp__gte=w.start, timestamp__lte=w.end)
    return _payload(
        'downloads', 'App Downloads', total=win.count(),
        series=w.series([('downloads', 'Downloads', qs, 'timestamp', Count('id'))]),
        stats=[
            {'label': 'All-time downloads', 'value': qs.count()},
            {'label': 'By signed-in users', 'value': win.exclude(user=None).count()},
            {'label': 'Anonymous', 'value': win.filter(user=None).count()},
        ],
    )


def _active_sellers(w):
    today = timezone.now().date()
    shops = VendorProfile.objects.filter(user__is_active=True)
    paying = shops.filter(is_approved=True, subscription_expiry__gte=today)
    expired = shops.filter(is_approved=True).filter(Q(subscription_expiry__lt=today) | Q(subscription_expiry__isnull=True))
    pending = shops.filter(is_approved=False)
    plans = (VendorSubscription.objects.filter(status='APPROVED', end_date__gte=today, vendor__in=paying)
             .values_list('package').annotate(v=Count('vendor', distinct=True)))
    expiring = paying.filter(subscription_expiry__lte=today + timedelta(days=7)).order_by('subscription_expiry')[:10]
    return _payload(
        'active_sellers', 'Active Sellers', total=shops.count(),
        note='Shops whose owner account is active. Not filtered by the date range — it is the state today.',
        stats=[
            {'label': 'Paid & current', 'value': paying.count()},
            {'label': 'Subscription expired', 'value': expired.count()},
            {'label': 'Not approved yet', 'value': pending.count()},
            {'label': 'Featured', 'value': shops.filter(is_featured=True).count()},
        ],
        breakdowns=[
            _breakdown('Current plans', _rows(plans, _PACKAGE_LABELS)),
            _breakdown('By category', _rows(shops.values_list('category__name_en').annotate(v=Count('id')))),
            _breakdown('By district', _rows(shops.values_list('district__name_en').annotate(v=Count('id')))),
        ],
        recent={'title': 'Subscriptions ending within 7 days', 'rows': [{
            'label': s.shop_name, 'sub': f'ends {s.subscription_expiry:%d %b %Y}', 'value': None,
            'date': None} for s in expiring]} if expiring else None,
    )


def _new_sellers(w):
    qs = VendorProfile.objects.all()
    win = qs.filter(created_at__gte=w.start, created_at__lte=w.end)
    recent = win.select_related('category').order_by('-created_at')[:10]
    return _payload(
        'new_sellers', 'New Sellers', total=win.count(),
        series=w.series([('sellers', 'New shops', qs, 'created_at', Count('id'))]),
        stats=[
            {'label': 'Approved so far', 'value': win.filter(is_approved=True).count()},
            {'label': 'Still pending', 'value': win.filter(is_approved=False).count()},
            {'label': 'Registered by field agents', 'value': win.exclude(onboarded_by=None).count()},
        ],
        breakdowns=[_breakdown('By category', _rows(win.values_list('category__name_en').annotate(v=Count('id'))))],
        recent={'title': 'Newest shops', 'rows': [{
            'label': s.shop_name, 'sub': ('Approved' if s.is_approved else 'Pending') + (f' · {s.category.name_en}' if s.category else ''),
            'value': None, 'date': _when(s.created_at), 'vendor_id': s.id} for s in recent]},
    )


def _active_users(w):
    now = timezone.now()
    users = User.objects.filter(is_active=True)
    seen = users.exclude(last_seen_at=None)
    return _payload(
        'active_users', 'Active Users', total=users.count(),
        note='Accounts that are not deactivated. "Seen" is the last signed-in visit.',
        series=w.series([('users', 'New accounts', User.objects.all(), 'date_joined', Count('id'))]),
        stats=[
            {'label': 'New accounts in range', 'value': User.objects.filter(date_joined__gte=w.start, date_joined__lte=w.end).count()},
            {'label': 'Seen in last 24 h', 'value': seen.filter(last_seen_at__gte=now - timedelta(days=1)).count()},
            {'label': 'Seen in last 7 days', 'value': seen.filter(last_seen_at__gte=now - timedelta(days=7)).count()},
            {'label': 'Seen in last 30 days', 'value': seen.filter(last_seen_at__gte=now - timedelta(days=30)).count()},
        ],
        breakdowns=[
            _breakdown('By role', _rows(users.values_list('role').annotate(v=Count('id')), _ROLE_LABELS)),
            _breakdown('Email verified', _rows([('Verified', users.filter(is_verified=True).count()),
                                                ('Not verified', users.filter(is_verified=False).count())])),
        ],
    )


_METRICS = {
    'revenue': _revenue,
    'orders': lambda w: _orders(w, 'orders'),
    'system_orders': lambda w: _orders(w, 'system_orders'),
    'whatsapp_orders': lambda w: _orders(w, 'whatsapp_orders'),
    'whatsapp_clicks': _whatsapp_clicks,
    'visitors': _visitors,
    'cloudflare': _cloudflare,
    'downloads': _downloads,
    'active_sellers': _active_sellers,
    'new_sellers': _new_sellers,
    'active_users': _active_users,
}


@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def kpi_detail(request, metric):
    build = _METRICS.get(metric)
    if build is None:
        return Response({'detail': f'Unknown metric. Expected one of: {", ".join(_METRICS)}.'},
                        status=drf_status.HTTP_404_NOT_FOUND)
    start, end, _ps, _pe, err = _parse_window(request)
    if err:
        return err
    w = _Window(start, end, _parse_group_by(request, start, end))
    return _cached(_qs_key(request, f'kpi:{metric}'), lambda: build(w))
