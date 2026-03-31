from django.urls import path
from .views import NotificationListView, NotificationDetailView, MarkAllReadView

urlpatterns = [
    # mark-all-read MUST be before <int:pk>/ to avoid routing ambiguity
    path('mark-all-read/', MarkAllReadView.as_view(), name='notification-mark-all-read'),
    path('', NotificationListView.as_view(), name='notification-list'),
    path('<int:pk>/', NotificationDetailView.as_view(), name='notification-detail'),
]
