from rest_framework import serializers
from decimal import Decimal
from .models import Order, OrderItem, OrderMessage, OrderStatusHistory
from products.models import Product
from config.image_utils import safe_image_url

class OrderItemSerializer(serializers.ModelSerializer):
    product_name = serializers.SerializerMethodField()
    product_name_en = serializers.SerializerMethodField()
    product_name_rw = serializers.SerializerMethodField()
    product_image = serializers.SerializerMethodField()
    vendor_shop_name = serializers.SerializerMethodField()
    vendor_payment_phone = serializers.SerializerMethodField()
    vendor_payment_name = serializers.SerializerMethodField()
    vendor_whatsapp_number = serializers.SerializerMethodField()
    vendor_phone_number = serializers.SerializerMethodField()
    product_id = serializers.IntegerField(write_only=True)
    product = serializers.PrimaryKeyRelatedField(read_only=True)
    unit_price = serializers.DecimalField(source='price', max_digits=10, decimal_places=2, read_only=True)

    class Meta:
        model = OrderItem
        fields = [
            'id', 'product', 'product_id', 'product_name', 'product_name_en', 'product_name_rw',
            'product_image', 'vendor_shop_name', 'vendor_payment_phone', 'vendor_payment_name',
            'vendor_whatsapp_number', 'vendor_phone_number',
            'quantity', 'price', 'unit_price'
        ]
        read_only_fields = [
            'price', 'unit_price', 'product', 'product_name', 'product_name_en', 'product_name_rw',
            'product_image', 'vendor_shop_name', 'vendor_payment_phone', 'vendor_payment_name',
            'vendor_whatsapp_number', 'vendor_phone_number'
        ]

    def get_product_name(self, obj):
        """Get product name in English - safely handle null product"""
        try:
            if not obj:
                return 'Unknown Product'
            if not hasattr(obj, 'product') or obj.product is None:
                return 'Unknown Product'
            
            name = getattr(obj.product, 'name_en', None) or getattr(obj.product, 'name_rw', None)
            return name or 'Unknown Product'
        except Exception as e:
            print(f"Error getting product name: {e}")
            return 'Unknown Product'

    def get_product_name_en(self, obj):
        """Get product name in English"""
        try:
            if not obj or not hasattr(obj, 'product') or obj.product is None:
                return 'Unknown Product'
            return getattr(obj.product, 'name_en', None) or 'Unknown Product'
        except Exception as e:
            print(f"Error getting product name EN: {e}")
            return 'Unknown Product'

    def get_product_name_rw(self, obj):
        """Get product name in Kinyarwanda"""
        try:
            if not obj or not hasattr(obj, 'product') or obj.product is None:
                return 'Unknown Product'
            return getattr(obj.product, 'name_rw', None) or 'Unknown Product'
        except Exception as e:
            print(f"Error getting product name RW: {e}")
            return 'Unknown Product'

    def get_product_image(self, obj):
        """Get product main image URL, using the prefetch cache to avoid extra queries."""
        try:
            if not obj or not obj.product:
                return None
            # .all() reads from the prefetch_related cache; .filter() would bypass it
            images = list(obj.product.images.all())
            if not images:
                return None
            image_obj = next((img for img in images if img.is_main), images[0])
            if not image_obj.image:
                return None
            img_ts = getattr(image_obj, 'created_at', None) or obj.product.created_at
            return safe_image_url(image_obj.image, self.context.get('request'), created_at=img_ts)
        except Exception:
            return None

    def get_vendor_shop_name(self, obj):
        """Get vendor shop name"""
        try:
            if not obj or not hasattr(obj, 'product') or obj.product is None:
                return 'Unknown Vendor'
            
            product = obj.product
            vendor = getattr(product, 'vendor', None)
            
            if not vendor:
                return 'Unknown Vendor'
            
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            if vendor_profile:
                shop_name = getattr(vendor_profile, 'shop_name', None)
                return shop_name or 'Unknown Vendor'
            
            return 'Unknown Vendor'
        except Exception as e:
            print(f"Error getting vendor shop name: {e}")
            return 'Unknown Vendor'

    def get_vendor_payment_phone(self, obj):
        """Get vendor MoMo payment phone"""
        try:
            if not obj or not hasattr(obj, 'product') or obj.product is None:
                return ''
            product = obj.product
            vendor = getattr(product, 'vendor', None)
            if not vendor:
                return ''
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            if vendor_profile:
                return getattr(vendor_profile, 'payment_phone', None) or ''
            return ''
        except Exception as e:
            print(f"Error getting vendor payment phone: {e}")
            return ''

    def get_vendor_payment_name(self, obj):
        """Get vendor MoMo account name"""
        try:
            if not obj or not hasattr(obj, 'product') or obj.product is None:
                return ''
            product = obj.product
            vendor = getattr(product, 'vendor', None)
            if not vendor:
                return ''
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            if vendor_profile:
                return getattr(vendor_profile, 'payment_name', None) or ''
            return ''
        except Exception as e:
            print(f"Error getting vendor payment name: {e}")
            return ''

    def get_vendor_whatsapp_number(self, obj):
        """Vendor WhatsApp number so the customer can contact the shop after ordering."""
        try:
            vendor = getattr(getattr(obj, 'product', None), 'vendor', None)
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            if vendor_profile:
                return (getattr(vendor_profile, 'whatsapp_number', None)
                        or getattr(vendor_profile, 'phone_number', None)
                        or getattr(vendor, 'phone_number', None) or '')
            return getattr(vendor, 'phone_number', None) or ''
        except Exception as e:
            print(f"Error getting vendor whatsapp number: {e}")
            return ''

    def get_vendor_phone_number(self, obj):
        """Vendor contact phone (fallback for WhatsApp)."""
        try:
            vendor = getattr(getattr(obj, 'product', None), 'vendor', None)
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            if vendor_profile:
                return (getattr(vendor_profile, 'phone_number', None)
                        or getattr(vendor, 'phone_number', None) or '')
            return getattr(vendor, 'phone_number', None) or ''
        except Exception as e:
            print(f"Error getting vendor phone number: {e}")
            return ''

