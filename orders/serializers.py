from rest_framework import serializers
from .models import Order, OrderItem
from products.models import Product

class OrderItemSerializer(serializers.ModelSerializer):
    product_name_en = serializers.CharField(source='product.name_en', read_only=True)
    product_name_rw = serializers.CharField(source='product.name_rw', read_only=True)
    vendor_shop_name = serializers.CharField(source='product.vendor.vendor_profile.shop_name', read_only=True)
    product_id = serializers.IntegerField(write_only=True)

    class Meta:
        model = OrderItem
        fields = ['id', 'product_id', 'product_name_en', 'product_name_rw', 'vendor_shop_name', 'quantity', 'price']
        read_only_fields = ['price', 'product_name_en', 'product_name_rw', 'vendor_shop_name']

class OrderSerializer(serializers.ModelSerializer):
    order_items = OrderItemSerializer(many=True, read_only=True)
    items = OrderItemSerializer(many=True, write_only=True)
    customer_name = serializers.CharField(source='customer.username', read_only=True)
    customer_email = serializers.CharField(source='customer.email', read_only=True)
    customer_phone = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ['id', 'customer_name', 'customer_email', 'customer_phone', 'status', 'total_amount', 'shipping_cost', 'shipping_address', 'created_at', 'updated_at', 'order_items', 'items']
        read_only_fields = ['customer_name', 'customer_email', 'total_amount', 'created_at', 'updated_at', 'order_items']

    def get_customer_phone(self, obj):
        # Try to get phone from user profile if it exists
        return getattr(obj.customer, 'phone_number', '') or ''

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        user = self.context['request'].user
        
        # Calculate total amount
        total_amount = 0
        
        # Create Order
        order = Order.objects.create(customer=user, total_amount=0, **validated_data)

        for item_data in items_data:
            product_id = item_data['product_id']
            try:
                product = Product.objects.get(id=product_id)
                price = product.price
                quantity = item_data.get('quantity', 1)
                
                OrderItem.objects.create(
                    order=order,
                    product=product,
                    quantity=quantity,
                    price=price
                )
                total_amount += (price * quantity)
            except Product.DoesNotExist:
                pass
        
        order.total_amount = total_amount
        order.save()
        return order
