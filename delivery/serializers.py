from rest_framework import serializers
from .models import DeliveryDriver, Delivery, DriverLocation, DeliveryRating
from orders.models import Order
from users.models import VendorProfile
from django.utils import timezone
from datetime import timedelta


class DeliveryItemSerializer(serializers.Serializer):
    """Minimal order item for the driver's manifest and customer tracking card."""
    product_name = serializers.SerializerMethodField()
    product_image = serializers.SerializerMethodField()
    quantity = serializers.IntegerField()

    def get_product_name(self, obj):
        p = obj.product
        return getattr(p, 'name_en', None) or getattr(p, 'name_rw', None) or ''

    def get_product_image(self, obj):
        request = self.context.get('request')
        first_img = obj.product.images.first()
        if first_img and first_img.image:
            url = first_img.image.url
            return request.build_absolute_uri(url) if request else url
        return None


class DriverProfileSerializer(serializers.ModelSerializer):
    """
    Lightweight serializer used by vendor-facing driver-listing endpoints
    and the driver's own /me/ responses.

    `id` is the driver's **User.id** so callers can use it consistently
    as the path param in /drivers/{id}/location/ and as the `driver` payload
    in assign_driver without needing to track two different PKs.
    """
    id = serializers.SerializerMethodField()
    name = serializers.SerializerMethodField()
    phone = serializers.CharField(source='phone_number')
    photo = serializers.SerializerMethodField()
    vehicle = serializers.CharField(source='vehicle_type')
    vehicle_plate = serializers.CharField(read_only=True)
    license_plate = serializers.CharField(source='vehicle_plate')
    rating = serializers.DecimalField(source='average_rating', max_digits=3, decimal_places=2)
    distance_km = serializers.SerializerMethodField()

    class Meta:
        model = DeliveryDriver
        fields = [
            'id', 'name', 'phone', 'phone_number', 'photo',
            'vehicle', 'vehicle_type', 'vehicle_plate', 'license_plate',
            'is_online', 'is_available', 'current_status',
            'latitude', 'longitude', 'average_rating', 'rating',
            'total_deliveries', 'distance_km',
        ]
        read_only_fields = fields

    def get_id(self, obj):
        return obj.user_id

    def get_name(self, obj):
        return obj.user.get_full_name() or obj.user.username

    def get_photo(self, obj):
        return None  # No profile_picture field on DeliveryDriver yet

    def get_distance_km(self, obj):
        return getattr(obj, '_distance_km', None)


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
    national_id_image = serializers.SerializerMethodField()
    vehicle_paper = serializers.SerializerMethodField()

    class Meta:
        model = DeliveryDriver
        fields = [
            'id', 'name', 'username', 'email', 'phone',
            'vehicle_type', 'license_plate',
            'is_online', 'is_available', 'current_status',
            'total_deliveries', 'average_rating',
            'completed_orders',
            'is_active', 'is_approved', 'created_at',
            'address', 'national_id_image', 'vehicle_paper',
        ]
        read_only_fields = [
            'id', 'name', 'username', 'email', 'phone', 'vehicle_type', 'license_plate',
            'is_online', 'current_status', 'total_deliveries', 'average_rating',
            'completed_orders', 'is_active', 'is_approved', 'created_at',
            'address', 'national_id_image', 'vehicle_paper',
        ]

    def get_name(self, obj):
        return obj.user.get_full_name() or obj.user.username

    def get_completed_orders(self, obj):
        return Order.objects.filter(driver=obj, status='DELIVERED').count()

    def _absolute(self, file_field):
        if not file_field:
            return None
        request = self.context.get('request')
        url = file_field.url
        return request.build_absolute_uri(url) if request else url

    def get_national_id_image(self, obj):
        return self._absolute(obj.national_id_image)

    def get_vehicle_paper(self, obj):
        return self._absolute(obj.vehicle_paper)


