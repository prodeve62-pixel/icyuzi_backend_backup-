"""
DRF views for the bookings app.

Endpoint surface
────────────────
GET    /api/service-bookings/                  → list (filtered by role)
POST   /api/service-bookings/                  → create (auth or guest)
GET    /api/service-bookings/<id>/             → retrieve (owner / vendor / admin)
PATCH  /api/service-bookings/<id>/             → customer can edit requirements
POST   /api/service-bookings/<id>/confirm/     → vendor confirms
POST   /api/service-bookings/<id>/reject/      → vendor rejects
POST   /api/service-bookings/<id>/in_progress/ → vendor marks in progress
POST   /api/service-bookings/<id>/complete/    → vendor marks complete
POST   /api/service-bookings/<id>/cancel/      → customer/vendor cancels
GET    /api/service-bookings/stats/            → counts by status (per role)

List filtering
──────────────
- Anonymous users: 403 (POST is allowed via AllowAny on create)
- Customer: only sees their own bookings (customer=self)
- Vendor:   only sees bookings where vendor=self
- Admin / staff: sees everything; supports ?vendor=<id>, ?customer=<id>, ?status=<>
"""

import logging

from django.db.models import Q
from rest_framework import status, viewsets, permissions
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response

from users.permissions import IsStaffRole
from .models import ServiceBooking
from .serializers import (
    ServiceBookingSerializer,
    ServiceBookingStatusActionSerializer,
)

log = logging.getLogger(__name__)


