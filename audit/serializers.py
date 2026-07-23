from rest_framework import serializers

from .models import ActivityLog


class ActivityLogSerializer(serializers.ModelSerializer):
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = ActivityLog
        fields = [
            'id', 'action', 'model_label', 'object_pk', 'object_repr',
            'changes', 'actor', 'actor_label', 'actor_name', 'actor_role',
            'ip_address', 'created_at',
        ]
        read_only_fields = fields

    def get_actor_name(self, obj):
        # Prefer the live user's current name; fall back to the snapshot label.
        if obj.actor_id:
            full = (obj.actor.get_full_name() or '').strip()
            if full:
                return full
        return obj.actor_label
