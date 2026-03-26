from django.urls import path
from .views import AppDownloadView

urlpatterns = [
    path('app-download/', AppDownloadView.as_view(), name='app_download'),
]
