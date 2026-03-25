from django.urls import path
from .views import AppDownloadView, upload_apk

urlpatterns = [
    path('app-download/', AppDownloadView.as_view(), name='app_download'),
    path('upload-apk/', upload_apk, name='upload_apk'),
]
