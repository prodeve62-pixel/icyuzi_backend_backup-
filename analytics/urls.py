from django.urls import path
from .views import TrackDownloadView, TrackVisitView

urlpatterns = [
    path('track-download/', TrackDownloadView.as_view(), name='track_download'),
    path('track-visit/',    TrackVisitView.as_view(),    name='track_visit'),
]
