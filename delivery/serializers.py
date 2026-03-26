from rest_framework import serializers
from .models import DeliveryDriver, Delivery, DriverLocation, DeliveryRating
from orders.models import Order
from users.models import VendorProfile
from django.utils import timezone
from datetime import timedelta


class DriverProfileSerializer(serializers.ModelSerializer):
    """
    Lightweight serializer for the three new driver endpoints.
    Exposes the boolean availability flags alongside the core profile fields.
    """
    name = serializers.SerializerMethodField()
    license_plate = serializers.CharField(source='vehicle_plate')

    class Meta:
        model = DeliveryDriver
        fields = [
            'id', 'name', 'vehicle_type', 'license_plate',
            'is_online', 'is_available', 'current_status',
            'latitude', 'longitude', 'average_rating', 'total_deliveries',
        ]
        read_only_fields = fields

    def get_name(self, obj):
        return obj.user.get_full_name() or obj.user.username


class DriverOrderSerializer(serializers.ModelSerializer):
    """Minimal Order representation for a driver's task list."""
    customer_name = serializers.SerializerMethodField()
    items_count = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            'id', 'status', 'total_amount', 'shipping_address',
            'customer_name', 'items_count', 'created_at',
        ]

    def get_customer_name(self, obj):
        if obj.customer:
            return obj.customer.get_full_name() or obj.customer.username
        return obj.guest_name or 'Guest'

    def get_items_count(self, obj):
        return obj.order_items.count()


class AdminDriverSerializer(serializers.ModelSerializer):
    """
    Full driver profile for the admin dashboard.
    Includes user identity, vehicle details, availability flags,
    and a count of completed (DELIVERED) orders.
    """
    name = serializers.SerializerMethodField()
    username = serializers.CharField(source='user.username', read_only=True)
    email = serializers.EmailField(source='user.email', read_only=True)
    phone = serializers.CharField(source='user.phone_number', read_only=True)
    license_plate = serializers.CharField(source='vehicle_plate')
    completed_orders = serializers.SerializerMethodField()

    class Meta:
        model = DeliveryDriver
        fields = [
            'id', 'name', 'username', 'email', 'phone',
            'vehicle_type', 'license_plate',
            'is_online', 'is_available', 'current_status',
            'total_deliveries', 'average_rating',
            'completed_orders',
            'is_active', 'created_at',
        ]
        read_only_fields = [
            'id', 'name', 'username', 'email', 'phone', 'vehicle_type', 'license_plate',
            'is_online', 'current_status', 'total_deliveries', 'average_rating',
            'completed_orders', 'is_active', 'created_at',
        ]

    def get_name(self, obj):
        return obj.user.get_full_name() or obj.user.username

    def get_completed_orders(self, obj):
        return Order.objects.filter(driver=obj, status='DELIVERED').count()


class DriverLocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = DriverLocation
        fields = ['id', 'latitude', 'longitude', 'timestamp']
        read_only_fields = ['id', 'timestamp']


class DeliveryDriverSerializer(serializers.ModelSerializer):
    distance_to_location = serializers.SerializerMethodField()
    
    class Meta:
        model = DeliveryDriver
        fields = [
            'id', 'user', 'phone_number', 'vehicle_type', 'vehicle_plate',
            'current_status', 'latitude', 'longitude', 'last_location_update',
            'total_deliveries', 'average_rating', 'is_active', 'distance_to_location'
        ]
        read_only_fields = ['id', 'total_deliveries', 'average_rating', 'last_location_update']

    def get_distance_to_location(self, obj):
        """Calculate distance if target_lat and target_lng are provided in context"""
        request = self.context.get('request')
        if request and hasattr(request, 'query_params'):
            target_lat = request.query_params.get('target_lat')
            target_lng = request.query_params.get('target_lng')
            if target_lat and target_lng:
                return obj.get_distance_to(float(target_lat), float(target_lng))
        return None


class DeliveryRatingSerializer(serializers.ModelSerializer):
    class Meta:
        model = DeliveryRating
        fields = ['id', 'delivery', 'rating', 'comment', 'created_at']
        read_only_fields = ['id', 'created_at']


class DeliverySerializer(serializers.ModelSerializer):
    driver = DeliveryDriverSerializer(read_only=True)
    order_details = serializers.SerializerMethodField()
    distance_to_driver = serializers.SerializerMethodField()
    estimated_pickup_time_display = serializers.SerializerMethodField()
    estimated_delivery_time_display = serializers.SerializerMethodField()
    
    class Meta:
        model = Delivery
        fields = [
            'id', 'order', 'order_details', 'vendor', 'driver', 'status',
            'pickup_address', 'delivery_address',
            'pickup_latitude', 'pickup_longitude',
            'delivery_latitude', 'delivery_longitude',
            'estimated_distance', 'distance_to_driver',
            'estimated_pickup_time', 'estimated_pickup_time_display',
            'estimated_delivery_time', 'estimated_delivery_time_display',
            'picked_up_at', 'delivered_at', 'delivery_cost',
            'search_radius_km', 'assigned_at', 'created_at', 'updated_at'
        ]
        read_only_fields = [
            'id', 'driver', 'assigned_at', 'picked_up_at', 'delivered_at',
            'created_at', 'updated_at'
        ]

    def get_order_details(self, obj):
        """Return order summary"""
        return {
            'id': obj.order.id,
            'total_amount': str(obj.order.total_amount),
            'items_count': obj.order.order_items.count(),
        }

    def get_distance_to_driver(self, obj):
        """Get current distance from driver to pickup location"""
        distance = obj.get_distance_to_driver()
        return round(distance, 2) if distance else None

    def get_estimated_pickup_time_display(self, obj):
        """Return estimated pickup time in a readable format"""
        if obj.estimated_pickup_time:
            return obj.estimated_pickup_time.isoformat()
        return None

    def get_estimated_delivery_time_display(self, obj):
        """Return estimated delivery time in a readable format"""
        if obj.estimated_delivery_time:
            return obj.estimated_delivery_time.isoformat()
        return None


class DeliveryRequestSerializer(serializers.Serializer):
    """
    Serializer for requesting delivery for an order
    """
    order_id = serializers.IntegerField()
    delivery_latitude = serializers.DecimalField(max_digits=9, decimal_places=6)
    delivery_longitude = serializers.DecimalField(max_digits=9, decimal_places=6)

    def validate_order_id(self, value):
        """Validate that order exists"""
        try:
            Order.objects.get(id=value)
        except Order.DoesNotExist:
            raise serializers.ValidationError("Order not found")
        return value


class NearbyDriversSerializer(serializers.Serializer):
    """
    Serializer for finding nearby drivers
    """
    latitude = serializers.DecimalField(max_digits=9, decimal_places=6)
    longitude = serializers.DecimalField(max_digits=9, decimal_places=6)
    radius_km = serializers.DecimalField(max_digits=5, decimal_places=2, default=5)


class UpdateDriverLocationSerializer(serializers.Serializer):
    """
    Serializer for updating driver location
    """
    latitude = serializers.DecimalField(max_digits=9, decimal_places=6)
    longitude = serializers.DecimalField(max_digits=9, decimal_places=6)


class UpdateDeliveryStatusSerializer(serializers.Serializer):
    """
    Serializer for updating delivery status
    """
    STATUS_CHOICES = (
        ('PICKED_UP', 'Picked Up'),
        ('ON_THE_WAY', 'On the Way'),
        ('DELIVERED', 'Delivered'),
        ('CANCELLED', 'Cancelled'),
    )
    status = serializers.ChoiceField(choices=STATUS_CHOICES)
