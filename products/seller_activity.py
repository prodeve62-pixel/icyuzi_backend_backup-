"""
Admin "Seller Activity": which shops keep their prices current, which haven't
opened their dashboard in a while, and nudging them.

    GET  /api/admin/seller-activity/          summary + one page of shops
         ?status=all|active|inactive|never|stale|up_to_date|no_products
         ?search=  ?ordering=last_seen|-last_seen|stale|last_price|-last_price  ?page=
    POST /api/admin/seller-activity/remind/   {"shop_ids": [...], "kind": "prices"|"inactive"} → 202

"Seen" is User.last_seen_at — the last signed-in request, written by the auth
layer at most every 15 min (users/auth.py). It covers the vendor dashboard and
the app; last_login can't, because token logins don't update it.

Reminders:
  prices    the same email, rules and claim as the daily price-reminder job
            (products/price_reminders.py): only shops with an out-of-date price,
            at most every PRICE_REMINDER_EVERY_DAYS (14).
  inactive  "we haven't seen you" — new orders waiting, prices to check, a link
            to the dashboard. At most every ACTIVITY_REMINDER_EVERY_DAYS (7) per
            shop, claimed on activity_reminder_sent_at the same way, so two
            admins clicking at once can't email a shop twice.
Both send in a background thread (202), like the Broadcast page.
"""
import threading
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import close_old_connections
from django.db.models import Count, F, Max, Q
from django.utils import timezone
from django.utils.html import escape
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from orders.models import OrderItem
from products.pagination import AdminPagination
from products.price_freshness import aging_cutoff, aging_days
from products.price_reminders import _frontend, send_reminder
from users.models import VendorProfile
from users.permissions import IsAdminRole

ACTIVE_DAYS = 7          # "seen this week"
INACTIVE_DAYS = 30       # "hasn't been back in a month"
MAX_SHOPS_PER_SEND = 500


def activity_every_days():
    return int(getattr(settings, 'ACTIVITY_REMINDER_EVERY_DAYS', 7))


def _annotated(now):
    cutoff = aging_cutoff(now)
    active = Q(user__products__is_active=True)
    stale = active & (Q(user__products__price_confirmed_at__lt=cutoff)
                      | Q(user__products__price_confirmed_at__isnull=True))
    return (
        VendorProfile.objects.select_related('user')
        .annotate(
            product_total=Count('user__products', filter=active, distinct=True),
            stale_total=Count('user__products', filter=stale, distinct=True),
            last_price_at=Max('user__products__price_confirmed_at', filter=active),
            last_product_change=Max('user__products__updated_at'),
        )
    )


def _status_q(name, now):
    seen_week = now - timedelta(days=ACTIVE_DAYS)
    seen_month = now - timedelta(days=INACTIVE_DAYS)
    return {
        'active': Q(user__last_seen_at__gte=seen_week),
        'inactive': Q(user__last_seen_at__lt=seen_month) | Q(user__last_seen_at__isnull=True),
        'never': Q(user__last_seen_at__isnull=True),
        'stale': Q(stale_total__gt=0),
        'up_to_date': Q(product_total__gt=0, stale_total=0),
        'no_products': Q(product_total=0),
    }.get(name)


_ORDERING = {
    'last_seen': [F('user__last_seen_at').asc(nulls_first=True), 'pk'],
    '-last_seen': [F('user__last_seen_at').desc(nulls_last=True), 'pk'],
    'stale': ['-stale_total', 'pk'],
    'last_price': [F('last_price_at').asc(nulls_first=True), 'pk'],
    '-last_price': [F('last_price_at').desc(nulls_last=True), 'pk'],
}


def _days_since(dt, now):
    return (now - dt).days if dt else None


