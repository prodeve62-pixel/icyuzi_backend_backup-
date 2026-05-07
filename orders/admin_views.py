"""
Admin Orders Management — endpoints under /api/admin/orders/.

GET  /api/admin/orders/                — paginated list with filters/search
PATCH /api/admin/orders/<pk>/status/   — admin status update

Both endpoints require admin / catalog-manager / staff access.
"""
import threading

from django.db.models import Q
from rest_framework import filters, status as drf_status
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


class AdminOrderPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


class AdminOrderListView(ListAPIView):
    """
    GET /api/admin/orders/

    Query params:
      status         — filter by Order.status (case-insensitive)
      search         — substring match on order id, customer/guest name, email
      page, page_size — standard DRF pagination

    Response: { count, next, previous, results: [OrderSerializer, ...] }
    Newest orders first.
    """
    serializer_class = OrderSerializer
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
