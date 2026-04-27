"""
Public endpoint for recording WhatsApp-initiated orders.

POST /api/orders/track-whatsapp/

Two usage modes:

  1. Button-click tracking (minimal payload)
     { "product_id": 42 }
     — Records the WhatsApp intent with just the product.  No name or
       phone required.  total_amount is set to the product price × qty.

  2. Full guest order (rich payload)
     { "product_id": 42, "quantity": 2,
       "name": "Alice", "phone": "0788...", "address": "Kigali" }
     — Stores complete guest details alongside the order.

In both cases the response is 201 with { order_id, total_amount, items }.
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
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def post(self, request):
        data = request.data

        # ── Product (only required field) ──────────────────────────────────
        product_id = data.get('product_id') or data.get('id')
        if not product_id:
            return Response(
                {
                    'error': '"product_id" is required.',
                    'received_keys': list(data.keys()),
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            product = Product.objects.get(pk=product_id)
        except (Product.DoesNotExist, TypeError, ValueError):
            return Response(
                {'error': f'Product "{product_id}" not found.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        qty = max(int(data.get('quantity', 1) or 1), 1)

        # ── Optional guest info ────────────────────────────────────────────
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
        note = _first(data.get('note'))
        if note and shipping_address:
            shipping_address = f'{shipping_address}\n\nNote: {note}'.strip()
        elif note:
            shipping_address = f'Note: {note}'

        # ── Create order ───────────────────────────────────────────────────
        total_amount = product.price * qty

        order = Order.objects.create(
            customer=None,
            status='PENDING',
            order_source='WHATSAPP',
            total_amount=total_amount,
            guest_name=guest_name,
            guest_phone=guest_phone,
            guest_email=guest_email,
            shipping_address=shipping_address,
            payment_method='pay_on_delivery',
        )

        OrderItem.objects.create(
            order=order,
            product=product,
            quantity=qty,
            price=product.price,
        )

        return Response(
            {
                'message': 'WhatsApp order recorded.',
                'order_id': order.id,
                'total_amount': str(order.total_amount),
                'items': [
                    {
                        'product_id': product.id,
                        'product': product.name_en or product.name_rw,
                        'quantity': qty,
                        'price': str(product.price),
                    }
                ],
            },
            status=status.HTTP_201_CREATED,
        )
