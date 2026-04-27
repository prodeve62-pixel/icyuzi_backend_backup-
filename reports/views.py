from django.utils import timezone
from rest_framework import generics, permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from .models import Report
from .serializers import ReportSerializer, ReportAdminSerializer


class ReportCreateView(generics.CreateAPIView):
    serializer_class = ReportSerializer
    permission_classes = [permissions.IsAuthenticated]


class AdminReportListView(generics.ListAPIView):
    serializer_class = ReportAdminSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        if not (user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'MODERATOR'}):
            return Report.objects.none()
        qs = Report.objects.select_related('reporter', 'reviewed_by', 'shop', 'product').all()
        status_filter = self.request.query_params.get('status')
        if status_filter:
            qs = qs.filter(status=status_filter)
        return qs


@api_view(['PATCH'])
@permission_classes([permissions.IsAuthenticated])
def review_report(request, pk):
    user = request.user
    if not (user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'MODERATOR'}):
        return Response({'detail': 'Forbidden.'}, status=status.HTTP_403_FORBIDDEN)

    try:
        report = Report.objects.get(pk=pk)
    except Report.DoesNotExist:
        return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

    new_status = request.data.get('status')
    if new_status not in {'REVIEWED', 'RESOLVED', 'DISMISSED'}:
        return Response({'detail': 'Invalid status.'}, status=status.HTTP_400_BAD_REQUEST)

    report.status = new_status
    report.admin_note = request.data.get('admin_note', report.admin_note)
    report.reviewed_by = user
    report.reviewed_at = timezone.now()
    report.save()
    return Response(ReportAdminSerializer(report).data)