class ServiceBookingViewSet(viewsets.ModelViewSet):
    """All booking endpoints. Auth is open on create (guests bookings), but
    list/retrieve/update is gated to the booking's actors plus staff."""

    serializer_class = ServiceBookingSerializer

    def get_permissions(self):
        # Anyone (logged in or not) may submit a booking. Everything else
        # requires authentication; ownership is enforced per-object below.
        if self.action == 'create':
            return [permissions.AllowAny()]
        return [permissions.IsAuthenticated()]

    # ── Queryset / object-level scoping ────────────────────────────────
    def get_queryset(self):
        qs = (
            ServiceBooking.objects
            .select_related('product', 'customer', 'vendor')
            .prefetch_related('product__images')
        )

        user = self.request.user
        if not user or not user.is_authenticated:
            # Defensive: should never get here because non-create actions
            # require auth, but if it does, return nothing.
            return qs.none()

        is_admin = (
            user.is_superuser
            or getattr(user, 'role', '') in {'ADMIN', 'MODERATOR', 'SUPPORT', 'FINANCE'}
        )

        if is_admin:
            # Staff sees everything; allow filtering by ?vendor / ?customer.
            vendor_id   = self.request.query_params.get('vendor')
            customer_id = self.request.query_params.get('customer')
            if vendor_id:
                qs = qs.filter(vendor_id=vendor_id)
            if customer_id:
                qs = qs.filter(customer_id=customer_id)
        else:
            # Vendors see what they received; customers see what they sent.
            # The OR covers vendors who also browse as customers.
            qs = qs.filter(Q(vendor=user) | Q(customer=user))

        # ── Common filters ────────────────────────────────────────────
        status_filter = self.request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter.upper())

        product_filter = self.request.query_params.get('product')
        if product_filter:
            qs = qs.filter(product_id=product_filter)

        date_from = self.request.query_params.get('date_from')
        date_to   = self.request.query_params.get('date_to')
        if date_from:
            qs = qs.filter(service_date__gte=date_from)
        if date_to:
            qs = qs.filter(service_date__lte=date_to)

        return qs

    # ── Ownership guard for retrieve / update ─────────────────────────
    def _ensure_actor(self, booking):
        """Raise 403 if the requester is neither customer nor vendor nor admin."""
        u = self.request.user
        if not u or not u.is_authenticated:
            raise PermissionDenied()
        is_admin = (
            u.is_superuser
            or getattr(u, 'role', '') in {'ADMIN', 'MODERATOR', 'SUPPORT', 'FINANCE'}
        )
        if is_admin:
            return
        if booking.vendor_id == u.id or booking.customer_id == u.id:
            return
        raise PermissionDenied('You can only view your own bookings.')

    def retrieve(self, request, *args, **kwargs):
        booking = self.get_object()
        self._ensure_actor(booking)
        return super().retrieve(request, *args, **kwargs)

    def update(self, request, *args, **kwargs):
        booking = self.get_object()
        self._ensure_actor(booking)
        # Customers may only patch a narrow set of fields (requirements,
        # service_date, service_time). Vendors may patch service_location +
        # duration_hours. Status moves go through the action endpoints.
        u = request.user
        editable_by_customer = {
            'requirements', 'service_date', 'service_time', 'package_name',
            'package_price', 'service_location',
        }
        editable_by_vendor = {
            'service_location', 'duration_hours', 'service_date', 'service_time',
        }
        allowed = editable_by_vendor if booking.vendor_id == u.id else editable_by_customer
        # Disallow patches once the booking is no longer pending — confirmed
        # bookings should be edited via direct messaging.
        if booking.status != ServiceBooking.STATUS_PENDING and not (
            u.is_superuser or getattr(u, 'role', '') == 'ADMIN'
        ):
            return Response(
                {'detail': 'Confirmed / completed bookings cannot be edited. Chat with the other party to amend.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        disallowed = set(request.data.keys()) - allowed - {'product'}
        if disallowed:
            return Response(
                {'detail': f'You are not allowed to edit: {", ".join(sorted(disallowed))}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        return self.update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        # Hard-delete only for admins. Customers/vendors should cancel instead.
        u = request.user
        if not (u.is_superuser or getattr(u, 'role', '') == 'ADMIN'):
            raise PermissionDenied('Bookings cannot be deleted. Cancel instead.')
        return super().destroy(request, *args, **kwargs)

    # ── Vendor lifecycle actions ───────────────────────────────────────
    def _require_vendor(self, booking):
        u = self.request.user
        is_admin = (
            u.is_superuser
            or getattr(u, 'role', '') in {'ADMIN', 'MODERATOR', 'SUPPORT'}
        )
        if booking.vendor_id != u.id and not is_admin:
            raise PermissionDenied('Only the vendor may perform this action.')

    def _require_actor(self, booking):
        # Vendor OR customer OR admin
        self._ensure_actor(booking)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        booking = self.get_object()
        self._require_vendor(booking)
        if booking.status not in (booking.STATUS_PENDING,):
            return Response({'detail': f'Only PENDING bookings can be confirmed (current: {booking.status}).'}, status=400)
        s = ServiceBookingStatusActionSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        booking.confirm(response=s.validated_data.get('response', ''))
        return Response(self.get_serializer(booking).data)

    @action(detail=True, methods=['post'])
    def reject(self, request, pk=None):
        booking = self.get_object()
        self._require_vendor(booking)
        if booking.status != booking.STATUS_PENDING:
            return Response({'detail': f'Only PENDING bookings can be rejected (current: {booking.status}).'}, status=400)
        s = ServiceBookingStatusActionSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        booking.reject(response=s.validated_data.get('response', ''))
        return Response(self.get_serializer(booking).data)

    @action(detail=True, methods=['post'], url_path='in-progress')
    def mark_in_progress(self, request, pk=None):
        booking = self.get_object()
        self._require_vendor(booking)
        if booking.status not in (booking.STATUS_CONFIRMED,):
            return Response({'detail': f'Only CONFIRMED bookings can be moved to in-progress (current: {booking.status}).'}, status=400)
        booking.mark_in_progress()
        return Response(self.get_serializer(booking).data)

    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        booking = self.get_object()
        self._require_vendor(booking)
        if booking.status not in (booking.STATUS_CONFIRMED, booking.STATUS_IN_PROGRESS):
            return Response({'detail': f'Only confirmed / in-progress bookings can be completed (current: {booking.status}).'}, status=400)
        booking.mark_complete()
        return Response(self.get_serializer(booking).data)

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        booking = self.get_object()
        self._require_actor(booking)
        if booking.status in (booking.STATUS_COMPLETED, booking.STATUS_CANCELLED, booking.STATUS_REJECTED):
            return Response({'detail': f'Cannot cancel a booking in status {booking.status}.'}, status=400)
        s = ServiceBookingStatusActionSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        booking.cancel(reason=s.validated_data.get('reason', ''))
        return Response(self.get_serializer(booking).data)

    # ── Stats endpoint for dashboard widgets ──────────────────────────
    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Return per-status counts for the current user's bookings."""
        qs = self.get_queryset()
        # values_list + Counter is faster than 6 separate .count()s.
        from collections import Counter
        counts = Counter(qs.values_list('status', flat=True))
        return Response({
            'pending':     counts.get(ServiceBooking.STATUS_PENDING, 0),
            'confirmed':   counts.get(ServiceBooking.STATUS_CONFIRMED, 0),
            'in_progress': counts.get(ServiceBooking.STATUS_IN_PROGRESS, 0),
            'completed':   counts.get(ServiceBooking.STATUS_COMPLETED, 0),
            'rejected':    counts.get(ServiceBooking.STATUS_REJECTED, 0),
            'cancelled':   counts.get(ServiceBooking.STATUS_CANCELLED, 0),
            'total':       sum(counts.values()),
        })
