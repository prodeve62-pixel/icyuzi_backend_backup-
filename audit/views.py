from django.db.models import Q
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from users.permissions import IsAdminRole
from products.pagination import AdminPagination

from .models import ActivityLog
from .serializers import ActivityLogSerializer


class ActivityLogViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Read-only audit trail — ``GET /api/admin/activity-logs/``.

    Admin / superuser only. The log is immutable, so no create/update/delete
    routes are exposed. Supported query params:

      ?action=CREATE|UPDATE|DELETE
      ?model=products.Product        (exact model_label)
      ?actor=<user id>
      ?search=<text>                 (object_repr / actor_label / model_label)
      ?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD
      ?page=&page_size=              (AdminPagination — default 100, max 500)
    """
    serializer_class = ActivityLogSerializer
    permission_classes = [IsAuthenticated, IsAdminRole]
    pagination_class = AdminPagination

    def get_queryset(self):
        qs = ActivityLog.objects.select_related('actor').all()
        p = self.request.query_params

        action_val = (p.get('action') or '').strip().upper()
        if action_val in {ActivityLog.ACTION_CREATE, ActivityLog.ACTION_UPDATE,
                          ActivityLog.ACTION_DELETE}:
            qs = qs.filter(action=action_val)

        model_val = (p.get('model') or '').strip()
        if model_val:
            qs = qs.filter(model_label=model_val)

        actor_val = (p.get('actor') or '').strip()
        if actor_val.isdigit():
            qs = qs.filter(actor_id=int(actor_val))

        start = (p.get('start_date') or '').strip()
        if start:
            qs = qs.filter(created_at__date__gte=start)
        end = (p.get('end_date') or '').strip()
        if end:
            qs = qs.filter(created_at__date__lte=end)

        search = (p.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(object_repr__icontains=search)
                | Q(actor_label__icontains=search)
                | Q(model_label__icontains=search)
                | Q(object_pk__iexact=search)
            )
        return qs

    @action(detail=False, methods=['get'])
    def meta(self, request):
        """Filter-dropdown options: distinct models and the action choices."""
        models = list(
            ActivityLog.objects.order_by('model_label')
            .values_list('model_label', flat=True).distinct()
        )
        return Response({
            'models': models,
            'actions': [c[0] for c in ActivityLog.ACTION_CHOICES],
        })
