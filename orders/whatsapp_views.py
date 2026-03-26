"""
Public endpoint for recording WhatsApp-initiated orders.

POST /api/orders/track-whatsapp/

Accepts a JSON payload describing the order and creates an Order row
with order_source='WHATSAPP' and status='PENDING'.  No authentication
is required — the customer is identified by the guest_* fields.
"""
from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from products.models import Product
from .models import Order, OrderItem


class TrackWhatsAppOrderView(APIView):
    # Explicitly empty — prevents JWTAuthentication from raising 401
    # when an expired/invalid token is present in the request headers.
    authentication_classes = []
    permission_classes = [AllowAny]
    parser_classes = [JSONParser]

    def post(self, request):
        data = request.data

        # ── Customer info ──────────────────────────────────────────────────
        guest_name = (data.get('name') or '').strip()
        guest_phone = (data.get('phone') or '').strip()
        guest_email = (data.get('email') or '').strip()
        shipping_address = (data.get('address') or '').strip()

        if not guest_name or not guest_phone:
            return Response(
                {'error': '"name" and "phone" are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # ── Items ─────────────────────────────────────────────────────────
        # Expected: [{"product_id": 1, "quantity": 2}, ...]
        # Also accepts a free-text "note" if no product_id is available.
        items_data = data.get('items', [])
        note = (data.get('note') or '').strip()

        if not items_data and not note:
            return Response(
                {'error': 'Provide at least one item (items) or a free-text note.'},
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
            product_id = item.get('product_id')
            qty = max(int(item.get('quantity', 1)), 1)
            try:
                product = Product.objects.get(pk=product_id)
            except Product.DoesNotExist:
                order.delete()
                return Response(
                    {'error': f'Product {product_id} not found.'},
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
