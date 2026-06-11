from rest_framework import serializers
from .models import Notification


# Map internal Notification.notification_type values to the Flutter
# client's friendlier semantic name. The app routes on this string
# to pick an icon + deep-link target.
_TYPE_ALIASES = {
    'NEW_ORDER_VENDOR': 'order',
    'ORDER_UPDATE':     'order',
    'PROMO':            'promo',
    'SYSTEM':           'system',
}


def _semantic_type(notification):
    """
    Derive a lowercase semantic category the Flutter app understands
    ('order', 'booking', 'subscription', 'payment', 'message', ...).

    The signal layer only writes ORDER_UPDATE / NEW_ORDER_VENDOR / SYSTEM
    to keep the choices enum small, so we sniff the title/link to expose
    the finer-grained type the app's routing expects. Anything we don't
    recognise falls back to the explicit alias map above.
    """
    nt = notification.notification_type or 'SYSTEM'
    title = (notification.title or '').lower()
    link = (notification.link or '').lower()
    if 'booking' in title or '/bookings/' in link:
        return 'booking'
    if 'subscription' in title or '/subscription' in link:
        return 'subscription'
    if 'payment' in title:
        return 'payment'
    return _TYPE_ALIASES.get(nt, nt.lower())


class NotificationSerializer(serializers.ModelSerializer):
    # `type` is the lowercase semantic alias the Flutter app reads.
    # `notification_type` stays for the existing admin / web clients.
    type = serializers.SerializerMethodField()
    # `is_read` is PATCH-able so clients can mark a single row read.
    is_read = serializers.BooleanField(required=False)

    class Meta:
        model = Notification
        fields = [
            'id', 'notification_type', 'type', 'title', 'message',
            'is_read', 'link', 'created_at',
        ]
        read_only_fields = [
            'id', 'notification_type', 'type', 'title', 'message',
            'link', 'created_at',
        ]

    def get_type(self, obj):
        return _semantic_type(obj)