def _row(shop, now):
    user = shop.user
    today = now.date()
    return {
        'id': shop.pk,
        'user_id': user.pk,
        'shop_name': shop.shop_name,
        'handle': shop.handle,
        'email': user.email or '',
        'phone': shop.whatsapp_number or shop.phone_number or getattr(user, 'phone_number', '') or '',
        'profile_image': shop.profile_image.url if shop.profile_image else None,
        'joined_at': shop.created_at,
        'last_seen_at': user.last_seen_at,
        'days_since_seen': _days_since(user.last_seen_at, now),
        'products': shop.product_total,
        'stale_prices': shop.stale_total,
        'last_price_at': shop.last_price_at,
        'days_since_price': _days_since(shop.last_price_at, now),
        'last_product_change': shop.last_product_change,
        'subscription_active': bool(shop.is_approved and shop.subscription_expiry and shop.subscription_expiry >= today),
        'subscription_expiry': shop.subscription_expiry,
        'price_reminder_sent_at': shop.price_reminder_sent_at,
        'activity_reminder_sent_at': shop.activity_reminder_sent_at,
    }


def _summary(qs, now):
    week = now - timedelta(days=ACTIVE_DAYS)
    counts = {key: qs.filter(_status_q(key, now)).count()
              for key in ('active', 'inactive', 'never', 'stale', 'up_to_date', 'no_products')}
    counts['total'] = qs.count()
    counts['prices_updated_this_week'] = qs.filter(last_price_at__gte=week).count()
    counts['aging_days'] = aging_days()
    counts['inactive_days'] = INACTIVE_DAYS
    return counts


@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def seller_activity(request):
    now = timezone.now()
    base = _annotated(now)

    search = (request.query_params.get('search') or '').strip()
    if search:
        base = base.filter(Q(shop_name__icontains=search) | Q(handle__icontains=search)
                           | Q(user__email__icontains=search))

    summary = _summary(base, now)

    qs = base
    status_name = (request.query_params.get('status') or 'all').strip()
    q = _status_q(status_name, now)
    if q is not None:
        qs = qs.filter(q)
    qs = qs.order_by(*_ORDERING.get(request.query_params.get('ordering') or 'last_seen', _ORDERING['last_seen']))

    paginator = AdminPagination()
    paginator.page_size = 25
    page = paginator.paginate_queryset(qs, request)
    response = paginator.get_paginated_response([_row(s, now) for s in page])
    response.data['summary'] = summary
    return response


# ── "We haven't seen you" email ────────────────────────────────────────────

def _activity_cooldown_q(now):
    before = now - timedelta(days=activity_every_days())
    return Q(activity_reminder_sent_at__isnull=True) | Q(activity_reminder_sent_at__lt=before)


def build_activity_reminder(shop, now):
    user = shop.user
    name = shop.shop_name or 'your shop'
    since = user.last_seen_at
    new_orders = 0
    if since:
        new_orders = (OrderItem.objects.filter(product__vendor_id=user.pk, order__created_at__gt=since)
                      .values('order_id').distinct().count())
    cutoff = aging_cutoff(now)
    stale = user.products.filter(is_active=True).filter(
        Q(price_confirmed_at__lt=cutoff) | Q(price_confirmed_at__isnull=True)).count()
    dashboard = f'{_frontend()}/dashboard/vendor'
    days = _days_since(since, now)

    away = (f"You haven't opened your Icyuzi dashboard for {days} days." if days is not None
            else "You haven't opened your Icyuzi dashboard yet.")
    points = []
    if new_orders:
        points.append(f'{new_orders} new order{"s" if new_orders != 1 else ""} since your last visit')
    if stale:
        points.append(f'{stale} price{"s" if stale != 1 else ""} not confirmed in over {aging_days()} days')
    points.append('Keep your products, prices and stock up to date so shoppers can trust your shop')

    subject = f'{name}: your shop on Icyuzi misses you'
    html = (
        '<div style="background:#f5f6f8;padding:24px 12px;font-family:Arial,Helvetica,sans-serif;color:#111">'
        '<div style="max-width:560px;margin:0 auto;background:#fff;border-radius:12px;padding:28px">'
        '<h1 style="font-size:20px;margin:0 0 12px">We haven’t seen you in a while</h1>'
        f'<p style="font-size:15px;margin:0 0 6px">Hello {escape(name)},</p>'
        f'<p style="font-size:15px;margin:0 0 12px">{escape(away)}</p>'
        '<ul style="font-size:15px;margin:0 0 16px;padding-left:20px">'
        + ''.join(f'<li style="margin:4px 0">{escape(p)}</li>' for p in points) +
        '</ul>'
        '<p style="font-size:14px;margin:0 0 16px;color:#555">Muraho! Tumaze iminsi tutakubona ku rubuga rwawe '
        'rwa Icyuzi. Injira urebe ibyo watumijweho kandi wemeze ibiciro byawe.</p>'
        f'<p style="margin:20px 0 0"><a href="{escape(dashboard)}" style="display:inline-block;background:#111;'
        'color:#fff;text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:bold">Open my dashboard</a></p>'
        '<p style="font-size:12px;color:#888;margin:24px 0 0">Icyuzi Market &middot; icyuzi.rw</p>'
        '</div></div>'
    )
    text = (f'Hello {name},\n\n{away}\n\n' + ''.join(f'  - {p}\n' for p in points)
            + f'\nOpen your dashboard: {dashboard}\n\n— Icyuzi Market\n')
    return subject, text, html


