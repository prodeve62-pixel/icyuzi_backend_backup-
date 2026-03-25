from django.urls import path
from .views import AppDownloadView, CloudinarySignatureView

urlpatterns = [
    path('generate-signature/', CloudinarySignatureView.as_view(), name='cloudinary_signature'),
    path('app-download/', AppDownloadView.as_view(), name='app_download'),
]
