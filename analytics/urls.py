from django.urls import path
from .views import PlatformStatsView, TrackDownloadView, TrackVisitView

urlpatterns = [
    path('track-download/', TrackDownloadView.as_view(), name='track_download'),
    path('track-visit/',    TrackVisitView.as_view(),    name='track_visit'),
    # Public: real platform totals for the About page (see the view).
    path('platform-stats/', PlatformStatsView.as_view(), name='platform_stats'),
]
