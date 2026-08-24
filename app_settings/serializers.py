from rest_framework import serializers

from .models import TeamMember


class TeamMemberSerializer(serializers.ModelSerializer):
    """Read + write serializer for the About page's team strip.

    `photo` is writable for multipart uploads; `photo_display` is the URL the
    page actually renders (upload first, pasted URL second). The frontend reads
    `photo_display` and never has to know which of the two was used.
    """

    photo_display = serializers.CharField(read_only=True)

    class Meta:
        model = TeamMember
        fields = [
            'id', 'name', 'role_en', 'role_rw',
            'photo', 'photo_url', 'photo_display',
            'order', 'is_active', 'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'photo_display', 'created_at', 'updated_at']
        extra_kwargs = {
            'photo':    {'required': False, 'allow_null': True},
            'photo_url': {'required': False, 'allow_blank': True},
            'role_rw':  {'required': False, 'allow_blank': True},
        }

    def validate_name(self, value):
        value = (value or '').strip()
        if not value:
            raise serializers.ValidationError('A team member needs a name.')
        return value

    def validate_role_en(self, value):
        value = (value or '').strip()
        if not value:
            raise serializers.ValidationError('A team member needs a job title.')
        return value
