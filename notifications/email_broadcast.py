"""
Admin Email Broadcast — multi-campaign email sender for vendor audiences.

POST /api/admin/broadcast/email/

The email loop runs in a daemon thread so the HTTP response is returned
immediately (202 Accepted + queued count).  This avoids Railway's 30-second
timeout even when sending to hundreds of vendors.

Campaign types
--------------
standard           Plain text/HTML email to the target group
shop_links         Per-vendor email with their personalised shop URL
performance_report Per-vendor HTML report with view counts, top products,
                   order stats, and WhatsApp click metrics
"""

import threading
from datetime import datetime, time as dt_time

from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives
from django.db.models import Count, Q, Sum
from django.template.loader import render_to_string
from django.utils import timezone
from django.conf import settings

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.models import VendorProfile
from users.permissions import IsAdminRole
from products.models import Product
from orders.models import OrderItem

User = get_user_model()

FRONTEND_URL = getattr(settings, 'FRONTEND_URL', 'https://www.icyuzi.rw')

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_date(date_str):
    """Parse 'YYYY-MM-DD' → timezone-aware datetime or None."""
    if not date_str:
        return None
    try:
        dt = datetime.strptime(date_str.strip(), '%Y-%m-%d')
        return timezone.make_aware(datetime.combine(dt, dt_time.min))
    except ValueError:
        return None


def _vendor_queryset(target_group, vendor_ids):
    """
    Return a VendorProfile queryset for the target audience.

    target_group values
    -------------------
    ALL_VENDORS  every active vendor account (default)
    ACTIVE       vendors with a live paid subscription OR within the
                 24-hour automatic trial window (mirrors _public_shop_q)
    EXPIRED      vendors whose subscription has lapsed AND are no longer
                 within the 24-hour automatic trial window — i.e. shops
                 that are not visible to the public and need to renew

    vendor_ids (list[int] | None) — when provided, restricts to those vendors
    regardless of target_group.
    """
    from datetime import timedelta as _td

    qs = VendorProfile.objects.select_related('user').filter(
        user__is_active=True,
        user__role='VENDOR',
    )
    if vendor_ids:
        return qs.filter(pk__in=vendor_ids)

    today = timezone.now().date()
    grace_cutoff = timezone.now() - _td(hours=24)

    if target_group == 'ACTIVE':
        qs = qs.filter(
            Q(is_approved=True, subscription_expiry__gte=today) |
            Q(is_approved=False, created_at__gte=grace_cutoff)
        )
    elif target_group == 'EXPIRED':
        # NOT (active or trial) — must own a subscription_expiry that has
        # lapsed, OR be approved without an expiry, OR be unapproved past
        # the 24h trial window. Inverting the active/trial Q matches
        # billing_status='Expired' from VendorProfileSerializer.
        active_or_trial = (
            Q(is_approved=True, subscription_expiry__gte=today) |
            Q(is_approved=False, created_at__gte=grace_cutoff)
        )
        qs = qs.exclude(active_or_trial)
    # target_group == 'ALL_VENDORS' → no extra filter
    return qs


def _build_order_counts(vendor_user_ids, start_dt, end_dt):
    """
    Return two dicts mapping User.id → count, built with a single DB query each.
    Avoids N+1 by pre-aggregating across all vendors before the email loop.
    """
    date_q = Q()
    if start_dt:
        date_q &= Q(order__created_at__gte=start_dt)
    if end_dt:
        date_q &= Q(order__created_at__lte=end_dt)

    base_qs = (
        OrderItem.objects
        .filter(date_q, product__vendor_id__in=vendor_user_ids)
        .values('product__vendor_id')
    )

    system_counts = dict(
        base_qs
        .filter(order__order_source__in=['WEBSITE', 'MANUAL'])
        .annotate(cnt=Count('order_id', distinct=True))
        .values_list('product__vendor_id', 'cnt')
    )
    whatsapp_counts = dict(
        base_qs
        .filter(order__order_source='WHATSAPP')
        .annotate(cnt=Count('order_id', distinct=True))
        .values_list('product__vendor_id', 'cnt')
    )
    return system_counts, whatsapp_counts


def _top_products(vendor_user, n=3):
    """Return the top-n Products by view_count for a vendor user."""
    return (
        Product.objects
        .filter(vendor=vendor_user, is_active=True)
        .only('id', 'name_en', 'name_rw', 'view_count', 'price')
        .order_by('-view_count')[:n]
    )


