from django.urls import path
from .views import (
    NotificationListView,
    NotificationDetailView,
    MarkAllReadView,
    MarkNotificationUnreadView,
    BroadcastNotificationView,
)

urlpatterns = [
    # Fixed paths MUST precede the <int:pk>/ pattern
    path('mark-all-read/', MarkAllReadView.as_view(), name='notification-mark-all-read'),
    path('broadcast/', BroadcastNotificationView.as_view(), name='notification-broadcast'),
    path('', NotificationListView.as_view(), name='notification-list'),
    path('<int:pk>/', NotificationDetailView.as_view(), name='notification-detail'),
    path('<int:pk>/unread/', MarkNotificationUnreadView.as_view(), name='notification-unread'),
]
