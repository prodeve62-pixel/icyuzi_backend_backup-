from rest_framework import serializers
from decimal import Decimal
from .models import Order, OrderItem, OrderMessage
from products.models import Product

class OrderItemSerializer(serializers.ModelSerializer):
    product_name = serializers.SerializerMethodField()
    product_image = serializers.SerializerMethodField()
    vendor_shop_name = serializers.SerializerMethodField()
    vendor_payment_phone = serializers.SerializerMethodField()
    product_id = serializers.IntegerField(write_only=True)

    class Meta:
        model = OrderItem
        fields = ['id', 'product_id', 'product_name', 'product_image', 'vendor_shop_name', 'vendor_payment_phone', 'quantity', 'price']
        read_only_fields = ['price', 'product_name', 'product_image', 'vendor_shop_name', 'vendor_payment_phone']

    def get_product_name(self, obj):
        try:
            return obj.product.name_en or 'Unknown Product'
        except:
            return 'Unknown Product'

    def get_product_image(self, obj):
        try:
            images = obj.product.images.all()
            if images.exists():
                return images.first().image.url
            return None
        except:
            return None

    def get_vendor_shop_name(self, obj):
        try:
            return obj.product.vendor.shop_name if obj.product.vendor else 'Unknown Vendor'
        except:
            return 'Unknown Vendor'

    def get_vendor_payment_phone(self, obj):
        try:
            return obj.product.vendor.payment_phone if obj.product.vendor else ''
        except:
            return ''

class GuestCustomerSerializer(serializers.Serializer):
    """Serializer for guest customer information"""
    name = serializers.CharField(max_length=255, required=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    phone = serializers.CharField(max_length=15, required=False, allow_blank=True)

class OrderSerializer(serializers.ModelSerializer):
    order_items = OrderItemSerializer(many=True, read_only=True)
    items = OrderItemSerializer(many=True, write_only=True)
    customer_name = serializers.SerializerMethodField()
    customer_email = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()
    payment_method_display = serializers.SerializerMethodField()
    payment_status_display = serializers.SerializerMethodField()
    guest_customer = GuestCustomerSerializer(write_only=True, required=False)

    class Meta:
        model = Order
        fields = [
            'id', 'customer_name', 'customer_email', 'customer_phone', 
            'status', 'total_amount', 'shipping_cost', 'shipping_address', 
            'payment_method', 'payment_method_display', 'payment_status', 
            'payment_status_display', 'payment_phone', 'payment_reference',
            'created_at', 'updated_at', 'order_items', 
            'items', 'guest_customer'
        ]
        read_only_fields = ['customer_name', 'customer_email', 'total_amount', 'created_at', 'updated_at', 'order_items']

    def get_payment_method_display(self, obj):
        return obj.get_payment_method_display()
    
    def get_payment_status_display(self, obj):
        return obj.get_payment_status_display()

    def get_customer_name(self, obj):
        if obj.customer:
            return obj.customer.get_full_name() or obj.customer.username
        return obj.guest_name

    def get_customer_email(self, obj):
        if obj.customer:
            return obj.customer.email
        return obj.guest_email

    def get_customer_phone(self, obj):
        if obj.customer:
            return getattr(obj.customer, 'phone_number', '') or ''
        return obj.guest_phone

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        guest_data = validated_data.pop('guest_customer', None)
        request = self.context.get('request')
        
        # Determine if this is a guest or authenticated order
        user = request.user if request and request.user.is_authenticated else None
        
        total_amount = Decimal('0')
        
        # Set payment_status based on payment_method
        payment_method = validated_data.get('payment_method', 'pay_on_delivery')
        if payment_method == 'pay_now':
            # If paying now, mark as PAID (vendor will verify)
            validated_data['payment_status'] = 'PAID'
        else:
            # Cash on delivery stays PENDING until collected
            validated_data['payment_status'] = 'PENDING'
        
        # Create Order
        order_data = {
            'total_amount': 0,
            **validated_data
        }
        
        if user:
            order_data['customer'] = user
        elif guest_data:
            order_data['guest_name'] = guest_data.get('name', '')
            order_data['guest_email'] = guest_data.get('email', '')
            order_data['guest_phone'] = guest_data.get('phone', '')
        
        order = Order.objects.create(**order_data)

        # Create order items
        for item_data in items_data:
            product_id = item_data.get('product_id')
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
        
        # Add shipping cost to total
        total_amount += order.shipping_cost
        order.total_amount = total_amount
        order.save()
        
        return order

class OrderMessageSerializer(serializers.ModelSerializer):
    sender_name = serializers.CharField(source='sender.get_full_name', read_only=True)
    sender_email = serializers.CharField(source='sender.email', read_only=True)
    
    class Meta:
        model = OrderMessage
        fields = ['id', 'order', 'sender_name', 'sender_email', 'message', 'created_at']
        read_only_fields = ['id', 'sender_name', 'sender_email', 'created_at']