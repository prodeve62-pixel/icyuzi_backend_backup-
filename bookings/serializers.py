"""Serializers for the bookings app."""

from rest_framework import serializers
from django.contrib.auth import get_user_model

from products.models import Product
from .models import ServiceBooking

User = get_user_model()


class _ProductBriefSerializer(serializers.ModelSerializer):
    """Lightweight nested view of the service product on a booking."""
    main_image = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = ['id', 'name_en', 'name_rw', 'price', 'main_image', 'service_location']

    def get_main_image(self, obj):
        try:
            first = obj.images.all().first()
            if first and first.image:
                from config.image_utils import safe_image_url
                request = self.context.get('request')
                return safe_image_url(first.image, request, created_at=getattr(first, 'created_at', None))
        except Exception:
            pass
        return None


class _UserBriefSerializer(serializers.ModelSerializer):
    """Minimal customer / vendor surface for booking detail views."""
    full_name = serializers.SerializerMethodField()
    shop_name = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ['id', 'username', 'email', 'full_name', 'phone_number', 'shop_name']

    def get_full_name(self, obj):
        full = f'{obj.first_name} {obj.last_name}'.strip()
        return full or obj.username

    def get_shop_name(self, obj):
        try:
            return obj.vendor_profile.shop_name
        except Exception:
            return ''


class ServiceBookingSerializer(serializers.ModelSerializer):
    """
    Read / write serializer for ServiceBooking.

    Write side
    ──────────
    Customers post `product` (the service ID), the chosen package, schedule
    fields, requirements, plus their contact info (guest_name / guest_email
    / guest_phone) when not authenticated. The vendor + customer FKs are
    set server-side — never trusted from the client.

    Read side
    ─────────
    Nested product / customer / vendor blocks save the dashboard a separate
    fetch.  Status is read-only for customers; vendors mutate it through the
    dedicated action endpoints (`confirm`, `reject`, `complete`, `cancel`)
    not through PATCH on the field directly.
    """

    product       = serializers.PrimaryKeyRelatedField(queryset=Product.objects.all())
    product_detail = _ProductBriefSerializer(source='product', read_only=True)
    customer_detail = _UserBriefSerializer(source='customer', read_only=True)
    vendor_detail   = _UserBriefSerializer(source='vendor', read_only=True)
    contact_name  = serializers.CharField(read_only=True)
    contact_email = serializers.CharField(read_only=True)
    contact_phone = serializers.CharField(read_only=True)

    class Meta:
        model = ServiceBooking
        fields = [
            'id', 'product', 'product_detail',
            'customer', 'customer_detail', 'vendor', 'vendor_detail',
            'guest_name', 'guest_email', 'guest_phone',
            'package_name', 'package_price',
            'service_date', 'service_time', 'duration_hours',
            'service_location', 'requirements',
            'status', 'source', 'vendor_response', 'cancellation_reason',
            'contact_name', 'contact_email', 'contact_phone',
            'created_at', 'updated_at',
            'confirmed_at', 'completed_at', 'cancelled_at',
        ]
        read_only_fields = [
            'id', 'customer', 'vendor', 'status', 'source',
            'vendor_response', 'cancellation_reason',
            'contact_name', 'contact_email', 'contact_phone',
            'created_at', 'updated_at',
            'confirmed_at', 'completed_at', 'cancelled_at',
        ]

    # ── Validation ────────────────────────────────────────────────────
    def validate_product(self, product):
        # Only services are bookable. Physical products go through orders.
        try:
            kind = (product.kind or '').upper()
        except Exception:
            kind = 'PHYSICAL'
        if kind != 'SERVICE':
            raise serializers.ValidationError(
                'Only services can be booked. Physical products use the orders flow.'
            )
        if not product.is_active:
            raise serializers.ValidationError('This service is not currently accepting bookings.')
        return product

    def validate(self, attrs):
        request = self.context.get('request')
        is_guest = not (request and request.user and request.user.is_authenticated)

        if is_guest:
            missing = []
            if not (attrs.get('guest_name') or '').strip():
                missing.append('guest_name')
            phone = (attrs.get('guest_phone') or '').strip()
            email = (attrs.get('guest_email') or '').strip()
            if not phone and not email:
                missing.append('guest_phone_or_email')
            if missing:
                raise serializers.ValidationError({
                    'detail': 'Guests must supply a name plus a phone number or email.',
                    'missing': missing,
                })

        # service_date in the past is almost certainly a typo.
        from django.utils import timezone
        sd = attrs.get('service_date')
        if sd and sd < timezone.now().date():
            raise serializers.ValidationError({
                'service_date': 'Service date cannot be in the past.'
            })

        return attrs

    def create(self, validated_data):
        request = self.context.get('request')
        product = validated_data['product']

        # vendor is always derived from product, never trusted from client
        validated_data['vendor'] = product.vendor

        # customer FK is set from the authenticated user; guest fields cover
        # unauthenticated submissions.
        if request and request.user and request.user.is_authenticated:
            validated_data['customer'] = request.user
            # If the logged-in user didn't supply guest_* fields, default
            # them from their profile so vendor still gets a contact name.
            if not validated_data.get('guest_name'):
                full = f'{request.user.first_name} {request.user.last_name}'.strip()
                validated_data['guest_name'] = full or request.user.username
            if not validated_data.get('guest_email'):
                validated_data['guest_email'] = request.user.email or ''
            if not validated_data.get('guest_phone'):
                validated_data['guest_phone'] = getattr(request.user, 'phone_number', '') or ''

        # Default the service location to the vendor's address when unspecified.
        if not validated_data.get('service_location'):
            try:
                validated_data['service_location'] = (
                    product.service_location
                    or getattr(product.vendor.vendor_profile, 'address', '')
                    or ''
                )
            except Exception:
                pass

        return super().create(validated_data)


class ServiceBookingStatusActionSerializer(serializers.Serializer):
    """Body for the confirm/reject/cancel/complete vendor actions."""
    response = serializers.CharField(required=False, allow_blank=True, max_length=1000)
    reason   = serializers.CharField(required=False, allow_blank=True, max_length=1000)