class AdminDriverCreateSerializer(serializers.Serializer):
    """
    Admin "Add Driver" form payload.

    Creates a User with role=DRIVER and a linked DeliveryDriver profile in
    a single atomic step. Designed for the admin dashboard's add-driver
    modal, NOT for self-signup — drivers are onboarded manually by admins.

    Required: name (or first/last), phone_number, vehicle_type
    Optional: email, password (generated if missing), vehicle_plate / license_plate
    """
    first_name    = serializers.CharField(required=False, allow_blank=True, max_length=150)
    last_name     = serializers.CharField(required=False, allow_blank=True, max_length=150)
    name          = serializers.CharField(required=False, allow_blank=True, max_length=255,
                                          help_text='Full name — split into first/last server-side.')
    email         = serializers.EmailField(required=False, allow_blank=True)
    phone_number  = serializers.CharField(required=True, max_length=20)
    password      = serializers.CharField(required=False, allow_blank=True, max_length=128,
                                          write_only=True)
    vehicle_type  = serializers.CharField(required=False, allow_blank=True, max_length=50)
    vehicle_plate = serializers.CharField(required=False, allow_blank=True, max_length=20)
    # Frontend uses either `license_plate` or `vehicle_plate` — accept both.
    license_plate = serializers.CharField(required=False, allow_blank=True, max_length=20)

    def validate(self, attrs):
        # Resolve a usable name from whichever fields the admin filled in.
        first = (attrs.get('first_name') or '').strip()
        last  = (attrs.get('last_name')  or '').strip()
        full  = (attrs.get('name')       or '').strip()
        if not first and not last and not full:
            raise serializers.ValidationError(
                {'name': 'Provide either name or first_name/last_name.'}
            )
        if full and not first and not last:
            parts = full.split(None, 1)
            attrs['first_name'] = parts[0]
            attrs['last_name'] = parts[1] if len(parts) > 1 else ''
        else:
            attrs['first_name'] = first
            attrs['last_name']  = last

        if not (attrs.get('phone_number') or '').strip():
            raise serializers.ValidationError({'phone_number': 'Phone number is required.'})

        # Either vehicle_plate or license_plate is fine — collapse to vehicle_plate.
        plate = (attrs.pop('vehicle_plate', '') or attrs.pop('license_plate', '') or '').strip()
        attrs['vehicle_plate'] = plate

        if not (attrs.get('vehicle_type') or '').strip():
            attrs['vehicle_type'] = 'Motorcycle'
        return attrs

    def create(self, validated_data):
        from django.contrib.auth import get_user_model
        from django.db import transaction
        from django.utils.text import slugify
        import secrets

        User = get_user_model()

        first_name = validated_data['first_name']
        last_name  = validated_data['last_name']
        email      = (validated_data.get('email') or '').strip().lower()
        phone      = validated_data['phone_number'].strip()
        password   = (validated_data.get('password') or '').strip() or secrets.token_urlsafe(10)

        # Slugified URL-safe username, with a numeric suffix when needed.
        full_name = f'{first_name} {last_name}'.strip()
        base_slug = slugify(full_name) or f'driver-{phone[-4:] or "x"}'
        username  = base_slug
        while User.objects.filter(username=username).exists():
            username = f'{base_slug}-{secrets.token_hex(2)}'

        if email and User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError(
                {'email': 'A user with this email already exists.'}
            )

        with transaction.atomic():
            user = User.objects.create_user(
                username=username,
                email=email or '',
                password=password,
                first_name=first_name,
                last_name=last_name,
                phone_number=phone,
                role='DRIVER',
            )
            # Email is admin-set; treat it as already verified so the new
            # driver can log into the driver app without the verification dance.
            try:
                user.email_verified = True
                user.is_verified = True
                user.save(update_fields=['email_verified', 'is_verified'])
            except Exception:
                pass

            driver = DeliveryDriver.objects.create(
                user=user,
                phone_number=phone,
                vehicle_type=validated_data['vehicle_type'],
                vehicle_plate=validated_data.get('vehicle_plate', ''),
                current_status='OFFLINE',
                is_online=False,
                is_available=False,
                is_active=True,
            )
        # Expose the auto-generated password back to the admin so they can
        # share it with the new driver out-of-band.
        driver._generated_password = password if not (validated_data.get('password') or '').strip() else None
        return driver


class DriverLocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = DriverLocation
        fields = ['id', 'latitude', 'longitude', 'timestamp']
        read_only_fields = ['id', 'timestamp']


