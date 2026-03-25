from django.urls import path
from . import views

urlpatterns = [
    path('upload-apk/', views.upload_apk, name='upload_apk'),
    path('app-download/', views.app_download, name='app_download'),
]
