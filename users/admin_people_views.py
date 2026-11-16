"""
Admin "who is this person?" panels.

    GET /api/users/admin/users/<user_id>/          one user, in full
    GET /api/admin/orders/<order_id>/customer/     whoever placed an order

The users table and the orders page only carry a name and an email. These
answer the follow-up an admin actually has: how do I reach them, what do they
buy, do they run a shop. A guest has no account, so their "profile" is built
from the order itself plus every other guest order with the same email or
phone — that is the only identity a guest has.

Staff only (IsStaffRole), the same gate as the users list, since support and
finance need to contact customers as much as admins do.
"""
from django.contrib.auth import get_user_model
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from config.image_utils import safe_image_url
from orders.models import Order
from .handles import shop_url
from .models import VendorProfile
from .permissions import IsStaffRole

RECENT_ORDERS = 10


def _iso(value):
    return value.isoformat() if value else None


def _order_shop_name(order):
    for item in order.order_items.all():
        profile = getattr(item.product.vendor, 'vendor_profile', None)
        if profile is not None:
            return profile.shop_name
    return None


def _orders_summary(orders_qs):
    """Count, money spent (cancelled orders excluded) and the latest few."""
    totals = orders_qs.aggregate(
        count=Count('id'),
        spent=Sum('total_amount', filter=~Q(status='CANCELLED')),
    )
    recent = (
        orders_qs.order_by('-created_at')
        .prefetch_related('order_items__product__vendor__vendor_profile')[:RECENT_ORDERS]
    )
    rows = [{
        'id': o.id,
        'status': o.status,
        'total_amount': str(o.total_amount),
        'payment_method': o.payment_method,
        'payment_status': o.payment_status,
        'created_at': _iso(o.created_at),
        'item_count': sum(i.quantity for i in o.order_items.all()),
        'shop_name': _order_shop_name(o),
    } for o in recent]
    return {
        'count': totals['count'] or 0,
        'total_spent': float(totals['spent'] or 0),
        'last_order_at': rows[0]['created_at'] if rows else None,
        'recent': rows,
    }


def _shop_payload(user):
    profile = VendorProfile.objects.filter(user=user).first()
    if profile is None:
        return None
    return {
        'id': profile.id,
        'shop_name': profile.shop_name,
        'handle': profile.handle,
        'shop_url': shop_url(profile.handle) if profile.handle else None,
        'is_approved': profile.is_approved,
        'subscription_expiry': _iso(profile.subscription_expiry),
        'phone_number': profile.phone_number or '',
        'whatsapp_number': profile.whatsapp_number or '',
        'profile_image': safe_image_url(profile.profile_image),
        'product_count': user.products.filter(is_active=True).count(),
    }


def user_payload(user):
    full_name = user.get_full_name().strip()
    return {
        'id': user.id,
        'username': user.username,
        'full_name': full_name,
        'first_name': user.first_name,
        'last_name': user.last_name,
        'email': user.email,
        'phone_number': user.phone_number or '',
        'payment_number': getattr(user, 'payment_number', None) or '',
        'address': getattr(user, 'address', None) or '',
        'role': user.role or 'CUSTOMER',
        'is_active': user.is_active,
        'is_superuser': user.is_superuser,
        'is_verified': bool(getattr(user, 'is_verified', False)),
        'is_2fa_enabled': bool(getattr(user, 'is_2fa_enabled', False)),
        'date_joined': _iso(user.date_joined),
        'last_login': _iso(user.last_login),
        'last_seen_at': _iso(getattr(user, 'last_seen_at', None)),
        'shop': _shop_payload(user),
        'orders': _orders_summary(Order.objects.filter(customer=user)),
    }


@api_view(['GET'])
@permission_classes([IsStaffRole])
def admin_user_detail(request, user_id):
    user = get_object_or_404(get_user_model(), pk=user_id)
    return Response(user_payload(user))


@api_view(['GET'])
@permission_classes([IsStaffRole])
def admin_order_customer(request, order_id):
    order = get_object_or_404(Order.objects.select_related('customer'), pk=order_id)

    if order.customer_id:
        return Response({'type': 'registered', 'user': user_payload(order.customer)})

    email = (order.guest_email or '').strip()
    phone = (order.guest_phone or order.payment_phone or '').strip()
    same_guest = Q(pk=order.pk)
    if email:
        same_guest |= Q(guest_email__iexact=email)
    if phone:
        same_guest |= Q(guest_phone=phone) | Q(payment_phone=phone)
    guest_orders = Order.objects.filter(customer__isnull=True).filter(same_guest)

    return Response({
        'type': 'guest',
        'guest': {
            'name': (order.guest_name or '').strip(),
            'email': email,
            'phone': phone,
            'address': order.shipping_address or '',
            'orders': _orders_summary(guest_orders),
        },
    })
