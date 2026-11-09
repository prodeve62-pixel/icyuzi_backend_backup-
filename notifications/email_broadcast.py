"""
Admin Email Broadcast — multi-campaign email sender for vendor audiences.

POST /api/admin/broadcast/email/

The email loop runs in a daemon thread so the HTTP response is returned
immediately (202 Accepted + queued count).  This avoids Railway's 30-second
timeout even when sending to hundreds of vendors.

Campaign types
--------------
standard           Plain text/HTML email to the target group
shop_links         Reminder: "your shop now has its own website, <handle>.icyuzi.rw"
performance_report Per-vendor HTML report with view counts, top products,
                   order stats, and WhatsApp click metrics
new_arrivals       Marketplace digest showing products recently added by
                   selected shops — sent to shoppers, not to vendors

Audiences
---------
The vendor-facing campaigns address VendorProfiles via ``target_group``.
``standard`` and ``new_arrivals`` can instead address any account through
``audience`` (see ``_audience_emails``), because a "new arrivals" digest is
for customers and a general announcement often goes to everyone.

Delivery runs through Django's configured email backend — in production that
is ``config.email_backend.ResendEmailBackend``, an HTTPS API call, because
Railway blocks outbound SMTP. This is the same path the order and
verification emails take, and it is the reason broadcasts must be sent from
here rather than from the Next.js frontend: that frontend runs on Cloudflare
Workers, which cannot open the raw TCP socket SMTP requires.
"""

import threading
from datetime import datetime, time as dt_time, timedelta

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

from users.handles import is_dns_safe_handle, normalize_handle, shop_root_domain
from users.handles import shop_url as build_shop_url
from users.models import VendorProfile
from users.permissions import IsAdminRole
from products.models import Product
from orders.models import OrderItem

User = get_user_model()

FRONTEND_URL = getattr(settings, 'FRONTEND_URL', 'https://www.icyuzi.rw')


def _shop_url_for(vp):
    """https://<handle>.icyuzi.rw, or the numeric /shop/<id> page when the
    shop never picked a handle."""
    return build_shop_url(vp.handle) or f'{FRONTEND_URL}/shop/{vp.pk}'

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


def _audience_emails(audience):
    """Resolve an audience key to a de-duplicated list of email addresses.

    The keys mirror the admin broadcast page's audience picker. Anything
    unrecognised raises, so a typo can never silently mail the whole database.
    """
    users = User.objects.filter(is_active=True).exclude(email='')

    if audience == 'all_users':
        pass
    elif audience == 'all_vendors':
        users = users.filter(role='VENDOR')
    elif audience == 'all_customers':
        users = users.filter(role='CUSTOMER')
    elif audience == 'subscribed_vendors':
        from users.models import VendorSubscription
        paid_vendor_user_ids = (
            VendorSubscription.objects
            .filter(status='APPROVED', package__in=['STANDARD', 'PREMIUM'])
            .values_list('vendor__user_id', flat=True)
        )
        users = users.filter(pk__in=paid_vendor_user_ids)
    elif audience == 'specific_users':
        # Addresses arrive explicitly in `specific_user_emails`.
        return []
    else:
        raise ValueError(f'Unknown audience: "{audience}"')

    return list(users.values_list('email', flat=True))


def _clean_emails(raw):
    """Keep the entries that look like addresses, lowercased."""
    cleaned = []
    for entry in raw or []:
        value = str(entry or '').strip().lower()
        if '@' in value and '.' in value.split('@')[-1] and ' ' not in value:
            cleaned.append(value)
    return cleaned


def _dedupe(emails):
    """Preserve order while dropping repeats — one person, one email."""
    seen = set()
    unique = []
    for email in emails:
        key = (email or '').strip().lower()
        if key and key not in seen:
            seen.add(key)
            unique.append(key)
    return unique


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


def _shop_website(vp):
    """(has_website, host) — host is "<handle>.icyuzi.rw" for a DNS-safe
    handle; a missing or grandfathered handle has no website yet."""
    handle = normalize_handle(vp.handle)
    if handle and is_dns_safe_handle(handle):
        return True, f'{handle}.{shop_root_domain()}'
    return False, ''