class GuestCustomerSerializer(serializers.Serializer):
    """Serializer for guest customer information"""
    name = serializers.CharField(max_length=255, required=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    phone = serializers.CharField(max_length=15, required=False, allow_blank=True)

class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(source='order_items', many=True, read_only=True)
    items_write = OrderItemSerializer(many=True, write_only=True)
    customer_name = serializers.SerializerMethodField()
    customer_email = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()
    payment_method_display = serializers.SerializerMethodField()
    payment_status_display = serializers.SerializerMethodField()
    guest_customer = GuestCustomerSerializer(write_only=True, required=False)
    # Distinguishes a guest order (no authenticated user) from a registered
    # customer order. The admin orders page uses this to render different
    # rows: WhatsApp / guest orders are leads (no payment captured, partial
    # contact info), system orders are full checkout flows.
    is_guest_order = serializers.SerializerMethodField()
    # Channel the order came in through:
    #   WEBSITE  — standard cart + checkout flow
    #   WHATSAPP — quick "order on WhatsApp" button (track-whatsapp endpoint)
    #   MANUAL   — admin-created order
    # Surfaced read-only so the admin UI can group / filter by source.
    order_source = serializers.CharField(read_only=True)

    class Meta:
        model = Order
        fields = [
            'id', 'customer_name', 'customer_email', 'customer_phone',
            'status', 'total_amount', 'shipping_cost', 'shipping_address',
            'payment_method', 'payment_method_display', 'payment_status',
            'payment_status_display', 'payment_phone', 'payment_reference',
            'created_at', 'updated_at', 'items',
            'items_write', 'guest_customer',
            # New: source + guest-flag for the admin UI
            'order_source', 'is_guest_order',
            'guest_name', 'guest_email', 'guest_phone',
        ]
        read_only_fields = [
            'id', 'customer_name', 'customer_email', 'customer_phone',
            'total_amount', 'created_at', 'updated_at', 'items',
            'order_source', 'is_guest_order',
            'guest_name', 'guest_email', 'guest_phone',
        ]

    def get_is_guest_order(self, obj):
        """True when the order has no authenticated customer FK.
        WhatsApp orders are always guest orders; website orders may be
        either authenticated (customer != null) or guest checkouts."""
        try:
            return bool(obj and getattr(obj, 'customer_id', None) is None)
        except Exception:
            return False

    def get_payment_method_display(self, obj):
        """Get human-readable payment method"""
        try:
            if not obj:
                return 'Pay on Delivery'
            
            if not hasattr(obj, 'payment_method') or not obj.payment_method:
                return 'Pay on Delivery'
            
            # Try to call get_*_display() method
            method = getattr(obj, 'get_payment_method_display', None)
            if callable(method):
                return method()
            
            return obj.payment_method or 'Pay on Delivery'
        except Exception as e:
            print(f"Error getting payment method display: {e}")
            return 'Pay on Delivery'

    def get_payment_status_display(self, obj):
        """Get human-readable payment status"""
        try:
            if not obj:
                return 'Pending'
            
            if not hasattr(obj, 'payment_status') or not obj.payment_status:
                return 'Pending'
            
            # Try to call get_*_display() method
            method = getattr(obj, 'get_payment_status_display', None)
            if callable(method):
                return method()
            
            return obj.payment_status or 'Pending'
        except Exception as e:
            print(f"Error getting payment status display: {e}")
            return 'Pending'

    def get_customer_name(self, obj):
        """Get customer name from authenticated user or guest data"""
        try:
            if not obj:
                return 'Guest'
            
            # Check if customer exists (authenticated user)
            if hasattr(obj, 'customer') and obj.customer:
                try:
                    # Try to get full name
                    if hasattr(obj.customer, 'get_full_name'):
                        full_name = obj.customer.get_full_name()
                        if full_name and full_name.strip():
                            return full_name
                    
                    # Fall back to username
                    username = getattr(obj.customer, 'username', None)
                    if username:
                        return username
                    
                    # Fall back to email
                    email = getattr(obj.customer, 'email', None)
                    if email:
                        return email
                    
                    return 'Customer'
                except Exception:
                    return 'Customer'
            
            # Fall back to guest data
            guest_name = getattr(obj, 'guest_name', None)
            if guest_name and guest_name.strip():
                return guest_name
            
            return 'Guest'
        except Exception as e:
            print(f"Error getting customer name: {e}")
            return 'Guest'

    def get_customer_email(self, obj):
        """Get customer email from authenticated user or guest data"""
        try:
            if not obj:
                return ''
            
            # Check authenticated user
            if hasattr(obj, 'customer') and obj.customer:
                email = getattr(obj.customer, 'email', None)
                if email:
                    return email
            
            # Check guest email
            guest_email = getattr(obj, 'guest_email', None)
            if guest_email:
                return guest_email
            
            return ''
        except Exception as e:
            print(f"Error getting customer email: {e}")
            return ''

    def get_customer_phone(self, obj):
        """Get customer phone from authenticated user or guest data"""
        try:
            if not obj:
                return ''
            
            # Check authenticated user
            if hasattr(obj, 'customer') and obj.customer:
                phone = getattr(obj.customer, 'phone_number', None)
                if phone:
                    return phone
            
            # Check guest phone
            guest_phone = getattr(obj, 'guest_phone', None)
            if guest_phone:
                return guest_phone
            
            return ''
        except Exception as e:
            print(f"Error getting customer phone: {e}")
            return ''

    def create(self, validated_data):
        """Create order with items"""
        try:
            items_data = validated_data.pop('items_write', [])
            guest_data = validated_data.pop('guest_customer', None)
            request = self.context.get('request')

            # Single-vendor rule: an Icyuzi order is fulfilled by ONE shop over
            # WhatsApp. Reject carts mixing products from multiple vendors so a
            # vendor never receives another shop's items in their notification.
            product_ids = [it.get('product_id') for it in items_data if it.get('product_id')]
            vendor_ids = set(
                Product.objects.filter(id__in=product_ids)
                .values_list('vendor_id', flat=True)
            )
            vendor_ids.discard(None)
            if len(vendor_ids) > 1:
                raise serializers.ValidationError({
                    'items_write': 'An order can only contain items from one shop. '
                                   'Please place a separate order for each shop.'
                })

            # Determine if this is a guest or authenticated order
            user = None
            if request and hasattr(request, 'user') and request.user and request.user.is_authenticated:
                user = request.user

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
                    price = getattr(product, 'price', Decimal('0'))
                    quantity = item_data.get('quantity', 1)

                    OrderItem.objects.create(
                        order=order,
                        product=product,
                        quantity=quantity,
                        price=price
                    )
                    total_amount += (Decimal(str(price)) * Decimal(str(quantity)))
                except Product.DoesNotExist:
                    print(f"Product {product_id} not found, skipping")
                    pass
                except Exception as e:
                    print(f"Error creating order item: {e}")
                    pass

            # Add shipping cost to total
            shipping_cost = getattr(order, 'shipping_cost', Decimal('0'))
            total_amount += Decimal(str(shipping_cost))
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
            if not obj or not hasattr(obj, 'sender') or obj.sender is None:
                return 'Unknown'
            
            sender = obj.sender
            
            # Try to get full name
            if hasattr(sender, 'get_full_name'):
                try:
                    full_name = sender.get_full_name()
                    if full_name and full_name.strip():
                        return full_name
                except Exception:
                    pass
            
            # Fall back to username
            username = getattr(sender, 'username', None)
            if username:
                return username
            
            return 'Unknown'
        except Exception as e:
            print(f"Error getting sender name: {e}")
            return 'Unknown'

    def get_sender_email(self, obj):
        """Get sender email safely"""
        try:
            if not obj or not hasattr(obj, 'sender') or obj.sender is None:
                return ''

            email = getattr(obj.sender, 'email', None)
            return email or ''
        except Exception as e:
            print(f"Error getting sender email: {e}")
            return ''


class OrderStatusHistorySerializer(serializers.ModelSerializer):
    changed_by_username = serializers.CharField(source='changed_by.username', read_only=True, default=None)

    class Meta:
        model = OrderStatusHistory
        fields = ['id', 'status', 'note', 'changed_by', 'changed_by_username', 'changed_at']
        read_only_fields = ['id', 'changed_by', 'changed_at']