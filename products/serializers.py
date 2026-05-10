from rest_framework import serializers
from .models import Category, Product, ProductImage, ProductComment, Review
from users.serializers import VendorProfileSerializer
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone as tz
from datetime import timedelta
from config.image_utils import safe_image_url

User = get_user_model()


class ProductPreviewSerializer(serializers.ModelSerializer):
    """Lightweight read-only serializer used for homepage category rows."""
    thumbnail = serializers.SerializerMethodField()
    vendor_shop_name = serializers.CharField(
        source='vendor.vendor_profile.shop_name', read_only=True, default=''
    )
    vendor_handle = serializers.CharField(
        source='vendor.vendor_profile.handle', read_only=True, default=''
    )
    category_slug = serializers.CharField(source='category.slug', read_only=True)

    kind = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            'id', 'kind', 'name_en', 'name_rw', 'price',
            'category_slug', 'vendor_shop_name', 'vendor_handle',
            'thumbnail', 'view_count', 'like_count',
        ]

    def get_kind(self, obj):
        # Read defensively — `metadata` may be NULL on legacy rows or
        # absent entirely if the migration hasn't run yet.
        meta = getattr(obj, 'metadata', None) or {}
        k = (meta.get('kind') or 'PHYSICAL').upper()
        return 'SERVICE' if k == 'SERVICE' else 'PHYSICAL'

    def get_thumbnail(self, obj):
        try:
            first = obj.images.first()
            if not first or not first.image:
                return None
            return safe_image_url(first.image, self.context.get('request'), created_at=obj.created_at)
        except Exception as e:
            print(f"[ProductPreviewSerializer.get_thumbnail] {e}")
            try:
                first = obj.images.first()
                return first.image.url if first and first.image else None
            except Exception:
                return None


class CategorySerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    product_count = serializers.IntegerField(read_only=True, default=0)
    homepage_products = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = ['id', 'name', 'name_en', 'name_rw', 'slug', 'image',
                  'product_count', 'homepage_products']

    def get_name(self, obj):
        return obj.name_en

    def get_homepage_products(self, obj):
        today = tz.now().date()
        grace_cutoff = tz.now() - timedelta(hours=24)
        visible_q = (
            Q(vendor__vendor_profile__is_approved=True,
              vendor__vendor_profile__subscription_expiry__isnull=False,
              vendor__vendor_profile__subscription_expiry__gte=today)
            | Q(vendor__vendor_profile__is_approved=False,
                vendor__vendor_profile__created_at__gte=grace_cutoff)
        )
        products = (
            obj.products
            .filter(is_active=True)
            .filter(visible_q)
            .select_related('vendor__vendor_profile', 'category')
            .prefetch_related('images')
            .order_by('?')[:6]
        )
        return ProductPreviewSerializer(
            products, many=True, context=self.context
        ).data

class ProductImageSerializer(serializers.ModelSerializer):
    image = serializers.SerializerMethodField()

    class Meta:
        model = ProductImage
        fields = ['id', 'image', 'is_main']

    def get_image(self, obj):
        try:
            if not obj.image:
                return None
            created_at = getattr(obj.product, 'created_at', None) if obj.product_id else None
            return safe_image_url(obj.image, self.context.get('request'), created_at=created_at)
        except Exception as e:
            print(f"[ProductImageSerializer.get_image] {e}")
            try:
                return obj.image.url
            except Exception:
                return None

