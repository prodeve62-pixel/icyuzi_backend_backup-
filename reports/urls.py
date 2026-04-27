from django.urls import path
from .views import ReportCreateView, AdminReportListView, review_report

urlpatterns = [
    path('reports/', ReportCreateView.as_view(), name='report-create'),
    path('admin/reports/', AdminReportListView.as_view(), name='admin-report-list'),
    path('admin/reports/<int:pk>/review/', review_report, name='admin-report-review'),
]
