import threading
import requests
import os
from rest_framework import viewsets, permissions, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from django.db.models import Q, Sum, Count
from .models import Order, OrderItem, OrderMessage, OrderStatusHistory
from .serializers import OrderSerializer, OrderMessageSerializer, OrderStatusHistorySerializer
from .emails import send_new_order_vendor_email, send_order_confirmed_customer_email


def _send_email_async(fn, *args):
    """Fire-and-forget: run email function in a daemon thread."""
    t = threading.Thread(target=fn, args=args, daemon=True)
    t.start()


def _get_customer_info_for_order(order):
    """Return (name, email, phone) for authenticated or guest order."""
    if order.customer:
        name = order.customer.get_full_name() or order.customer.username or 'Customer'
        email = order.customer.email or ''
        phone = getattr(order.customer, 'phone_number', '') or ''
    else:
        name = getattr(order, 'guest_name', None) or 'Guest'
        email = getattr(order, 'guest_email', None) or ''
        phone = getattr(order, 'guest_phone', None) or ''
    return name, email, phone


def send_order_emails(order):
    """
    POST to the frontend /api/email endpoint for:
      1. Customer order confirmation
      2. Vendor new-order alert
    Called right after an order is created.
    """
    app_url = os.environ.get('NEXT_PUBLIC_APP_URL', 'https://icyuzi.rw')
    email_endpoint = f"{app_url}/api/email"

    customer_name, customer_email, customer_phone = _get_customer_info_for_order(order)

    order_data = {
        "id": order.id,
        "customer_name": customer_name,
        "customer_email": customer_email,
        "customer_phone": customer_phone,
        "shipping_address": order.shipping_address or '',
        "payment_method": order.payment_method or '',
        "total_amount": float(order.total_amount),
        "shipping_cost": float(order.shipping_cost or 0),
        "created_at": order.created_at.isoformat(),
        "order_items": [
            {
                "product_name": item.product.name_en if item.product else "Product",
                "quantity": item.quantity,
                "price": float(item.price),
            }
            for item in order.order_items.select_related('product').all()
        ],
    }

    # 1. Customer order confirmation
    if customer_email:
        try:
            requests.post(
                email_endpoint,
                json={"type": "order_confirmation", "email": customer_email, "data": {"order": order_data}},
                timeout=10,
            )
        except Exception as e:
            print(f"[Email] Customer order confirmation failed: {e}")

    # 2. Vendor new-order alert
    try:
        first_item = order.order_items.select_related('product__vendor__vendor_profile').first()
        if first_item and first_item.product and first_item.product.vendor:
            vendor = first_item.product.vendor
            vendor_email_addr = vendor.email
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            shop_name = getattr(vendor_profile, 'shop_name', '') if vendor_profile else ''
            if vendor_email_addr:
                requests.post(
                    email_endpoint,
                    json={
                        "type": "vendor_alert",
                        "email": vendor_email_addr,
                        "data": {"order": order_data, "vendor": {"shop_name": shop_name}},
                    },
                    timeout=10,
                )
    except Exception as e:
        print(f"[Email] Vendor alert failed: {e}")


def send_status_update_email(order, new_status):
    """
    POST to the frontend /api/email endpoint when order status changes.
    Fires for every status transition (not just CONFIRMED).
    """
    app_url = os.environ.get('NEXT_PUBLIC_APP_URL', 'https://icyuzi.rw')
    email_endpoint = f"{app_url}/api/email"

    customer_name, customer_email, _ = _get_customer_info_for_order(order)

    if not customer_email:
        return

    order_data = {
        "id": order.id,
        "customer_name": customer_name,
        "customer_email": customer_email,
        "shipping_address": order.shipping_address or '',
        "total_amount": float(order.total_amount),
        "order_items": [
            {
                "product_name": item.product.name_en if item.product else "Product",
                "quantity": item.quantity,
                "price": float(item.price),
            }
            for item in order.order_items.select_related('product').all()
        ],
    }

    try:
        requests.post(
            email_endpoint,
            json={"type": "status_update", "email": customer_email, "data": {"order": order_data, "newStatus": new_status}},
            timeout=10,
        )
    except Exception as e:
        print(f"[Email] Status update email failed: {e}")


class AllowAnyUnauthenticatedCreatePermission(permissions.BasePermission):
    """Allow unauthenticated users to create orders (guest checkout) or retrieve a single order by ID."""

    def has_permission(self, request, view):
        if view.action in ('create', 'retrieve'):
            return True
        return request.user and request.user.is_authenticated


