from rest_framework import serializers
from .models import AgentTerritory, Territory, ShopVisit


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


class TerritorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Territory
        fields = ['id', 'name', 'type', 'city_or_district', 'created_at']
        read_only_fields = ['id', 'created_at']


class ShopVisitSerializer(serializers.ModelSerializer):
    agent_name = serializers.SerializerMethodField()
    territory_name = serializers.CharField(source='territory.name', read_only=True)
    # Optional on the wire: the mobile client's createShopVisit() only sends
    # scheduled_date when the agent explicitly picks one. When omitted we
    # default to today in the view (a claimed shop is a visit for "today").
    scheduled_date = serializers.DateField(required=False)

    class Meta:
        model = ShopVisit
        fields = [
            'id', 'territory', 'territory_name', 'agent', 'agent_name',
            'floor', 'shop_number_or_name', 'scheduled_date',
            'status', 'notes', 'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'agent', 'created_at', 'updated_at']

    def get_agent_name(self, obj):
        user = obj.agent
        full_name = f"{user.first_name} {user.last_name}".strip()
        return full_name if full_name else user.username
