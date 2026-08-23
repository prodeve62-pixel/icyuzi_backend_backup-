from django.urls import path
from .views import (
    AppDownloadView,
    MaintenanceModeView,
    TeamMemberDetailView,
    TeamMemberListView,
)

urlpatterns = [
    path('app-download/', AppDownloadView.as_view(), name='app_download'),
    path('maintenance/', MaintenanceModeView.as_view(), name='maintenance_mode'),
    path('team/', TeamMemberListView.as_view(), name='team_members'),
    path('team/<int:pk>/', TeamMemberDetailView.as_view(), name='team_member_detail'),
]
