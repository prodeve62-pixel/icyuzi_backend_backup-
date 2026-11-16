"""
Keeping prices current — the vendor's side of products/price_freshness.py.

    GET   /api/vendor/prices/                 own products with price + freshness (signed in);
                                              ?summary=1 for the counts only
    PATCH /api/vendor/prices/                 save edited prices in one go      (signed in)
    POST  /api/vendor/prices/confirm/         "all my prices are still correct" (signed in)
    GET   /api/vendor/prices/confirm-link/?token=…   what a reminder link covers (public)
    POST  /api/vendor/prices/confirm-link/    {"token": …} confirm without signing in (public)

The confirm link comes from the reminder email (send_price_reminders). It is
signed for one shop, expires after PRICE_CONFIRM_LINK_DAYS, and can only
re-confirm prices — never change them, so a forwarded email can't be used to
rewrite a shop's catalogue. Changing a price needs the signed-in editor.
"""
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle

from config.image_utils import safe_image_url
from products.models import Product
from products.price_freshness import aging_cutoff, aging_days, price_age_days, price_status, stale_days
from products.storefront_cache import invalidate_storefront
from users.models import VendorProfile

CONFIRM_SALT = 'price-confirm'
MAX_BATCH = 500


def confirm_link_days():
    return int(getattr(settings, 'PRICE_CONFIRM_LINK_DAYS', 21))


def make_confirm_token(shop):
    return signing.dumps({'shop': shop.pk}, salt=CONFIRM_SALT, compress=True)


def read_confirm_token(token):
    """The shop a link belongs to, or None when it is forged or expired."""
    try:
        data = signing.loads(token or '', salt=CONFIRM_SALT, max_age=confirm_link_days() * 86400)
    except signing.BadSignature:
        return None
    return VendorProfile.objects.filter(pk=data.get('shop')).select_related('user').first()


def _own_shop(user):
    return VendorProfile.objects.filter(user=user).first()


def _main_image(product, request):
    images = list(product.images.all())
    main = next((i for i in images if getattr(i, 'is_main', False)), images[0] if images else None)
    if not main or not main.image:
        return ''
    try:
        return safe_image_url(main.image, request) or ''
    except Exception:
        return ''


def _row(product, request, now):
    return {
        'id': product.id,
        'name_en': product.name_en,
        'name_rw': product.name_rw,
        'price': str(product.price),
        'original_price': str(product.original_price) if product.original_price is not None else None,
        'is_active': product.is_active,
        'kind': product.kind,
        'image': _main_image(product, request),
        'price_confirmed_at': product.price_confirmed_at,
        'price_age_days': price_age_days(product.price_confirmed_at, now),
        'price_status': price_status(product.price_confirmed_at, now),
    }


def _summary(qs, now):
    active = qs.filter(is_active=True)
    cutoff = aging_cutoff(now)
    oldest = active.order_by('price_confirmed_at').values_list('price_confirmed_at', flat=True).first()
    return {
        'total': active.count(),
        'needs_review': active.filter(price_confirmed_at__lt=cutoff).count()
                        + active.filter(price_confirmed_at__isnull=True).count(),
        'oldest_confirmed_at': oldest,
    }


def _confirm_all(shop, now):
    count = Product.objects.filter(vendor_id=shop.user_id, is_active=True).update(price_confirmed_at=now)
    # .update() skips save(), so the cached storefront wouldn't notice.
    invalidate_storefront(shop.pk)
    return count


@api_view(['GET', 'PATCH'])
@permission_classes([IsAuthenticated])
def vendor_prices(request):
    shop = _own_shop(request.user)
    if shop is None:
        return Response({'error': 'Only shop owners can manage prices.'}, status=status.HTTP_403_FORBIDDEN)
    now = timezone.now()
    qs = Product.objects.filter(vendor=request.user)

    if request.method == 'GET':
        if request.query_params.get('summary'):
            # The dashboard banner only needs the counts.
            return Response({'summary': _summary(qs, now), 'aging_days': aging_days(), 'stale_days': stale_days()})
        products = qs.prefetch_related('images').order_by('price_confirmed_at', 'id')
        return Response({
            'summary': _summary(qs, now),
            'aging_days': aging_days(),
            'stale_days': stale_days(),
            'products': [_row(p, request, now) for p in products],
        })

    items = request.data.get('items') if isinstance(request.data, dict) else None
    if not isinstance(items, list) or not items:
        return Response({'error': 'Send {"items": [{"id", "price", "original_price"?}]}.'},
                        status=status.HTTP_400_BAD_REQUEST)
    if len(items) > MAX_BATCH:
        return Response({'error': f'At most {MAX_BATCH} products per save.'}, status=status.HTTP_400_BAD_REQUEST)

    errors, parsed = {}, {}
    for item in items:
        pid = item.get('id') if isinstance(item, dict) else None
        try:
            pid = int(pid)
            price = Decimal(str(item.get('price')))
            if price <= 0:
                raise InvalidOperation
            original = item.get('original_price', None)
            original = None if original in (None, '') else Decimal(str(original))
            if original is not None and original < 0:
                raise InvalidOperation
        except (TypeError, ValueError, InvalidOperation):
            errors[str(pid)] = 'Enter a price above 0 (and an old price of 0 or more, or leave it empty).'
            continue
        parsed[pid] = (price.quantize(Decimal('0.01')), original.quantize(Decimal('0.01')) if original is not None else None)
    if errors:
        return Response({'errors': errors}, status=status.HTTP_400_BAD_REQUEST)

    # Only this vendor's products: an id from another shop is ignored, not honoured.
    products = {p.id: p for p in qs.filter(id__in=parsed.keys())}
    updated = 0
    with transaction.atomic():
        for pid, (price, original) in parsed.items():
            product = products.get(pid)
            if product is None:
                continue
            product.price = price
            product.original_price = original
            # Saving through the model moves price_confirmed_at even when the
            # vendor re-entered the same price: re-saving it confirms it.
            product.price_confirmed_at = now
            product.save()
            updated += 1
    return Response({'updated': updated, 'summary': _summary(qs, now)})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def vendor_prices_confirm(request):
    shop = _own_shop(request.user)
    if shop is None:
        return Response({'error': 'Only shop owners can manage prices.'}, status=status.HTTP_403_FORBIDDEN)
    now = timezone.now()
    confirmed = _confirm_all(shop, now)
    return Response({'confirmed': confirmed, 'summary': _summary(Product.objects.filter(vendor=request.user), now)})


class ConfirmLinkThrottle(AnonRateThrottle):
    rate = '30/hour'


@api_view(['GET', 'POST'])
@permission_classes([AllowAny])
@throttle_classes([ConfirmLinkThrottle])
def vendor_prices_confirm_link(request):
    token = request.query_params.get('token') if request.method == 'GET' else (request.data or {}).get('token')
    shop = read_confirm_token(token)
    if shop is None:
        return Response({'error': 'This link has expired or is not valid. Sign in to your dashboard to review your prices.',
                         'code': 'invalid_link'}, status=status.HTTP_400_BAD_REQUEST)
    now = timezone.now()
    qs = Product.objects.filter(vendor_id=shop.user_id)
    if request.method == 'GET':
        return Response({'shop_name': shop.shop_name, 'summary': _summary(qs, now)})
    confirmed = _confirm_all(shop, now)
    return Response({'shop_name': shop.shop_name, 'confirmed': confirmed, 'summary': _summary(qs, now)})
