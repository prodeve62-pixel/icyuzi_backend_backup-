from rest_framework import serializers
from .models import AgentTerritory


class AgentTerritorySerializer(serializers.ModelSerializer):
    agent_username = serializers.CharField(source='agent.username', read_only=True)
    agent_email = serializers.CharField(source='agent.email', read_only=True)
    agent_name = serializers.SerializerMethodField()

    class Meta:
        model = AgentTerritory
        fields = [
            'id', 'agent', 'agent_name', 'agent_username', 'agent_email',
            'location_name', 'notes', 'date', 'created_at',
        ]
        read_only_fields = ['id', 'agent', 'date', 'created_at']

    def get_agent_name(self, obj):
        """Return the agent's full name, falling back to username."""
        user = obj.agent
        full_name = f"{user.first_name} {user.last_name}".strip()
        return full_name if full_name else user.username
