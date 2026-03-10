from rest_framework import viewsets, permissions, status
from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from django.db.models import Q, Sum, Count
from .models import Order, OrderItem, OrderMessage
from .serializers import OrderSerializer, OrderMessageSerializer
from .emails import send_new_order_vendor_email, send_order_confirmed_customer_email


class AllowAnyUnauthenticatedCreatePermission(permissions.BasePermission):
    """Allow unauthenticated users to create orders (guest checkout), but authenticate for other operations"""

    def has_permission(self, request, view):
        if view.action == 'create' and request.method == 'POST':
            return True
        return request.user and request.user.is_authenticated


class OrderViewSet(viewsets.ModelViewSet):
    serializer_class = OrderSerializer
    permission_classes = [AllowAnyUnauthenticatedCreatePermission]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context

    # ------------------------------------------------------------------
    # Shared vendor queryset helper (avoids duplicate filtering logic)
    # ------------------------------------------------------------------

    @staticmethod
    def _vendor_qs(user):
        """
        Return an optimised base queryset scoped to *user* as vendor/admin.
        Returns None if the user has no vendor/admin access.
        The queryset includes prefetch_related for efficient serialisation.
        """
        if user.is_superuser or user.role == 'ADMIN':
            qs = Order.objects.all()
        elif user.role == 'VENDOR':
            qs = Order.objects.filter(
                order_items__product__vendor=user
            ).distinct()
        else:
            return None

        return qs.select_related('customer').prefetch_related(
            'order_items__product__images',
            'order_items__product__vendor__vendor_profile',
        )

    def get_queryset(self):
        user = self.request.user
        if not user.is_authenticated:
            return Order.objects.none()

        if user.is_superuser or user.role == 'ADMIN':
            qs = Order.objects.all()
        elif user.role == 'VENDOR':
            qs = Order.objects.filter(
                order_items__product__vendor=user
            ).distinct()
        else:
            qs = Order.objects.filter(customer=user)

        # Optional status filter
        status_filter = self.request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter.upper())

        return qs.order_by('-created_at')

    def perform_create(self, serializer):
        serializer.save()

    def create(self, request, *args, **kwargs):
        """Create order with proper error handling and vendor email notification."""
        try:
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            self.perform_create(serializer)
            order = serializer.instance
            # Notify vendors asynchronously (fire-and-forget with fail_silently)
            try:
                send_new_order_vendor_email(order)
            except Exception as e:
                print(f"[Email] vendor notification error: {e}")
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except Exception as e:
            print(f"Error creating order: {e}")
            import traceback
            traceback.print_exc()
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    def partial_update(self, request, *args, **kwargs):
        """Handle PATCH – send customer email when status changes to CONFIRMED."""
        order = self.get_object()
        old_status = order.status
        response = super().partial_update(request, *args, **kwargs)
        order.refresh_from_db()
        if old_status != 'CONFIRMED' and order.status == 'CONFIRMED':
            try:
                send_order_confirmed_customer_email(order)
            except Exception as e:
                print(f"[Email] customer confirmation error: {e}")
        return response

    def update(self, request, *args, **kwargs):
        """Handle PUT – send customer email when status changes to CONFIRMED."""
        order = self.get_object()
        old_status = order.status
        response = super().update(request, *args, **kwargs)
        order.refresh_from_db()
        if old_status != 'CONFIRMED' and order.status == 'CONFIRMED':
            try:
                send_order_confirmed_customer_email(order)
            except Exception as e:
                print(f"[Email] customer confirmation error: {e}")
        return response

    # ------------------------------------------------------------------
    # Vendor dashboard – summary stats
    # ------------------------------------------------------------------

    @action(detail=False, methods=['get'], url_path='vendor/dashboard',
            permission_classes=[permissions.IsAuthenticated])
    def vendor_dashboard(self, request):
        """
        GET /api/orders/vendor/dashboard/
        Returns summary stats for the authenticated vendor (or admin).
        """
        base_qs = self._vendor_qs(request.user)
        if base_qs is None:
            return Response({'detail': 'Vendor or admin access required.'},
                            status=status.HTTP_403_FORBIDDEN)

        status_counts = base_qs.values('status').annotate(count=Count('id'))
        counts_by_status = {row['status']: row['count'] for row in status_counts}

        total_revenue = base_qs.filter(
            status__in=['CONFIRMED', 'SHIPPED', 'DELIVERED']
        ).aggregate(revenue=Sum('total_amount'))['revenue'] or 0

        recent_orders = base_qs.order_by('-created_at')[:5]
        recent_serialized = OrderSerializer(
            recent_orders, many=True, context={'request': request}
        ).data

        return Response({
            'total_orders': base_qs.count(),
            'pending': counts_by_status.get('PENDING', 0),
            'confirmed': counts_by_status.get('CONFIRMED', 0),
            'shipped': counts_by_status.get('SHIPPED', 0),
            'delivered': counts_by_status.get('DELIVERED', 0),
            'cancelled': counts_by_status.get('CANCELLED', 0),
            'total_revenue': total_revenue,
            'recent_orders': recent_serialized,
        })

    # ------------------------------------------------------------------
    # Vendor orders page – paginated list
    # ------------------------------------------------------------------

    @action(detail=False, methods=['get'], url_path='vendor/orders',
            permission_classes=[permissions.IsAuthenticated])
    def vendor_orders(self, request):
        """
        GET /api/orders/vendor/orders/
        Paginated order list for the authenticated vendor.
        Supports ?status=PENDING|CONFIRMED|SHIPPED|DELIVERED|CANCELLED
        Supports ?page=<n> (20 orders per page)
        """
        qs = self._vendor_qs(request.user)
        if qs is None:
            return Response({'detail': 'Vendor or admin access required.'},
                            status=status.HTTP_403_FORBIDDEN)

        status_filter = request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter.upper())

        qs = qs.order_by('-created_at')

        paginator = PageNumberPagination()
        paginator.page_size = 20
        page = paginator.paginate_queryset(qs, request)
        if page is not None:
            serializer = OrderSerializer(page, many=True, context={'request': request})
            return paginator.get_paginated_response(serializer.data)

        serializer = OrderSerializer(qs, many=True, context={'request': request})
        return Response(serializer.data)

    # ------------------------------------------------------------------
    # Guest order lookup
    # ------------------------------------------------------------------

    @action(detail=False, methods=['get'], permission_classes=[permissions.AllowAny])
    def guest_order(self, request):
        """Retrieve guest order by reference ID (temporary endpoint)"""
        reference_id = request.query_params.get('ref')
        if not reference_id:
            return Response({'detail': 'Reference ID required'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'detail': 'Order confirmation'}, status=status.HTTP_200_OK)

    # ------------------------------------------------------------------
    # Messaging
    # ------------------------------------------------------------------

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def send_message(self, request, pk=None):
        """Send a message to customer about an order"""
        try:
            order = self.get_object()
            message_text = request.data.get('message', '').strip()
            if not message_text:
                return Response({'detail': 'Message cannot be empty'}, status=status.HTTP_400_BAD_REQUEST)
            message = OrderMessage.objects.create(
                order=order,
                sender=request.user,
                message=message_text
            )
            serializer = OrderMessageSerializer(message, context={'request': request})
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except Exception as e:
            print(f"Error sending message: {e}")
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['get'], permission_classes=[permissions.IsAuthenticated])
    def messages(self, request, pk=None):
        """Get all messages for an order"""
        try:
            order = self.get_object()
            msgs = OrderMessage.objects.filter(order=order)
            serializer = OrderMessageSerializer(msgs, many=True, context={'request': request})
            return Response(serializer.data)
        except Exception as e:
            print(f"Error retrieving messages: {e}")
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
