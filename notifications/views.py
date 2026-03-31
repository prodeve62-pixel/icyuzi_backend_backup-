from django.contrib.auth import get_user_model
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Notification
from .serializers import NotificationSerializer

User = get_user_model()


class NotificationListView(generics.ListAPIView):
    """
    GET  — returns the authenticated user's notifications (newest first).
    POST — admin only: creates a direct notification for a specific recipient.
    """
    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return Notification.objects.filter(recipient=self.request.user)

    def post(self, request):
        if not request.user.is_staff:
            return Response({'detail': 'Admin access required.'}, status=status.HTTP_403_FORBIDDEN)

        recipient_id = request.data.get('recipient')
        title = (request.data.get('title') or '').strip()
        message = (request.data.get('message') or '').strip()
        link = (request.data.get('link') or '').strip()

        errors = {}
        if not recipient_id:
            errors['recipient'] = 'This field is required.'
        if not title:
            errors['title'] = 'This field is required.'
        if not message:
            errors['message'] = 'This field is required.'
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        try:
            recipient = User.objects.get(pk=recipient_id)
        except User.DoesNotExist:
            return Response({'recipient': 'User not found.'}, status=status.HTTP_400_BAD_REQUEST)

        notification = Notification.objects.create(
            recipient=recipient,
            title=title,
            message=message,
            link=link,
        )
        return Response(NotificationSerializer(notification).data, status=status.HTTP_201_CREATED)


class NotificationDetailView(APIView):
    """PATCH to mark read, DELETE to remove — scoped to request.user."""
    permission_classes = [IsAuthenticated]

    def _get_notification(self, pk, user):
        try:
            return Notification.objects.get(pk=pk, recipient=user)
        except Notification.DoesNotExist:
            return None

    def patch(self, request, pk):
        notification = self._get_notification(pk, request.user)
        if not notification:
            return Response({'detail': 'Notification not found.'}, status=status.HTTP_404_NOT_FOUND)
        notification.is_read = True
        notification.save(update_fields=['is_read'])
        return Response(NotificationSerializer(notification).data)

    def delete(self, request, pk):
        notification = self._get_notification(pk, request.user)
        if not notification:
            return Response({'detail': 'Notification not found.'}, status=status.HTTP_404_NOT_FOUND)
        notification.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class MarkNotificationUnreadView(APIView):
    """PATCH /api/notifications/<pk>/unread/ — sets is_read = False."""
    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        try:
            notification = Notification.objects.get(pk=pk, recipient=request.user)
        except Notification.DoesNotExist:
            return Response({'detail': 'Notification not found.'}, status=status.HTTP_404_NOT_FOUND)
        notification.is_read = False
        notification.save(update_fields=['is_read'])
        return Response(NotificationSerializer(notification).data)


class MarkAllReadView(APIView):
    """POST /api/notifications/mark-all-read/ — marks every unread notification as read."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        updated = Notification.objects.filter(
            recipient=request.user,
            is_read=False,
        ).update(is_read=True)
        return Response({'marked_read': updated})


class BroadcastNotificationView(APIView):
    """
    POST /api/notifications/broadcast/ — admin only.

    Payload:
      target_group  : 'ALL' | 'VENDORS' | 'DRIVERS' | 'CUSTOMERS'
      title         : str
      message       : str
      link          : str (optional)
    """
    permission_classes = [IsAuthenticated, IsAdminUser]

    TARGET_GROUPS = ('ALL', 'VENDORS', 'DRIVERS', 'CUSTOMERS')

    def post(self, request):
        target_group = (request.data.get('target_group') or '').strip().upper()
        title = (request.data.get('title') or '').strip()
        message = (request.data.get('message') or '').strip()
        link = (request.data.get('link') or '').strip()

        errors = {}
        if target_group not in self.TARGET_GROUPS:
            errors['target_group'] = f"Must be one of: {', '.join(self.TARGET_GROUPS)}."
        if not title:
            errors['title'] = 'This field is required.'
        if not message:
            errors['message'] = 'This field is required.'
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        # Resolve the target queryset
        users = User.objects.filter(is_active=True)
        if target_group == 'VENDORS':
            users = users.filter(role='VENDOR')
        elif target_group == 'DRIVERS':
            users = users.filter(role='DRIVER')
        elif target_group == 'CUSTOMERS':
            users = users.filter(role='CUSTOMER')
        # 'ALL' → no extra filter

        notifications = [
            Notification(recipient=user, title=title, message=message, link=link)
            for user in users.only('id')
        ]
        created = Notification.objects.bulk_create(notifications, batch_size=500)
        return Response({'sent': len(created)}, status=status.HTTP_201_CREATED)
