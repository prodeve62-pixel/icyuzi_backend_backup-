from django.db.models import Avg, Count, Q, F, ExpressionWrapper, DurationField
from django.utils import timezone
from datetime import timedelta

from rest_framework import generics, permissions, status, viewsets, filters
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from .models import SupportTicket, SupportTicketMessage, SupportTicketRating
from .serializers import (
    SupportTicketListSerializer,
    SupportTicketDetailSerializer,
    SupportTicketCreateSerializer,
    SupportTicketMessageSerializer,
    SupportTicketRatingSerializer,
)


STAFF_ROLES = {'ADMIN', 'SUPPORT', 'MODERATOR'}


def _is_staff(user):
    if not (user and user.is_authenticated):
        return False
    if user.is_superuser:
        return True
    return getattr(user, 'role', '') in STAFF_ROLES


class SupportTicketViewSet(viewsets.ModelViewSet):
    """
    Customers see their own tickets. Staff (ADMIN/SUPPORT/MODERATOR/superuser)
    see every ticket and can patch status/priority/assignment.

    Create is open to anyone — guests submit with guest_name + guest_email.
    """
    queryset = SupportTicket.objects.all()
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['subject', 'guest_email', 'guest_name', 'user__username', 'user__email']
    ordering_fields = ['created_at', 'updated_at', 'status', 'priority']

    def get_permissions(self):
        if self.action == 'create':
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_serializer_class(self):
        if self.action == 'create':
            return SupportTicketCreateSerializer
        if self.action in ('retrieve',):
            return SupportTicketDetailSerializer
        return SupportTicketListSerializer

    def get_queryset(self):
        user = self.request.user
        qs = SupportTicket.objects.select_related('user', 'assigned_to').prefetch_related('messages', 'rating')

        if _is_staff(user):
            # Optional filters for staff
            status_val = self.request.query_params.get('status')
            if status_val:
                qs = qs.filter(status=status_val.upper())
            category_val = self.request.query_params.get('category')
            if category_val:
                qs = qs.filter(category=category_val.upper())
            assigned = self.request.query_params.get('assigned_to')
            if assigned == 'me':
                qs = qs.filter(assigned_to=user)
            elif assigned == 'unassigned':
                qs = qs.filter(assigned_to__isnull=True)
            elif assigned and assigned.isdigit():
                qs = qs.filter(assigned_to_id=int(assigned))
            return qs

        if user.is_authenticated:
            return qs.filter(user=user)
        return SupportTicket.objects.none()

    def create(self, request, *args, **kwargs):
        ser = SupportTicketCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        body = ser.validated_data.pop('body')
        guest_name = ser.validated_data.pop('guest_name', '') or ''
        guest_email = ser.validated_data.pop('guest_email', '') or ''

        user = request.user if request.user.is_authenticated else None
        if not user:
            if not guest_email:
                return Response(
                    {'detail': 'guest_email is required for guest tickets.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        ticket = SupportTicket.objects.create(
            user=user,
            guest_name='' if user else guest_name,
            guest_email='' if user else guest_email,
            **ser.validated_data,
        )
        SupportTicketMessage.objects.create(
            ticket=ticket,
            sender=user,
            sender_role='CUSTOMER',
            body=body,
        )
        return Response(SupportTicketDetailSerializer(ticket).data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        if not _is_staff(request.user):
            return Response({'detail': 'Forbidden.'}, status=status.HTTP_403_FORBIDDEN)
        ticket = self.get_object()
        allowed = {'status', 'priority', 'category', 'assigned_to'}
        changed_status = False
        for k, v in request.data.items():
            if k not in allowed:
                continue
            if k == 'assigned_to':
                if v in (None, '', 'null'):
                    ticket.assigned_to = None
                else:
                    try:
                        from django.contrib.auth import get_user_model
                        UserModel = get_user_model()
                        ticket.assigned_to = UserModel.objects.get(pk=int(v))
                    except (UserModel.DoesNotExist, ValueError, TypeError):
                        return Response({'detail': 'Invalid assigned_to user id.'}, status=status.HTTP_400_BAD_REQUEST)
            else:
                if k == 'status' and (v or '').upper() != ticket.status:
                    changed_status = True
                setattr(ticket, k, (v or '').upper() if isinstance(v, str) else v)
        if changed_status:
            now = timezone.now()
            if ticket.status == 'RESOLVED' and not ticket.resolved_at:
                ticket.resolved_at = now
            if ticket.status == 'CLOSED' and not ticket.closed_at:
                ticket.closed_at = now
            if ticket.status == 'OPEN':
                ticket.resolved_at = None
                ticket.closed_at = None
        ticket.save()
        return Response(SupportTicketDetailSerializer(ticket).data)

    @action(detail=True, methods=['post'], url_path='messages', permission_classes=[IsAuthenticated])
    def add_message(self, request, pk=None):
        ticket = self.get_object()
        body = (request.data.get('body') or '').strip()
        if not body:
            return Response({'detail': 'Message body is required.'}, status=status.HTTP_400_BAD_REQUEST)

        is_staff_user = _is_staff(request.user)
        is_owner = ticket.user_id == request.user.id
        if not (is_staff_user or is_owner):
            return Response({'detail': 'Forbidden.'}, status=status.HTTP_403_FORBIDDEN)

        msg = SupportTicketMessage.objects.create(
            ticket=ticket,
            sender=request.user,
            sender_role='STAFF' if is_staff_user else 'CUSTOMER',
            body=body,
        )
        if is_staff_user and ticket.first_response_at is None:
            ticket.first_response_at = msg.created_at
        # Re-open if customer is replying to a resolved ticket.
        if not is_staff_user and ticket.status in ('RESOLVED',):
            ticket.status = 'OPEN'
            ticket.resolved_at = None
        # Bump status to IN_PROGRESS the moment a staff member engages.
        if is_staff_user and ticket.status == 'OPEN':
            ticket.status = 'IN_PROGRESS'
        ticket.save(update_fields=['first_response_at', 'status', 'resolved_at', 'updated_at'])
        return Response(SupportTicketMessageSerializer(msg).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='rate', permission_classes=[IsAuthenticated])
    def rate(self, request, pk=None):
        ticket = self.get_object()
        if ticket.user_id != request.user.id:
            return Response({'detail': 'Only the ticket author can rate.'}, status=status.HTTP_403_FORBIDDEN)
        if ticket.status not in ('RESOLVED', 'CLOSED'):
            return Response({'detail': 'Ticket must be resolved or closed before rating.'}, status=status.HTTP_400_BAD_REQUEST)

        ser = SupportTicketRatingSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rating, _ = SupportTicketRating.objects.update_or_create(
            ticket=ticket,
            defaults={'score': ser.validated_data['score'], 'comment': ser.validated_data.get('comment', '')},
        )
        return Response(SupportTicketRatingSerializer(rating).data, status=status.HTTP_200_OK)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def support_stats(request):
    """Admin overview metrics for the dashboard card."""
    if not _is_staff(request.user):
        return Response({'detail': 'Forbidden.'}, status=status.HTTP_403_FORBIDDEN)

    now = timezone.now()
    last_30 = now - timedelta(days=30)
    prev_30 = now - timedelta(days=60)

    open_now = SupportTicket.objects.filter(status__in=['OPEN', 'IN_PROGRESS']).count()
    resolved_30 = SupportTicket.objects.filter(status__in=['RESOLVED', 'CLOSED'], resolved_at__gte=last_30).count()
    resolved_prev = SupportTicket.objects.filter(status__in=['RESOLVED', 'CLOSED'], resolved_at__gte=prev_30, resolved_at__lt=last_30).count()

    # Average response time over the last 30 days (in hours).
    responded = SupportTicket.objects.filter(first_response_at__isnull=False, created_at__gte=last_30).annotate(
        response_delta=ExpressionWrapper(F('first_response_at') - F('created_at'), output_field=DurationField())
    )
    avg_resp = responded.aggregate(avg=Avg('response_delta')).get('avg')
    avg_hours = round(avg_resp.total_seconds() / 3600, 1) if avg_resp else None

    csat = SupportTicketRating.objects.filter(created_at__gte=last_30).aggregate(avg=Avg('score')).get('avg')
    csat_score = round(float(csat), 2) if csat is not None else None

    def pct_change(curr, prev):
        if prev in (None, 0):
            return None
        return round(((curr - prev) / prev) * 100, 1)

    return Response({
        'open_tickets': open_now,
        'resolved_tickets': resolved_30,
        'resolved_tickets_change': pct_change(resolved_30, resolved_prev),
        'avg_response_time_hours': avg_hours,
        'csat_score': csat_score,
    })