def _send_email(subject, text_body, html_body, to_email):
    """Send one email; swallows exceptions so a bad address never kills the loop."""
    try:
        msg = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[to_email],
        )
        msg.attach_alternative(html_body, 'text/html')
        msg.send()
    except Exception as exc:
        print(f'[broadcast-email] Failed to {to_email}: {exc}')


# ---------------------------------------------------------------------------
# Campaign senders  (each runs inside the background thread)
# ---------------------------------------------------------------------------

def _run_standard(vendors, subject, message):
    html = render_to_string('notifications/standard_email.html', {
        'message': message,
        'frontend_url': FRONTEND_URL,
    })
    for vp in vendors:
        email = vp.user.email
        if not email:
            continue
        personalised = html.replace('{{ vendor_name }}', vp.shop_name)
        _send_email(subject, message, personalised, email)


def _run_shop_links(vendors, subject, message):
    for vp in vendors:
        email = vp.user.email
        if not email:
            continue
        handle = vp.handle or str(vp.pk)
        shop_url = f'{FRONTEND_URL}/@{handle}'
        html = render_to_string('notifications/shop_links_email.html', {
            'vendor': vp,
            'shop_url': shop_url,
            'message': message,
            'frontend_url': FRONTEND_URL,
        })
        text = f'Hello {vp.shop_name},\n\n{message}\n\nYour shop: {shop_url}'
        _send_email(subject, text, html, email)


def _run_subscription_renewal(vendors, subject, message):
    """
    Personalised "renew your subscription" email per vendor.

    The body is rendered from templates/notifications/subscription_renewal_email.html
    which contains bilingual copy (English + Kinyarwanda) and two CTA
    buttons: one to the subscription page, one to the dashboard. The
    optional `message` is shown as a brief admin note at the top.
    """
    today = timezone.now().date()
    for vp in vendors:
        email = vp.user.email
        if not email:
            continue

        handle = vp.handle or str(vp.pk)
        shop_url = f'{FRONTEND_URL}/@{handle}'
        subscription_url = f'{FRONTEND_URL}/dashboard/vendor/subscription'
        dashboard_url = f'{FRONTEND_URL}/dashboard/vendor'

        days_expired = None
        if vp.subscription_expiry:
            try:
                days_expired = max((today - vp.subscription_expiry).days, 0)
            except Exception:
                days_expired = None

        html = render_to_string('notifications/subscription_renewal_email.html', {
            'vendor': vp,
            'message': message,
            'shop_url': shop_url,
            'subscription_url': subscription_url,
            'dashboard_url': dashboard_url,
            'frontend_url': FRONTEND_URL,
            'subscription_expiry': vp.subscription_expiry,
            'days_expired': days_expired,
        })

        text_lines = [
            f'Hello {vp.shop_name},',
            '',
            (
                'Your Icyuzi vendor subscription (Ifatabuguzi) has expired '
                'and your shop is no longer visible to customers.'
            ),
        ]
        if days_expired is not None:
            text_lines.append(f'It expired {days_expired} day(s) ago.')
        if message:
            text_lines += ['', message]
        text_lines += [
            '',
            f'Renew now: {subscription_url}',
            f'Your shop : {shop_url}',
            '',
            '— The Icyuzi Team',
        ]

        _send_email(subject, '\n'.join(text_lines), html, email)


