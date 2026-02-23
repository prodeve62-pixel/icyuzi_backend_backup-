from rest_framework import serializers
from decimal import Decimal
from .models import Order, OrderItem, OrderMessage
from products.models import Product

class OrderItemSerializer(serializers.ModelSerializer):
    product_name = serializers.SerializerMethodField()
    product_name_en = serializers.SerializerMethodField()
    product_name_rw = serializers.SerializerMethodField()
    product_image = serializers.SerializerMethodField()
    vendor_shop_name = serializers.SerializerMethodField()
    vendor_payment_phone = serializers.SerializerMethodField()
    product_id = serializers.IntegerField(write_only=True)

    class Meta:
        model = OrderItem
        fields = [
            'id', 'product_id', 'product_name', 'product_name_en', 'product_name_rw',
            'product_image', 'vendor_shop_name', 'vendor_payment_phone', 'quantity', 'price'
        ]
        read_only_fields = [
            'price', 'product_name', 'product_name_en', 'product_name_rw',
            'product_image', 'vendor_shop_name', 'vendor_payment_phone'
        ]

    def get_product_name(self, obj):
        """Get product name in English - safely handle null product"""
        try:
            if not obj or not obj.product:
                return 'Unknown Product'
            return obj.product.name_en or obj.product.name_rw or 'Unknown Product'
        except Exception as e:
            print(f"Error getting product name: {e}")
            return 'Unknown Product'

    def get_product_name_en(self, obj):
        """Get product name in English"""
        try:
            if not obj or not obj.product:
                return 'Unknown Product'
            return obj.product.name_en or 'Unknown Product'
        except Exception as e:
            print(f"Error getting product name EN: {e}")
            return 'Unknown Product'

    def get_product_name_rw(self, obj):
        """Get product name in Kinyarwanda"""
        try:
            if not obj or not obj.product:
                return 'Unknown Product'
            return obj.product.name_rw or 'Unknown Product'
        except Exception as e:
            print(f"Error getting product name RW: {e}")
            return 'Unknown Product'

    def get_product_image(self, obj):
        """Get product main image URL with absolute path"""
        try:
            if not obj or not obj.product:
                return None
            
            product = obj.product
            
            # Try to get main image first
            main_image = product.images.filter(is_main=True).first()
            if main_image and main_image.image:
                try:
                    request = self.context.get('request')
                    if request:
                        return request.build_absolute_uri(main_image.image.url)
                    return main_image.image.url
                except Exception:
                    return None
            
            # Fall back to first image
            first_image = product.images.first()
            if first_image and first_image.image:
                try:
                    request = self.context.get('request')
                    if request:
                        return request.build_absolute_uri(first_image.image.url)
                    return first_image.image.url
                except Exception:
                    return None
            
            return None
        except Exception as e:
            print(f"Error getting product image: {e}")
            return None

    def get_vendor_shop_name(self, obj):
        """Get vendor shop name"""
        try:
            if not obj or not obj.product or not obj.product.vendor:
                return 'Unknown Vendor'
            
            vendor = obj.product.vendor
            if hasattr(vendor, 'vendor_profile') and vendor.vendor_profile:
                return vendor.vendor_profile.shop_name or 'Unknown Vendor'
            return 'Unknown Vendor'
        except Exception as e:
            print(f"Error getting vendor shop name: {e}")
            return 'Unknown Vendor'

    def get_vendor_payment_phone(self, obj):
        """Get vendor payment phone"""
        try:
            if not obj or not obj.product or not obj.product.vendor:
                return ''
            
            vendor = obj.product.vendor
            if hasattr(vendor, 'vendor_profile') and vendor.vendor_profile:
                return vendor.vendor_profile.payment_phone or ''
            return ''
        except Exception as e:
            print(f"Error getting vendor payment phone: {e}")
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
            'province', 'district',
            'payment_method', 'payment_method_display', 'payment_status',
            'payment_status_display', 'payment_phone', 'payment_reference',
            'created_at', 'updated_at', 'order_items',
            'items', 'guest_customer', 'notes'
        ]
        read_only_fields = [
            'customer_name', 'customer_email', 'customer_phone',
            'total_amount', 'created_at', 'updated_at', 'order_items'
        ]

    def get_payment_method_display(self, obj):
        """Get human-readable payment method"""
        try:
            if not obj or not obj.payment_method:
                return 'Pay on Delivery'
            return obj.get_payment_method_display()
        except Exception as e:
            print(f"Error getting payment method display: {e}")
            return 'Pay on Delivery'
    
    def get_payment_status_display(self, obj):
        """Get human-readable payment status"""
        try:
            if not obj or not obj.payment_status:
                return 'Pending'
            return obj.get_payment_status_display()
        except Exception as e:
            print(f"Error getting payment status display: {e}")
            return 'Pending'

    def get_customer_name(self, obj):
        """Get customer name from authenticated user or guest data"""
        try:
            if not obj:
                return 'Guest'
            
            # Check if customer exists (authenticated user)
            if obj.customer:
                try:
                    full_name = obj.customer.get_full_name()
                    if full_name and full_name.strip():
                        return full_name
                    return obj.customer.username or obj.customer.email or 'Customer'
                except Exception:
                    return 'Customer'
            
            # Fall back to guest data
            return obj.guest_name or 'Guest'
        except Exception as e:
            print(f"Error getting customer name: {e}")
            return 'Guest'

    def get_customer_email(self, obj):
        """Get customer email from authenticated user or guest data"""
        try:
            if not obj:
                return ''
            
            if obj.customer and obj.customer.email:
                return obj.customer.email
            
            return obj.guest_email or ''
        except Exception as e:
            print(f"Error getting customer email: {e}")
            return ''

    def get_customer_phone(self, obj):
        """Get customer phone from authenticated user or guest data"""
        try:
            if not obj:
                return ''
            
            if obj.customer:
                phone = getattr(obj.customer, 'phone_number', None)
                if phone:
                    return phone
            
            return obj.guest_phone or ''
        except Exception as e:
            print(f"Error getting customer phone: {e}")
            return ''

    def create(self, validated_data):
        """Create order with items"""
        try:
            items_data = validated_data.pop('items', [])
            guest_data = validated_data.pop('guest_customer', None)
            request = self.context.get('request')
            
            # Determine if this is a guest or authenticated order
            user = request.user if request and request.user.is_authenticated else None
            
            total_amount = Decimal('0')
            
            # Set payment_status based on payment_method
            payment_method = validated_data.get('payment_method', 'pay_on_delivery')
            if payment_method == 'pay_now':
                validated_data['payment_status'] = 'PENDING'
            else:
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
        except Exception as e:
            print(f"Error creating order: {e}")
            import traceback
            traceback.print_exc()
            raise

class OrderMessageSerializer(serializers.ModelSerializer):
    sender_name = serializers.SerializerMethodField()
    sender_email = serializers.SerializerMethodField()
    
    class Meta:
        model = OrderMessage
        fields = ['id', 'order', 'sender_name', 'sender_email', 'message', 'created_at']
        read_only_fields = ['id', 'sender_name', 'sender_email', 'created_at']

    def get_sender_name(self, obj):
        """Get sender name safely"""
        try:
            if not obj or not obj.sender:
                return 'Unknown'
            full_name = obj.sender.get_full_name()
            return full_name if full_name and full_name.strip() else obj.sender.username
        except Exception as e:
            print(f"Error getting sender name: {e}")
            return 'Unknown'

    def get_sender_email(self, obj):
        """Get sender email safely"""
        try:
            if not obj or not obj.sender:
                return ''
            return obj.sender.email or ''
        except Exception as e:
            print(f"Error getting sender email: {e}")
            return ''