def _run_shop_links(vendors, subject, message):
    """Reminder that each shop now has its own website, <handle>.icyuzi.rw.

    Shops whose handle can't be a hostname (none set, or grandfathered) get
    a version asking them to choose one instead of a link that isn't theirs.
    `{website}` in the subject is replaced per vendor.
    """
    profile_url = f'{FRONTEND_URL}/dashboard/vendor/profile'
    year = timezone.now().year
    for vp in vendors:
        email = vp.user.email
        if not email:
            continue
        shop_url = _shop_url_for(vp)
        has_website, website_host = _shop_website(vp)
        html = render_to_string('notifications/shop_links_email.html', {
            'vendor': vp,
            'shop_url': shop_url,
            'has_website': has_website,
            'website_host': website_host,
            'profile_url': profile_url,
            'message': message,
            'frontend_url': FRONTEND_URL,
            'year': year,
        })
        intro = f'{message}\n\n' if message else ''
        if has_website:
            text = (
                f'Hello {vp.shop_name},\n\n{intro}'
                f'Your shop now has its own website: {website_host}\n{shop_url}\n\n'
                'It shows only your shop and your products, and customers can order from it directly.\n\n'
                'Start using it today:\n'
                f'1. Open {website_host} and check your products, logo and contacts.\n'
                '2. Put it in your WhatsApp status and business profile, your Instagram / TikTok / Facebook bio, '
                'and on your business cards.\n'
                '3. Send this one link to customers instead of photos one by one.\n\n'
                'Your old shop links keep working.\n\n'
                f'Mu Kinyarwanda: iduka ryawe ubu rifite urubuga rwaryo bwite: {website_host}. '
                'Tangira kurukoresha uyu munsi: rushyire kuri status ya WhatsApp no muri bio zawe, '
                'kandi uruhe abakiriya bawe.\n\n'
                'Need help? support@icyuzi.rw\n\nThe Icyuzi Team'
            )
        else:
            text = (
                f'Hello {vp.shop_name},\n\n{intro}'
                'Every shop on Icyuzi can now have its own web address like yourshop.icyuzi.rw. '
                "Yours doesn't have one yet: choose a shop handle (lowercase letters, numbers and hyphens, "
                f'3-63 characters) at {profile_url} and it is ready instantly.\n\n'
                f'Until then your shop stays at {shop_url}\n\n'
                "Mu Kinyarwanda: hitamo izina ry'iduka (handle) kugira ngo ubone aderesi yawe bwite.\n\n"
                'Need help? support@icyuzi.rw\n\nThe Icyuzi Team'
            )
        vendor_subject = subject.replace('{website}', website_host or 'icyuzi.rw')
        _send_email(vendor_subject, text, html, email)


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

        shop_url = _shop_url_for(vp)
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


def _money(value):
    """`1234567.00` → `1,234,567 RWF` — no decimals; prices here are whole francs."""
    try:
        return f'{int(round(float(value))):,} RWF'
    except (TypeError, ValueError):
        return ''


def _new_arrival_products(shop_ids, days, limit):
    """Recently added, publicly visible products, newest first.

    Imageless products are excluded: a card with an empty grey box in a
    marketing email reads as a broken email, not as a product.
    """
    from django.db.models import Prefetch
    from products.views import _public_shop_q
    from products.models import ProductImage

    visible_vendor_user_ids = (
        VendorProfile.objects.filter(_public_shop_q()).values_list('user_id', flat=True)
    )

    qs = (
        Product.objects
        .filter(
            is_active=True,
            vendor_id__in=visible_vendor_user_ids,
            created_at__gte=timezone.now() - timedelta(days=days),
        )
        .exclude(images__isnull=True)
        .select_related('vendor__vendor_profile', 'category')
        .prefetch_related(Prefetch('images', queryset=ProductImage.objects.order_by('-is_main', 'id')))
        .distinct()
        .order_by('-created_at')
    )

    if shop_ids:
        vendor_user_ids = (
            VendorProfile.objects.filter(pk__in=shop_ids).values_list('user_id', flat=True)
        )
        qs = qs.filter(vendor_id__in=list(vendor_user_ids))

    return list(qs[:limit])


