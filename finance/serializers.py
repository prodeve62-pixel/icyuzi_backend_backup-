from rest_framework import serializers

from .models import BusinessExpense


class BusinessExpenseSerializer(serializers.ModelSerializer):
    created_by_email = serializers.EmailField(source='created_by.email', read_only=True)

    class Meta:
        model = BusinessExpense
        fields = (
            'id',
            'title',
            'amount',
            'currency',
            'category',
            'date_incurred',
            'is_recurring',
            'receipt',
            'notes',
            'created_by',
            'created_by_email',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'created_by', 'created_by_email', 'created_at', 'updated_at')
