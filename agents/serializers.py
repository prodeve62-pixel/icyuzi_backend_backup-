from rest_framework import serializers
from .models import AgentTerritory


class AgentTerritorySerializer(serializers.ModelSerializer):
    agent_username = serializers.CharField(source='agent.username', read_only=True)
    agent_email = serializers.CharField(source='agent.email', read_only=True)

    class Meta:
        model = AgentTerritory
        fields = [
            'id', 'agent', 'agent_username', 'agent_email',
            'location_name', 'date', 'created_at',
        ]
        read_only_fields = ['id', 'agent', 'date', 'created_at']
