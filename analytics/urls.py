from django.urls import path
from .views import TrackDownloadView

urlpatterns = [
    path('track-download/', TrackDownloadView.as_view(), name='track_download'),
]