class ProductSerializer(serializers.ModelSerializer):
    vendor = serializers.StringRelatedField(read_only=True)
    vendor_id = serializers.IntegerField(source='vendor.id', read_only=True)
    vendor_email = serializers.EmailField(source='vendor.email', read_only=True)
    vendor_phone = serializers.CharField(source='vendor.phone_number', read_only=True)
    vendor_shop_name = serializers.SerializerMethodField()
    vendor_phone_number = serializers.SerializerMethodField()
    vendor_whatsapp_number = serializers.SerializerMethodField()
    vendor_payment_phone = serializers.SerializerMethodField()
    vendor_payment_name = serializers.SerializerMethodField()
    vendor_profile = VendorProfileSerializer(source='vendor.vendor_profile', read_only=True)
    category_slug = serializers.CharField(source='category.slug', read_only=True)
    category_name_en = serializers.CharField(source='category.name_en', read_only=True)
    category_name_rw = serializers.CharField(source='category.name_rw', read_only=True)
    images = ProductImageSerializer(many=True, read_only=True)
    uploaded_images = serializers.ListField(
        child=serializers.ImageField(max_length=1000000, allow_empty_file=False, use_url=False),
        write_only=True,
        required=False
    )
    delete_images = serializers.ListField(
        child=serializers.IntegerField(),
        write_only=True,
        required=False
    )
    admin_vendor_id = serializers.IntegerField(write_only=True, required=False)
    like_count = serializers.SerializerMethodField()
    is_liked = serializers.SerializerMethodField()
    discount_percentage = serializers.SerializerMethodField()
    rating = serializers.SerializerMethodField()
    review_count = serializers.SerializerMethodField()
    # `metadata` is a JSONField on Product holding kind/specs/highlights/
    # service.* — see Product.metadata docstring. Exposed read-write so
    # vendor/admin forms can persist the structured data; `kind` is a
    # convenience read derived from metadata.kind.
    metadata = serializers.JSONField(required=False, allow_null=True)
    kind = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            'id', 'vendor', 'vendor_id', 'vendor_email', 'vendor_phone', 'vendor_shop_name',
            'vendor_phone_number', 'vendor_whatsapp_number',
            'vendor_payment_phone', 'vendor_payment_name', 'vendor_profile',
            'category', 'category_slug', 'category_name_en', 'category_name_rw',
            'kind', 'metadata',
            'name_en', 'name_rw', 'description_en', 'description_rw',
            'price', 'original_price', 'discount_percentage',
            'stock', 'is_active', 'created_at', 'view_count', 'images', 'uploaded_images', 'delete_images',
            'admin_vendor_id', 'like_count', 'is_liked',
            'rating', 'review_count',
        ]
        read_only_fields = ['vendor', 'vendor_id', 'created_at']

    def get_kind(self, obj):
        meta = getattr(obj, 'metadata', None) or {}
        k = (meta.get('kind') or 'PHYSICAL').upper()
        return 'SERVICE' if k == 'SERVICE' else 'PHYSICAL'

    def validate_metadata(self, value):
        # Accept None/empty silently. If provided, must be an object so
        # downstream code can dict-access it.
        if value in (None, ''):
            return None
        if not isinstance(value, dict):
            raise serializers.ValidationError('metadata must be a JSON object.')
        kind = (value.get('kind') or 'PHYSICAL').upper()
        if kind not in ('PHYSICAL', 'SERVICE'):
            raise serializers.ValidationError('metadata.kind must be PHYSICAL or SERVICE.')
        value['kind'] = kind
        # Light shape checks on the nested service block.
        svc = value.get('service')
        if svc is not None and not isinstance(svc, dict):
            raise serializers.ValidationError('metadata.service must be a JSON object.')
        if svc:
            for key in ('packages', 'portfolio', 'faqs'):
                v = svc.get(key)
                if v is not None and not isinstance(v, list):
                    raise serializers.ValidationError(f'metadata.service.{key} must be a list.')
        specs = value.get('specs')
        if specs is not None and not isinstance(specs, list):
            raise serializers.ValidationError('metadata.specs must be a list of {label, value} objects.')
        return value

    def to_internal_value(self, data):
        """
        DRF's ListField expects either indexed keys (uploaded_images[0],
        uploaded_images[1], …) or a real Python list.  Most HTTP clients and
        browsers send repeated flat keys instead (uploaded_images, uploaded_images, …).
        Normalise both formats into a list before the parent validator runs so
        all files are captured regardless of how the frontend encodes them.
        """
        if hasattr(data, 'getlist'):
            files = data.getlist('uploaded_images')
            if files:
                data = data.copy()
                data.setlist('uploaded_images', files)
        return super().to_internal_value(data)

    def get_like_count(self, obj):
        return obj.like_count

    def get_is_liked(self, obj):
        request = self.context.get('request')
        if request and request.user and request.user.is_authenticated:
            return obj.likes.filter(user=request.user).exists()
        return False

    def get_discount_percentage(self, obj):
        if obj.original_price and obj.original_price > obj.price:
            pct = round((1 - obj.price / obj.original_price) * 100)
            return f'-{pct}%'
        return None

    def get_rating(self, obj):
        from django.db.models import Avg
        result = obj.reviews.aggregate(avg=Avg('rating'))
        avg = result.get('avg')
        return round(avg, 1) if avg is not None else None

    def get_review_count(self, obj):
        return obj.reviews.count()

    def validate(self, attrs):
        # Services have no stock. Coerce whatever the client sent to 0 so
        # the cart layer doesn't accidentally show "Out of Stock".
        md = attrs.get('metadata')
        if md and isinstance(md, dict) and (md.get('kind') or '').upper() == 'SERVICE':
            attrs['stock'] = 0
        return attrs

    def validate_name_en(self, value):
        if not value or not value.strip():
            raise serializers.ValidationError('Product name (English) is required.')
        return value

    def validate_name_rw(self, value):
        if not value or not value.strip():
            raise serializers.ValidationError('Product name (Kinyarwanda) is required.')
        return value

    def validate_price(self, value):
        if value is None or value <= 0:
            raise serializers.ValidationError('Price must be greater than 0.')
        return value

    def validate_stock(self, value):
        if value is None or value < 0:
            raise serializers.ValidationError('Stock cannot be negative.')
        return value

    def validate_category(self, value):
        if not value:
            raise serializers.ValidationError('Category is required.')
        return value

    def get_vendor_shop_name(self, obj):
        try:
            return getattr(obj.vendor.vendor_profile, 'shop_name', None)
        except Exception:
            return None

    def get_vendor_phone_number(self, obj):
        try:
            return getattr(obj.vendor.vendor_profile, 'phone_number', None)
        except Exception:
            return None

    def get_vendor_whatsapp_number(self, obj):
        try:
            return getattr(obj.vendor.vendor_profile, 'whatsapp_number', None)
        except Exception:
            return None

    def get_vendor_payment_phone(self, obj):
        try:
            return getattr(obj.vendor.vendor_profile, 'payment_phone', None)
        except Exception:
            return None

    def get_vendor_payment_name(self, obj):
        try:
            return getattr(obj.vendor.vendor_profile, 'payment_name', None)
        except Exception:
            return None

    def create(self, validated_data):
        uploaded_images = validated_data.pop('uploaded_images', [])
        admin_vendor_id = validated_data.pop('admin_vendor_id', None)
        # vendor may be injected by perform_create for admin/superuser scenarios
        vendor_user = validated_data.pop('vendor', None)
        user = self.context['request'].user

        is_privileged = user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'CATALOG_MANAGER'}
        if not user.is_authenticated or (
            getattr(user, 'role', '') not in {'VENDOR', 'ADMIN', 'CATALOG_MANAGER'} and not user.is_superuser
        ):
            raise serializers.ValidationError({'detail': 'Only vendors can create products'})

        if vendor_user is None:
            if is_privileged and admin_vendor_id:
                try:
                    vendor_user = User.objects.get(pk=admin_vendor_id)
                except User.DoesNotExist:
                    raise serializers.ValidationError({'admin_vendor_id': 'Vendor user not found'})
            else:
                vendor_user = user

        category = validated_data.get('category')
        if not category:
            raise serializers.ValidationError({'category': 'Category is required'})

        try:
            product = Product.objects.create(vendor=vendor_user, **validated_data)
        except Exception as e:
            raise serializers.ValidationError({'detail': str(e)})

        # Create ProductImage objects for each uploaded image
        for idx, image in enumerate(uploaded_images):
            is_main = idx == 0  # First image is main
            ProductImage.objects.create(product=product, image=image, is_main=is_main)

        return product

    def update(self, instance, validated_data):
        uploaded_images = validated_data.pop('uploaded_images', [])
        delete_image_ids = validated_data.pop('delete_images', [])
        user = self.context['request'].user
        
        # Ensure user is the vendor, admin, or catalog manager
        is_privileged = user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'CATALOG_MANAGER'}
        if instance.vendor != user and not is_privileged:
            raise serializers.ValidationError({'detail': 'You can only edit your own products'})
        
        # Delete images that were marked for removal
        if delete_image_ids:
            ProductImage.objects.filter(
                id__in=delete_image_ids,
                product=instance
            ).delete()
        
        # Update basic fields
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        
        # Add new images if provided
        for idx, image in enumerate(uploaded_images):
            is_main = False
            # If no existing images, first new image is main
            if not instance.images.exists() and idx == 0:
                is_main = True
            ProductImage.objects.create(product=instance, image=image, is_main=is_main)
        
        return instance


class ProductCommentSerializer(serializers.ModelSerializer):
    replies = serializers.SerializerMethodField()

    class Meta:
        model = ProductComment
        fields = ['id', 'author_name', 'content', 'parent', 'replies', 'created_at']
        read_only_fields = ['id', 'author_name', 'created_at', 'replies']

    def get_replies(self, obj):
        # Only recurse for top-level comments to avoid deep nesting cost
        if obj.parent is None:
            return ProductCommentSerializer(obj.replies.all(), many=True).data
        return []


class ReviewSerializer(serializers.ModelSerializer):
    reviewer_name = serializers.CharField(source='user.username', read_only=True)

    class Meta:
        model = Review
        fields = ['id', 'user', 'reviewer_name', 'rating', 'comment', 'created_at']
        read_only_fields = ['id', 'user', 'created_at']

    def validate_rating(self, value):
        if not 1 <= value <= 5:
            raise serializers.ValidationError('Rating must be between 1 and 5.')
        return value
