from rest_framework import serializers

from .models import SupportTicket, SupportTicketMessage, SupportTicketRating


class SupportTicketMessageSerializer(serializers.ModelSerializer):
    sender_name = serializers.SerializerMethodField()

    class Meta:
        model = SupportTicketMessage
        fields = ['id', 'sender_role', 'sender_name', 'body', 'created_at']
        read_only_fields = ['id', 'sender_role', 'sender_name', 'created_at']

    def get_sender_name(self, obj):
        if obj.sender_role == 'STAFF':
            return 'Support team'
        if obj.sender:
            return (obj.sender.get_full_name() or obj.sender.username) if hasattr(obj.sender, 'get_full_name') else obj.sender.username
        return obj.ticket.guest_name or 'Customer'


class SupportTicketRatingSerializer(serializers.ModelSerializer):
    class Meta:
        model = SupportTicketRating
        fields = ['score', 'comment', 'created_at']
        read_only_fields = ['created_at']

    def validate_score(self, value):
        if not (1 <= value <= 5):
            raise serializers.ValidationError('Rating must be between 1 and 5.')
        return value


class SupportTicketListSerializer(serializers.ModelSerializer):
    """Compact representation for ticket lists (customer + staff queues)."""
    author_name = serializers.SerializerMethodField()
    message_count = serializers.IntegerField(source='messages.count', read_only=True)

    class Meta:
        model = SupportTicket
        fields = [
            'id', 'subject', 'category', 'priority', 'status',
            'author_name', 'assigned_to',
            'created_at', 'updated_at',
            'message_count',
        ]
        read_only_fields = fields

    def get_author_name(self, obj):
        if obj.user:
            full = ''
            if hasattr(obj.user, 'get_full_name'):
                full = obj.user.get_full_name()
            return full or obj.user.username
        return obj.guest_name or obj.guest_email or 'Guest'


class SupportTicketDetailSerializer(serializers.ModelSerializer):
    messages = SupportTicketMessageSerializer(many=True, read_only=True)
    rating = SupportTicketRatingSerializer(read_only=True)
    author_name = serializers.SerializerMethodField()
    author_email = serializers.SerializerMethodField()
    assigned_to_name = serializers.SerializerMethodField()

    class Meta:
        model = SupportTicket
        fields = [
            'id', 'subject', 'category', 'priority', 'status',
            'author_name', 'author_email',
            'assigned_to', 'assigned_to_name',
            'created_at', 'updated_at', 'first_response_at', 'resolved_at', 'closed_at',
            'messages', 'rating',
        ]
        read_only_fields = fields

    def get_author_name(self, obj):
        if obj.user:
            full = ''
            if hasattr(obj.user, 'get_full_name'):
                full = obj.user.get_full_name()
            return full or obj.user.username
        return obj.guest_name or 'Guest'

    def get_author_email(self, obj):
        if obj.user:
            return getattr(obj.user, 'email', '') or ''
        return obj.guest_email or ''

    def get_assigned_to_name(self, obj):
        if not obj.assigned_to:
            return None
        if hasattr(obj.assigned_to, 'get_full_name'):
            return obj.assigned_to.get_full_name() or obj.assigned_to.username
        return obj.assigned_to.username


class SupportTicketCreateSerializer(serializers.ModelSerializer):
    """Used for the public POST /support/tickets/ endpoint.

    Accepts an initial message body alongside the ticket itself so the
    customer's first description ends up in the thread, not on the ticket row.
    Guest tickets require `guest_email` + `guest_name`.
    """
    body = serializers.CharField(write_only=True)
    guest_name = serializers.CharField(required=False, allow_blank=True, max_length=120)
    guest_email = serializers.EmailField(required=False, allow_blank=True)

    class Meta:
        model = SupportTicket
        fields = ['id', 'subject', 'category', 'body', 'guest_name', 'guest_email']
        read_only_fields = ['id']
