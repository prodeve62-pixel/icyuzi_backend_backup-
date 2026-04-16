from rest_framework import serializers
from .models import ShareTransaction, SharePortfolio


class BuySharesSerializer(serializers.Serializer):
    """Input-only: validate a share purchase request."""
    shares_amount = serializers.IntegerField(
        min_value=10,
        error_messages={'min_value': 'Minimum purchase is 10 shares.'},
    )
    payment_reference = serializers.CharField(
        max_length=100, required=False, allow_blank=True,
        help_text='MoMo transaction ID or payment proof reference',
    )


class ShareTransactionSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source='user.username', read_only=True)
    email = serializers.CharField(source='user.email', read_only=True)

    class Meta:
        model = ShareTransaction
        fields = [
            'id', 'username', 'email',
            'shares_amount', 'price_per_share_at_time', 'total_cost',
            'payment_reference', 'status', 'notes',
            'created_at', 'approved_at',
        ]
        read_only_fields = fields


class SharePortfolioSerializer(serializers.ModelSerializer):
    class Meta:
        model = SharePortfolio
        fields = ['user', 'total_shares', 'total_invested', 'updated_at']
        read_only_fields = fields


class AdminSharePortfolioSerializer(serializers.ModelSerializer):
    user_email = serializers.ReadOnlyField(source='user.email')

    class Meta:
        model = SharePortfolio
        fields = ['id', 'user_email', 'total_shares', 'total_invested']
        read_only_fields = fields