def _new_arrival_cards(products):
    """Flatten products into the plain dicts the template renders."""
    from config.image_utils import safe_image_url

    cards, shops, seen_shops = [], [], set()
    categories, seen_categories = [], set()

    for product in products:
        profile = getattr(product.vendor, 'vendor_profile', None)
        shop_name = getattr(profile, 'shop_name', '') or 'Icyuzi seller'
        shop_url = _shop_url_for(profile) if profile else f'{FRONTEND_URL}/shops'

        image_url = ''
        images = list(product.images.all())
        if images:
            image_url = safe_image_url(images[0].image) or ''

        original = product.original_price
        # Only show a struck-through price when it is genuinely higher.
        show_original = original is not None and float(original) > float(product.price)
        discount_percent = 0
        if show_original:
            discount_percent = int(round((1 - float(product.price) / float(original)) * 100))

        cards.append({
            'name': product.name_en or product.name_rw,
            'url': f'{FRONTEND_URL}/products/{product.pk}',
            'image_url': image_url,
            'price_label': _money(product.price),
            'original_price_label': _money(original) if show_original else '',
            'discount_percent': discount_percent,
            'shop_name': shop_name,
            'shop_url': shop_url,
            'in_stock': (product.stock or 0) > 0,
        })

        if profile and profile.pk not in seen_shops:
            seen_shops.add(profile.pk)
            shops.append({
                'name': shop_name,
                'url': shop_url,
                # First letter stands in for a logo — remote <img> in email is
                # unreliable, and a coloured initial always renders.
                'initial': (shop_name or '?')[0].upper(),
                'product_count': sum(
                    1 for p in products
                    if getattr(getattr(p.vendor, 'vendor_profile', None), 'pk', None) == profile.pk
                ),
            })

        category = getattr(product, 'category', None)
        if category and category.pk not in seen_categories:
            seen_categories.add(category.pk)
            slug = getattr(category, 'slug', '') or ''
            categories.append({
                'name': category.name_en or category.name_rw,
                'url': f'{FRONTEND_URL}/products?category={slug}' if slug else f'{FRONTEND_URL}/products',
            })

    return cards, shops, categories


def _run_new_arrivals(emails, subject, message, shop_ids, days, limit):
    """Send one marketplace digest of newly listed products to every recipient.

    The body is identical for everyone, so it is rendered once and reused.
    Rendering per recipient would multiply template work by the audience size
    for no visible gain — there is nothing personal in this email.
    """
    products = _new_arrival_products(shop_ids, days, limit)
    if not products:
        print('[broadcast-email] new_arrivals: no products matched — nothing sent.')
        return

    cards, shops, categories = _new_arrival_cards(products)
    window_label = f'Last {days} days' if days else ''

    html = render_to_string('notifications/new_arrivals_email.html', {
        'recipient_name': '',
        'message': message,
        'products': cards,
        'shops': shops,
        'categories': categories,
        'browse_url': f'{FRONTEND_URL}/products',
        'shops_url': f'{FRONTEND_URL}/shops',
        'frontend_url': FRONTEND_URL,
        'window_label': window_label,
        'product_count': len(cards),
    })

    text_lines = ['New arrivals on Icyuzi Market', '']
    if message:
        text_lines += [message, '']
    text_lines += [f'- {c["name"]} — {c["price_label"]} ({c["shop_name"]})\n  {c["url"]}' for c in cards]
    text_lines += ['', f'Browse all: {FRONTEND_URL}/products']
    text = '\n'.join(text_lines)

    for email in emails:
        _send_email(subject, text, html, email)