def send_activity_reminder(shop, now=None):
    """Claim, build and send. Returns 'sent', 'skipped' or 'failed'."""
    now = now or timezone.now()
    if not shop.user.email:
        return 'skipped'
    previous = shop.activity_reminder_sent_at
    claimed = (VendorProfile.objects.filter(pk=shop.pk).filter(_activity_cooldown_q(now))
               .update(activity_reminder_sent_at=now))
    if not claimed:
        return 'skipped'
    subject, text, html = build_activity_reminder(shop, now)
    msg = EmailMultiAlternatives(subject=subject, body=text, from_email=settings.DEFAULT_FROM_EMAIL,
                                 to=[shop.user.email])
    msg.attach_alternative(html, 'text/html')
    try:
        delivered = msg.send(fail_silently=False) > 0
    except Exception:
        delivered = False
    if not delivered:
        VendorProfile.objects.filter(pk=shop.pk).update(activity_reminder_sent_at=previous)
        return 'failed'
    return 'sent'


def _send_all(kind, shop_ids):
    close_old_connections()
    try:
        sender = send_reminder if kind == 'prices' else send_activity_reminder
        for shop in VendorProfile.objects.filter(pk__in=shop_ids).select_related('user'):
            sender(shop)
    finally:
        close_old_connections()


@api_view(['POST'])
@permission_classes([IsAuthenticated, IsAdminRole])
def seller_activity_remind(request):
    kind = request.data.get('kind')
    if kind not in ('prices', 'inactive'):
        return Response({'kind': 'Use "prices" or "inactive".'}, status=status.HTTP_400_BAD_REQUEST)
    ids = request.data.get('shop_ids')
    if not isinstance(ids, list) or not ids or len(ids) > MAX_SHOPS_PER_SEND:
        return Response({'shop_ids': f'Send a list of 1–{MAX_SHOPS_PER_SEND} shop ids.'},
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        ids = [int(i) for i in ids]
    except (TypeError, ValueError):
        return Response({'shop_ids': 'Shop ids must be numbers.'}, status=status.HTTP_400_BAD_REQUEST)

    now = timezone.now()
    shops = VendorProfile.objects.filter(pk__in=ids).exclude(user__email='').exclude(user__email__isnull=True)
    if kind == 'prices':
        from products.price_reminders import _cooldown_q, _stale_q
        from products.models import Product
        stale_users = Product.objects.filter(_stale_q(now)).values('vendor_id')
        eligible = shops.filter(user_id__in=stale_users).filter(_cooldown_q(now))
    else:
        eligible = shops.filter(_activity_cooldown_q(now))
    eligible_ids = list(eligible.values_list('pk', flat=True))
    skipped = len(set(ids)) - len(eligible_ids)

    if eligible_ids:
        threading.Thread(target=_send_all, args=(kind, eligible_ids), daemon=True).start()
    return Response({
        'kind': kind,
        'queued': len(eligible_ids),
        'skipped': skipped,
        'every_days': activity_every_days() if kind == 'inactive'
        else int(getattr(settings, 'PRICE_REMINDER_EVERY_DAYS', 14)),
    }, status=status.HTTP_202_ACCEPTED)
