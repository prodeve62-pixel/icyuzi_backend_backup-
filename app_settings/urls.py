from django.urls import path
from .views import AppDownloadView, MaintenanceModeView

urlpatterns = [
    path('app-download/', AppDownloadView.as_view(), name='app_download'),
    path('maintenance/', MaintenanceModeView.as_view(), name='maintenance_mode'),
]