class DeliveryDriverSerializer(serializers.ModelSerializer):
    """Full driver serializer — used for /me/ and nested inside DeliverySerializer.
    `id` is User.id for consistency with DriverProfileSerializer."""
    id = serializers.SerializerMethodField()
    name = serializers.SerializerMethodField()
    phone = serializers.CharField(source='phone_number', read_only=True)
    photo = serializers.SerializerMethodField()
    rating = serializers.DecimalField(source='average_rating', max_digits=3, decimal_places=2, read_only=True)
    distance_to_location = serializers.SerializerMethodField()
    national_id_image = serializers.SerializerMethodField()
    vehicle_paper = serializers.SerializerMethodField()

    class Meta:
        model = DeliveryDriver
        fields = [
            'id', 'user', 'name', 'phone', 'phone_number', 'photo',
            'vehicle_type', 'vehicle_plate',
            'address', 'national_id_image', 'vehicle_paper',
            'current_status', 'is_online', 'is_available',
            'latitude', 'longitude', 'last_location_update',
            'total_deliveries', 'average_rating', 'rating',
            'is_active', 'is_approved',
            'distance_to_location',
        ]
        read_only_fields = [
            'id', 'total_deliveries', 'average_rating', 'rating',
            'last_location_update', 'is_approved',
        ]

    def get_id(self, obj):
        return obj.user_id

    def get_name(self, obj):
        return obj.user.get_full_name() or obj.user.username

    def get_photo(self, obj):
        return None

    def _absolute(self, file_field):
        if not file_field:
            return None
        request = self.context.get('request')
        url = file_field.url
        return request.build_absolute_uri(url) if request else url

    def get_national_id_image(self, obj):
        return self._absolute(obj.national_id_image)

    def get_vehicle_paper(self, obj):
        return self._absolute(obj.vehicle_paper)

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
    items = serializers.SerializerMethodField()
    distance_to_driver = serializers.SerializerMethodField()
    estimated_pickup_time_display = serializers.SerializerMethodField()
    estimated_delivery_time_display = serializers.SerializerMethodField()
    shop = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()

    class Meta:
        model = Delivery
        fields = [
            'id', 'order', 'order_details', 'items', 'vendor', 'driver', 'status',
            'pickup_address', 'delivery_address',
            'pickup_latitude', 'pickup_longitude',
            'delivery_latitude', 'delivery_longitude',
            'estimated_distance', 'distance_to_driver',
            'estimated_pickup_time', 'estimated_pickup_time_display',
            'estimated_delivery_time', 'estimated_delivery_time_display',
            'picked_up_at', 'delivered_at', 'delivery_cost',
            'search_radius_km', 'assigned_at', 'created_at', 'updated_at',
            'shop', 'customer_phone',
        ]
        read_only_fields = [
            'id', 'driver', 'assigned_at', 'picked_up_at', 'delivered_at',
            'created_at', 'updated_at'
        ]

    def get_order_details(self, obj):
        return {
            'id': obj.order.id,
            'total_amount': str(obj.order.total_amount),
            'items_count': obj.order.order_items.count(),
        }

    def get_items(self, obj):
        items = obj.order.order_items.select_related('product').prefetch_related('product__images')
        return DeliveryItemSerializer(items, many=True, context=self.context).data

    def get_distance_to_driver(self, obj):
        distance = obj.get_distance_to_driver()
        return round(distance, 2) if distance else None

    def get_estimated_pickup_time_display(self, obj):
        if obj.estimated_pickup_time:
            return obj.estimated_pickup_time.isoformat()
        return None

    def get_estimated_delivery_time_display(self, obj):
        if obj.estimated_delivery_time:
            return obj.estimated_delivery_time.isoformat()
        return None

    def get_shop(self, obj):
        v = obj.vendor
        if not v:
            return None
        return {
            'shop_name': v.shop_name,
            'shop_phone': v.phone_number or v.whatsapp_number or '',
            'pickup_address': obj.pickup_address,
            'district': v.district.name_en if v.district_id else '',
            'sector': v.sector.name_en if v.sector_id else '',
            'shop_latitude': float(obj.pickup_latitude) if obj.pickup_latitude else None,
            'shop_longitude': float(obj.pickup_longitude) if obj.pickup_longitude else None,
        }

    def get_customer_phone(self, obj):
        order = obj.order
        if order.customer_id:
            return getattr(order.customer, 'phone_number', '') or ''
        return order.guest_phone or ''


class DeliveryRequestSerializer(serializers.Serializer):
    """
    Request delivery for an order.

    Accepts both 'order_id' (legacy web) and 'order' (Flutter app).
    Delivery coordinates are optional — when omitted they default to 0
    and can be updated later via the tracking endpoint.
    """
    order_id = serializers.IntegerField(required=False)
    order = serializers.IntegerField(required=False)
    delivery_latitude = serializers.DecimalField(max_digits=9, decimal_places=6, required=False, default=0)
    delivery_longitude = serializers.DecimalField(max_digits=9, decimal_places=6, required=False, default=0)
    # Optional store pickup coords. The vendor's saved shop pin is used by
    # default; these let the client override it with the vendor's live GPS
    # (captured in the browser/app at request time) when no pin is saved.
    pickup_latitude = serializers.DecimalField(max_digits=9, decimal_places=6, required=False, allow_null=True)
    pickup_longitude = serializers.DecimalField(max_digits=9, decimal_places=6, required=False, allow_null=True)

    def validate(self, attrs):
        order_id = attrs.get('order_id') or attrs.get('order')
        if not order_id:
            raise serializers.ValidationError({'order': 'order or order_id is required.'})
        try:
            Order.objects.get(id=order_id)
        except Order.DoesNotExist:
            raise serializers.ValidationError({'order': 'Order not found.'})
        attrs['order_id'] = order_id
        return attrs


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