class OrderViewSet(viewsets.ModelViewSet):
    serializer_class = OrderSerializer
    permission_classes = [AllowAnyUnauthenticatedCreatePermission]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context

    def list(self, request, *args, **kwargs):
        """
        Override list() so that an unexpected error during queryset
        construction or serialisation returns a JSON 200 (empty list)
        rather than an HTML 500. The mobile app shows the server-error
        message verbatim on the "My Orders" screen, so any bug here is
        immediately visible to end users. Logging is still emitted so
        the underlying cause can be diagnosed from Railway logs.
        """
        try:
            return super().list(request, *args, **kwargs)
        except Exception as e:
            import traceback
            print(f"[OrderViewSet.list] unhandled error: {e}")
            traceback.print_exc()
            return Response(
                {'results': [], 'count': 0, 'next': None, 'previous': None,
                 'detail': 'Could not load orders right now. Please try again.'},
                status=status.HTTP_200_OK,
            )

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
            return Order.objects.select_related('customer').prefetch_related(
                'order_items__product__images',
                'order_items__product__vendor__vendor_profile',
            )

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

        # Optional vendor filter. Two shapes are supported:
        #   ?vendor=<int>  — admin scoping the list to one vendor's orders
        #   ?vendor=me     — the authenticated vendor's own orders (used by
        #                    the Flutter "My Orders" tab). Without the
        #                    special-case, Django coerced the literal "me"
        #                    via vendor_id=, raised ValueError at the DB
        #                    layer, and the whole endpoint 500'd.
        # For VENDOR/customer roles get_queryset is already scoped above —
        # passing ?vendor=me is then a no-op on top of that scope and
        # passing ?vendor=<someone-else's-id> stays a no-op because the
        # vendor's orders are already filtered to their own products.
        vendor_id = self.request.query_params.get('vendor')
        if vendor_id:
            if str(vendor_id).lower() == 'me':
                vendor_id = user.id
            try:
                vendor_id_int = int(vendor_id)
            except (TypeError, ValueError):
                # Unknown shape → return empty rather than 500. Mobile
                # clients can then render an empty state cleanly.
                return Order.objects.none()
            qs = qs.filter(order_items__product__vendor_id=vendor_id_int).distinct()

        # Optional source filter — separates system (website) orders from
        # WhatsApp / manual orders on the admin orders page. Frontend tabs
        # pass ?order_source=WEBSITE or =WHATSAPP; absent param means "all".
        source_filter = self.request.query_params.get('order_source') or self.request.query_params.get('source')
        if source_filter:
            qs = qs.filter(order_source=source_filter.upper())

        # Optional "guest-only" / "authed-only" filter — the admin UI's
        # "Guest orders" tab passes is_guest=1 to surface every order with
        # customer=NULL (WhatsApp orders + guest website checkouts).
        is_guest = self.request.query_params.get('is_guest')
        if is_guest in ('1', 'true', 'True'):
            qs = qs.filter(customer__isnull=True)
        elif is_guest in ('0', 'false', 'False'):
            qs = qs.filter(customer__isnull=False)

        return qs.select_related('customer').prefetch_related(
            'order_items__product__images',
            'order_items__product__vendor__vendor_profile',
        ).order_by('-created_at')

    def perform_create(self, serializer):
        serializer.save()

    def create(self, request, *args, **kwargs):
        """Create order with proper error handling and vendor email notification."""
        try:
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            self.perform_create(serializer)
            order = serializer.instance
            # Django send_mail fallback (vendor notification)
            _send_email_async(send_new_order_vendor_email, order)
            # Frontend /api/email calls: customer confirmation + vendor alert
            _send_email_async(send_order_emails, order)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except Exception as e:
            print(f"Error creating order: {e}")
            import traceback
            traceback.print_exc()
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)

    def _record_status_change(self, order, new_status, note=''):
        OrderStatusHistory.objects.create(
            order=order,
            status=new_status,
            note=note,
            changed_by=self.request.user if self.request.user.is_authenticated else None,
        )

    def partial_update(self, request, *args, **kwargs):
        """Handle PATCH – send customer email on any status change."""
        order = self.get_object()
        new_status = request.data.get('status')
        if new_status == 'CANCELLED':
            if order.customer != request.user:
                raise PermissionDenied("Only the order owner can cancel.")
            if order.status != 'PENDING':
                raise ValidationError("Only PENDING orders can be cancelled.")
        old_status = order.status
        response = super().partial_update(request, *args, **kwargs)
        order.refresh_from_db()
        if order.status != old_status:
            self._record_status_change(order, order.status, request.data.get('note', ''))
            # Django send_mail fallback (CONFIRMED only)
            if old_status != 'CONFIRMED' and order.status == 'CONFIRMED':
                _send_email_async(send_order_confirmed_customer_email, order)
            # Frontend /api/email for any status change
            _send_email_async(send_status_update_email, order, order.status)
        return response

    def perform_destroy(self, instance):
        """Only admins/superusers may delete orders."""
        user = self.request.user
        if not (user.is_superuser or getattr(user, 'role', '') == 'ADMIN'):
            raise PermissionDenied("Only admins can delete orders.")
        instance.delete()

    def update(self, request, *args, **kwargs):
        """Handle PUT – send customer email on any status change."""
        order = self.get_object()
        old_status = order.status
        response = super().update(request, *args, **kwargs)
        order.refresh_from_db()
        if order.status != old_status:
            self._record_status_change(order, order.status, request.data.get('note', ''))
            # Django send_mail fallback (CONFIRMED only)
            if old_status != 'CONFIRMED' and order.status == 'CONFIRMED':
                _send_email_async(send_order_confirmed_customer_email, order)
            # Frontend /api/email for any status change
            _send_email_async(send_status_update_email, order, order.status)
        return response

    @action(detail=True, methods=['get'], url_path='tracking',
            permission_classes=[permissions.IsAuthenticated])
    def tracking(self, request, pk=None):
        """
        GET /api/orders/<id>/tracking/
        Returns current status + full status history timeline.
        Accessible by: order owner, vendor of any item, admin.
        """
        order = self.get_object()
        user = request.user
        is_privileged = user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'MODERATOR', 'SUPPORT'}
        is_owner = order.customer == user
        is_vendor = (
            not is_privileged and not is_owner
            and OrderItem.objects.filter(order=order, product__vendor=user).exists()
        )
        if not (is_owner or is_privileged or is_vendor):
            return Response({'detail': 'Forbidden.'}, status=status.HTTP_403_FORBIDDEN)

        history = OrderStatusHistory.objects.filter(order=order)
        return Response({
            'order_id': order.id,
            'current_status': order.status,
            'timeline': OrderStatusHistorySerializer(history, many=True).data,
        })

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
    def confirm_payment(self, request, pk=None):
        """
        POST /api/orders/{id}/confirm_payment/

        Vendor marks a pay-on-delivery order as PAID after the customer
        has handed over cash.  Only the order's vendor (or an admin) may
        call this.  Returns the updated OrderSerializer payload so the
        frontend can refresh in place.
        """
        order = self.get_object()
        user = request.user
        is_admin = user.is_superuser or getattr(user, 'role', '') == 'ADMIN'
        is_vendor = OrderItem.objects.filter(order=order, product__vendor=user).exists()

        if not (is_admin or is_vendor):
            raise PermissionDenied("Only the order's vendor can confirm payment.")

        if order.payment_status == 'PAID':
            return Response({'detail': 'Payment already confirmed.'}, status=status.HTTP_400_BAD_REQUEST)

        if order.payment_method not in ('pay_on_delivery', 'cash', 'cash_on_delivery'):
            return Response(
                {'detail': 'Payment confirmation is only for pay-on-delivery orders.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        order.payment_status = 'PAID'
        order.save(update_fields=['payment_status'])
        self._record_status_change(order, order.status, 'Payment confirmed by vendor')

        return Response(OrderSerializer(order, context={'request': request}).data)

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

    @action(detail=True, methods=['post'], permission_classes=[permissions.AllowAny],
            url_path='track-whatsapp')
    def track_whatsapp(self, request, pk=None):
        """POST /api/orders/<pk>/track-whatsapp/ — record a WhatsApp notification tap."""
        from django.db.models import F
        from users.models import VendorProfile

        order = self.get_object()

        if not order.whatsapp_notified:
            order.whatsapp_notified = True
            order.save(update_fields=['whatsapp_notified'])

        # Increment whatsapp_clicks on the vendor whose product(s) are in the order
        vendor_ids = order.items.values_list('product__vendor_id', flat=True).distinct()
        VendorProfile.objects.filter(user_id__in=vendor_ids).update(
            whatsapp_clicks=F('whatsapp_clicks') + 1
        )

        return Response({'status': 'success'})