def _run_performance_report(vendors, subject, start_dt, end_dt):
    # Pre-compute order counts in two queries across all vendors
    user_ids = [vp.user_id for vp in vendors]
    system_counts, whatsapp_counts = _build_order_counts(user_ids, start_dt, end_dt)

    # Date range label for the template
    fmt = '%b %d, %Y'
    date_label = ''
    if start_dt and end_dt:
        date_label = f'{start_dt.strftime(fmt)} – {end_dt.strftime(fmt)}'
    elif start_dt:
        date_label = f'From {start_dt.strftime(fmt)}'
    elif end_dt:
        date_label = f'Until {end_dt.strftime(fmt)}'

    for vp in vendors:
        email = vp.user.email
        if not email:
            continue

        # Total product views (one query per vendor — acceptable here since
        # email sending itself is the bottleneck, not these tiny aggregations)
        total_views = (
            Product.objects
            .filter(vendor=vp.user, is_active=True)
            .aggregate(total=Sum('view_count'))['total'] or 0
        )

        top_products = list(_top_products(vp.user))

        handle = vp.handle or str(vp.pk)
        shop_url = f'{FRONTEND_URL}/@{handle}'
        dashboard_url = f'{FRONTEND_URL}/dashboard/studio'

        html = render_to_string('notifications/performance_report_email.html', {
            'vendor': vp,
            'shop_url': shop_url,
            'dashboard_url': dashboard_url,
            'date_label': date_label,
            'total_views': total_views,
            'top_products': top_products,
            'system_orders': system_counts.get(vp.user_id, 0),
            'whatsapp_orders': whatsapp_counts.get(vp.user_id, 0),
            'whatsapp_button_clicks': vp.whatsapp_order_count or 0,
            'frontend_url': FRONTEND_URL,
        })

        text = (
            f'Hello {vp.shop_name},\n\n'
            f'Here is your performance report{" for " + date_label if date_label else ""}.\n\n'
            f'Total product views : {total_views}\n'
            f'System orders       : {system_counts.get(vp.user_id, 0)}\n'
            f'WhatsApp orders     : {whatsapp_counts.get(vp.user_id, 0)}\n'
            f'WhatsApp clicks     : {vp.whatsapp_order_count or 0}\n\n'
            f'View your dashboard : {dashboard_url}'
        )

        _send_email(subject, text, html, email)


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------

class BroadcastEmailView(APIView):
    """
    POST /api/admin/broadcast/email/

    Queues a personalised email campaign and returns immediately (202).

    Payload
    -------
    campaign_type   str   'standard' | 'shop_links' | 'performance_report'
    subject         str   Email subject line
    message         str   Body text (used in standard and shop_links)
    target_group    str   'ALL_VENDORS' | 'ACTIVE' (default ALL_VENDORS)
    vendor_ids      list  Optional — restrict to specific VendorProfile PKs
    start_date      str   YYYY-MM-DD (performance_report only)
    end_date        str   YYYY-MM-DD (performance_report only)

    Response
    --------
    {"queued": 42, "campaign_type": "performance_report"}
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    CAMPAIGN_TYPES = (
        'standard',
        'shop_links',
        'performance_report',
        'subscription_renewal',
    )

    def post(self, request):
        campaign_type = (request.data.get('campaign_type') or '').strip().lower()
        subject = (request.data.get('subject') or '').strip()
        message = (request.data.get('message') or '').strip()
        target_group = (request.data.get('target_group') or 'ALL_VENDORS').strip().upper()
        vendor_ids = request.data.get('vendor_ids') or []
        start_date_str = request.data.get('start_date') or ''
        end_date_str = request.data.get('end_date') or ''

        errors = {}
        if campaign_type not in self.CAMPAIGN_TYPES:
            errors['campaign_type'] = f"Must be one of: {', '.join(self.CAMPAIGN_TYPES)}."
        if not subject:
            errors['subject'] = 'This field is required.'
        if campaign_type == 'standard' and not message:
            errors['message'] = 'Required for standard broadcasts.'
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        start_dt = _parse_date(start_date_str)
        end_dt = _parse_date(end_date_str)
        if end_dt:
            # Include the full end day
            end_dt = end_dt.replace(hour=23, minute=59, second=59)

        vendors = list(_vendor_queryset(target_group, vendor_ids))
        if not vendors:
            return Response({'detail': 'No vendors match the target criteria.'},
                            status=status.HTTP_400_BAD_REQUEST)

        # Dispatch the sending loop to a background thread so we never block
        # the HTTP worker.  Django's email backend is thread-safe.
        def _run():
            if campaign_type == 'standard':
                _run_standard(vendors, subject, message)
            elif campaign_type == 'shop_links':
                _run_shop_links(vendors, subject, message)
            elif campaign_type == 'performance_report':
                _run_performance_report(vendors, subject, start_dt, end_dt)
            elif campaign_type == 'subscription_renewal':
                _run_subscription_renewal(vendors, subject, message)

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()

        return Response(
            {'queued': len(vendors), 'campaign_type': campaign_type},
            status=status.HTTP_202_ACCEPTED,
        )
