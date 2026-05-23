from rest_framework import serializers
from .models import Report


class ReportSerializer(serializers.ModelSerializer):
    reporter_username = serializers.CharField(source='reporter.username', read_only=True)

    class Meta:
        model = Report
        fields = [
            'id', 'reporter', 'reporter_username', 'shop', 'product',
            'reason', 'description', 'status', 'admin_note',
            'reviewed_by', 'reviewed_at', 'created_at',
        ]
        read_only_fields = ['id', 'reporter', 'status', 'admin_note', 'reviewed_by', 'reviewed_at', 'created_at']

    def validate(self, data):
        if not data.get('shop') and not data.get('product'):
            raise serializers.ValidationError('A report must target a shop or a product.')
        return data

    def create(self, validated_data):
        validated_data['reporter'] = self.context['request'].user
        return super().create(validated_data)


class ReportAdminSerializer(serializers.ModelSerializer):
    """Full serializer for admin review actions."""
    reporter_username = serializers.CharField(source='reporter.username', read_only=True)
    reporter_email = serializers.CharField(source='reporter.email', read_only=True)
    reviewed_by_username = serializers.CharField(source='reviewed_by.username', read_only=True)
    shop_name = serializers.CharField(source='shop.shop_name', read_only=True, default=None)
    shop_handle = serializers.CharField(source='shop.handle', read_only=True, default=None)
    product_name = serializers.CharField(source='product.name_en', read_only=True, default=None)
    reason_display = serializers.CharField(source='get_reason_display', read_only=True)

    class Meta:
        model = Report
        fields = [
            'id', 'reporter', 'reporter_username', 'reporter_email',
            'shop', 'shop_name', 'shop_handle',
            'product', 'product_name',
            'reason', 'reason_display', 'description', 'status', 'admin_note',
            'reviewed_by', 'reviewed_by_username', 'reviewed_at', 'created_at',
        ]
        read_only_fields = ['id', 'reporter', 'reviewed_by', 'reviewed_at', 'created_at']
