"""
Admin Orders Management — endpoints under /api/admin/orders/.

GET  /api/admin/orders/                — paginated list with filters/search
PATCH /api/admin/orders/<pk>/status/   — admin status update

Both endpoints require admin / catalog-manager / staff access.
"""
import threading
from datetime import datetime

from rest_framework import filters, serializers, status as drf_status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.generics import ListAPIView
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from users.permissions import IsAdminOrCatalogManager

from .emails import send_order_confirmed_customer_email
from .models import Order, OrderStatusHistory
from .serializers import OrderSerializer
from .views import send_status_update_email


_VALID_STATUSES = {choice[0] for choice in Order.STATUS_CHOICES}


class AdminOrderSerializer(OrderSerializer):
    """
    Admin-only orders payload — adds vendor / shop visibility on top of the
    base OrderSerializer. An order can carry items from multiple vendors,
    so `vendors` is a list; `vendor_name` and `shop_name` are convenience
    fields populated from the first item (most orders are single-vendor).
    """
    vendors = serializers.SerializerMethodField()
    vendor_name = serializers.SerializerMethodField()
    shop_name = serializers.SerializerMethodField()

    class Meta(OrderSerializer.Meta):
        fields = OrderSerializer.Meta.fields + ['vendors', 'vendor_name', 'shop_name']

    @staticmethod
    def _vendor_rows(obj):
        seen = {}
        for item in obj.order_items.all():
            product = getattr(item, 'product', None)
            vendor = getattr(product, 'vendor', None)
            if vendor is None or vendor.id in seen:
                continue
            profile = getattr(vendor, 'vendor_profile', None)
            full = (vendor.get_full_name() or '').strip()
            seen[vendor.id] = {
                'vendor_id': vendor.id,
                'vendor_name': full or vendor.username or '',
                'shop_name': getattr(profile, 'shop_name', '') or '',
            }
        return list(seen.values())

    def get_vendors(self, obj):
        return self._vendor_rows(obj)

    def get_vendor_name(self, obj):
        rows = self._vendor_rows(obj)
        return rows[0]['vendor_name'] if rows else ''

    def get_shop_name(self, obj):
        rows = self._vendor_rows(obj)
        return rows[0]['shop_name'] if rows else ''


class AdminOrderPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


class AdminOrderListView(ListAPIView):
    """
    GET /api/admin/orders/

    Query params (all optional and combinable):
      status         — filter by Order.status (case-insensitive)
      search         — substring match on order id, customer/guest name, email
      date           — exact-day filter, format YYYY-MM-DD, applied to created_at
      page, page_size — standard DRF pagination

    Response: { count, next, previous, results: [AdminOrderSerializer, ...] }
    Newest orders first.
    """
    serializer_class = AdminOrderSerializer
    permission_classes = [IsAdminOrCatalogManager]
    pagination_class = AdminOrderPagination
    filter_backends = [filters.SearchFilter]
    search_fields = [
        'id',
        'guest_name',
        'guest_email',
        'customer__first_name',
        'customer__last_name',
        'customer__username',
        'customer__email',
    ]

    def get_queryset(self):
        qs = (
            Order.objects
            .select_related('customer')
            .prefetch_related(
                'order_items__product__images',
                'order_items__product__vendor__vendor_profile',
            )
        )

        status_filter = (self.request.query_params.get('status') or '').strip().upper()
        if status_filter:
            qs = qs.filter(status=status_filter)

        # Optional vendor filter — `vendor` is the vendor's User id.
        vendor_id = (self.request.query_params.get('vendor') or '').strip()
        if vendor_id:
            qs = qs.filter(order_items__product__vendor_id=vendor_id).distinct()

        date_str = (self.request.query_params.get('date') or '').strip()
        if date_str:
            try:
                day = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                # Bad input → empty result rather than a 500.
                return qs.none()
            qs = qs.filter(created_at__date=day)

        return qs.order_by('-created_at')


def _send_email_async(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


@api_view(['PATCH'])
@permission_classes([IsAdminOrCatalogManager])
def admin_order_status_update(request, pk):
    """
    PATCH /api/admin/orders/<pk>/status/

    Body: { "status": "confirmed" | "shipped" | "delivered" | "cancelled" | ... }

    Updates Order.status, records an OrderStatusHistory row attributed to the
    acting admin, and triggers the same status-change emails the regular
    OrderViewSet sends.
    """
    new_status = (request.data.get('status') or '').strip().upper()
    if not new_status:
        return Response({'error': 'status is required.'}, status=drf_status.HTTP_400_BAD_REQUEST)
    if new_status not in _VALID_STATUSES:
        return Response(
            {'error': f'Invalid status. Allowed: {sorted(_VALID_STATUSES)}'},
            status=drf_status.HTTP_400_BAD_REQUEST,
        )

    try:
        order = Order.objects.get(pk=pk)
    except Order.DoesNotExist:
        return Response({'error': f'Order {pk} not found.'}, status=drf_status.HTTP_404_NOT_FOUND)

    old_status = order.status
    if old_status == new_status:
        return Response(OrderSerializer(order, context={'request': request}).data)

    order.status = new_status
    order.save(update_fields=['status', 'updated_at'])

    OrderStatusHistory.objects.create(
        order=order,
        status=new_status,
        note=(request.data.get('note') or '').strip()[:500],
        changed_by=request.user if request.user.is_authenticated else None,
    )

    if old_status != 'CONFIRMED' and new_status == 'CONFIRMED':
        _send_email_async(send_order_confirmed_customer_email, order)
    _send_email_async(send_status_update_email, order, new_status)

    return Response(OrderSerializer(order, context={'request': request}).data)
