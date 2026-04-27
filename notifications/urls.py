from django.urls import path
from .views import (
    NotificationListView,
    NotificationDetailView,
    MarkNotificationReadView,
    MarkNotificationUnreadView,
    MarkAllReadView,
    UnreadCountView,
    BroadcastNotificationView,
)

urlpatterns = [
    # Fixed paths MUST precede the <int:pk>/ wildcard
    path('read-all/',        MarkAllReadView.as_view(),            name='notification-read-all'),
    path('mark-all-read/',   MarkAllReadView.as_view(),            name='notification-mark-all-read'),
    path('unread-count/',    UnreadCountView.as_view(),            name='notification-unread-count'),
    path('broadcast/',       BroadcastNotificationView.as_view(),  name='notification-broadcast'),
    path('',                 NotificationListView.as_view(),       name='notification-list'),
    path('<int:pk>/',        NotificationDetailView.as_view(),     name='notification-detail'),
    path('<int:pk>/read/',   MarkNotificationReadView.as_view(),   name='notification-read'),
    path('<int:pk>/unread/', MarkNotificationUnreadView.as_view(), name='notification-unread'),
]