def _run_standard_to_emails(emails, subject, message):
    """`standard`, addressed to arbitrary accounts rather than to vendors."""
    html = render_to_string('notifications/standard_email.html', {
        'message': message,
        'frontend_url': FRONTEND_URL,
    })
    # The vendor variant personalises this token; there is no shop name here.
    html = html.replace('{{ vendor_name }}', 'there')
    for email in emails:
        _send_email(subject, message, html, email)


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

        shop_url = _shop_url_for(vp)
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
                          | 'subscription_renewal' | 'new_arrivals'
    subject         str   Email subject line
    message         str   Body text (used in standard and shop_links)
    target_group    str   'ALL_VENDORS' | 'ACTIVE' (default ALL_VENDORS)
    vendor_ids      list  Optional — restrict to specific VendorProfile PKs
    start_date      str   YYYY-MM-DD (performance_report only)
    end_date        str   YYYY-MM-DD (performance_report only)

    audience             str   'all_users' | 'all_vendors' | 'all_customers'
                               | 'subscribed_vendors' | 'specific_users'.
                               Applies to standard and new_arrivals; when
                               omitted those fall back to the vendor
                               target_group, preserving the original behaviour.
    specific_user_emails list  Explicit addresses (audience='specific_users')
    extra_emails         list  Addresses merged into any audience
    shop_ids             list  VendorProfile PKs to source products from
                               (new_arrivals; empty = every visible shop)
    days                 int   How far back to look for new products (1–90,
                               default 14)
    max_products         int   Cards in the digest (1–24, default 8)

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
        'new_arrivals',
    )

    # Campaigns that address arbitrary accounts rather than VendorProfiles.
    AUDIENCE_CAMPAIGNS = ('standard', 'new_arrivals')

    # 30 rather than 14: at current listing rates a fortnight often yields two
    # or three products, which makes for a thin-looking digest.
    DEFAULT_DAYS = 30
    DEFAULT_MAX_PRODUCTS = 8

    @staticmethod
    def _bounded_int(value, default, low, high):
        """Clamp rather than reject: an out-of-range slider is not a typo
        worth failing a whole campaign over."""
        try:
            return max(low, min(high, int(value)))
        except (TypeError, ValueError):
            return default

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
        if campaign_type == 'new_arrivals' and not (request.data.get('audience') or '').strip():
            # Without one there is no recipient list — the vendor fallback
            # below has no branch for this campaign and would send nothing.
            errors['audience'] = 'Required for new-arrivals digests.'
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        start_dt = _parse_date(start_date_str)
        end_dt = _parse_date(end_date_str)
        if end_dt:
            # Include the full end day
            end_dt = end_dt.replace(hour=23, minute=59, second=59)

        audience = (request.data.get('audience') or '').strip().lower()

        # --- Account-addressed campaigns (standard, new_arrivals) -----------
        if audience and campaign_type in self.AUDIENCE_CAMPAIGNS:
            try:
                emails = _audience_emails(audience)
            except ValueError as exc:
                return Response({'audience': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

            emails += _clean_emails(request.data.get('specific_user_emails'))
            emails += _clean_emails(request.data.get('extra_emails'))
            emails = _dedupe(emails)

            if not emails:
                return Response({'detail': 'No recipients match the selected audience.'},
                                status=status.HTTP_400_BAD_REQUEST)

            days = self._bounded_int(request.data.get('days'), self.DEFAULT_DAYS, 1, 90)
            max_products = self._bounded_int(
                request.data.get('max_products'), self.DEFAULT_MAX_PRODUCTS, 1, 24)
            shop_ids = [i for i in (request.data.get('shop_ids') or []) if str(i).isdigit()]

            if campaign_type == 'new_arrivals':
                # Fail loudly here rather than silently sending nothing from
                # inside the background thread.
                if not _new_arrival_products(shop_ids, days, max_products):
                    return Response(
                        {'detail': 'No new products found for the selected shops and date window.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            def _run_audience():
                if campaign_type == 'new_arrivals':
                    _run_new_arrivals(emails, subject, message, shop_ids, days, max_products)
                else:
                    _run_standard_to_emails(emails, subject, message)

            threading.Thread(target=_run_audience, daemon=True).start()
            return Response(
                {'queued': len(emails), 'campaign_type': campaign_type, 'audience': audience},
                status=status.HTTP_202_ACCEPTED,
            )

        # --- Vendor-addressed campaigns ------------------------------------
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
