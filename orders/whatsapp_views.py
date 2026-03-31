"""
Public endpoint for recording WhatsApp-initiated orders.

POST /api/orders/track-whatsapp/

Accepts a JSON payload describing the order and creates an Order row
with order_source='WHATSAPP' and status='PENDING'.  No authentication
is required — the customer is identified by the guest_* fields.

Required fields:
    name  (or: customer_name, guest_name)
    phone (or: phone_number, guest_phone, customer_phone)

Plus at least ONE of:
    items  — list of {product_id, quantity}  (quantity defaults to 1)
    note   — free-text description of what was ordered

Optional fields:
    email   (or: guest_email, customer_email)
    address (or: shipping_address, location)
    product_id + quantity  — shorthand for a single-item order instead of items[]
"""
from rest_framework import status
from rest_framework.parsers import JSONParser, MultiPartParser, FormParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from products.models import Product
from .models import Order, OrderItem


def _first(*values):
    """Return the first non-empty string from a sequence of candidates."""
    for v in values:
        if v:
            s = str(v).strip()
            if s:
                return s
    return ''


class TrackWhatsAppOrderView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [AnonRateThrottle, UserRateThrottle]
    # Accept JSON, multipart, and form-encoded so the frontend works
    # regardless of how Content-Type is set.
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def post(self, request):
        data = request.data

        # ── Customer info — accept common alternate field names ────────────
        guest_name = _first(
            data.get('name'), data.get('customer_name'), data.get('guest_name'),
        )
        guest_phone = _first(
            data.get('phone'), data.get('phone_number'),
            data.get('guest_phone'), data.get('customer_phone'),
        )
        guest_email = _first(
            data.get('email'), data.get('guest_email'), data.get('customer_email'),
        )
        shipping_address = _first(
            data.get('address'), data.get('shipping_address'), data.get('location'),
        )

        if not guest_name or not guest_phone:
            return Response(
                {
                    'error': '"name" and "phone" are required.',
                    'received_keys': list(data.keys()),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # ── Items — accept items[] list OR single product_id shorthand ─────
        items_data = data.get('items') or []
        note = _first(data.get('note'))

        # Single-product shorthand: {product_id: 5, quantity: 2}
        if not items_data and data.get('product_id'):
            items_data = [{'product_id': data.get('product_id'),
                           'quantity': data.get('quantity', 1)}]

        if not items_data and not note:
            return Response(
                {
                    'error': 'Provide at least one item via "items" list or a free-text "note".',
                    'received_keys': list(data.keys()),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # ── Build order ───────────────────────────────────────────────────
        order = Order.objects.create(
            customer=None,
            status='PENDING',
            order_source='WHATSAPP',
            guest_name=guest_name,
            guest_phone=guest_phone,
            guest_email=guest_email,
            shipping_address=shipping_address,
            payment_method='pay_on_delivery',
        )

        total = 0
        created_items = []
        for item in items_data:
            product_id = item.get('product_id') or item.get('id')
            qty = max(int(item.get('quantity', 1)), 1)
            try:
                product = Product.objects.get(pk=product_id)
            except (Product.DoesNotExist, TypeError, ValueError):
                order.delete()
                return Response(
                    {'error': f'Product "{product_id}" not found.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            OrderItem.objects.create(order=order, product=product, quantity=qty, price=product.price)
            total += product.price * qty
            created_items.append({'product': product.name_en or product.name_rw, 'quantity': qty})

        order.total_amount = total
        if note:
            order.shipping_address = f'{shipping_address}\n\nNote: {note}'.strip()
        order.save()

        return Response({
            'message': 'WhatsApp order recorded.',
            'order_id': order.id,
            'total_amount': str(order.total_amount),
            'items': created_items,
        }, status=status.HTTP_201_CREATED)

