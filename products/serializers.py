import json

from rest_framework import serializers
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone as tz
from datetime import timedelta

from config.image_utils import safe_image_url
from users.serializers import VendorProfileSerializer, ProductCardVendorProfileSerializer

from .models import (
    Category, Product, ProductImage, ProductComment, Review, VendorReview,
    ProductSpec, ProductHighlight, ProductLanguage, ProductVariant,
    ServicePackage, ServicePackageFeature,
    ServiceFaq, ServicePortfolioItem,
)

User = get_user_model()


# ─────────────────────────────────────────────────────────────────────────────
#  Nested-data plumbing
# ─────────────────────────────────────────────────────────────────────────────
# Frontend submits product create/edit as multipart FormData (so it can carry
# image files). FormData can't carry nested objects directly, so each list of
# related rows arrives as a JSON-stringified field — `packages_data` is the
# JSON string for the packages array, etc. This field parses that string
# into a real Python list during validation. Empty string / `null` / missing
# field → field absent from validated_data (no change to existing rows).


class _NestedListField(serializers.Field):
    """JSON-stringified-list field that arrives as text from FormData.

    Accepts:
      - Real Python list (used in JSON requests)
      - JSON-string of a list (used in multipart requests from the editor)
      - Empty string / 'null' → treated as "field not provided"
    """

    default_error_messages = {
        'invalid_json': 'Must be valid JSON.',
        'not_a_list': 'Must be a JSON array.',
    }

    def to_internal_value(self, data):
        if isinstance(data, list):
            return data
        if isinstance(data, str):
            stripped = data.strip()
            if stripped == '' or stripped.lower() == 'null':
                raise serializers.SkipField()
            try:
                parsed = json.loads(stripped)
            except (TypeError, ValueError):
                self.fail('invalid_json')
            if not isinstance(parsed, list):
                self.fail('not_a_list')
            return parsed
        self.fail('not_a_list')

    def to_representation(self, value):
        # Read paths use the dedicated nested serializers (specs, highlights,
        # etc.) — this is write-only, so representation isn't used.
        return value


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

    class Meta:
        model = Product
        fields = [
            'id', 'name_en', 'name_rw', 'price',
            'category_slug', 'vendor_shop_name', 'vendor_handle',
            'thumbnail', 'view_count', 'like_count',
        ]

    def get_thumbnail(self, obj):
        try:
            first = obj.images.first()
            if not first or not first.image:
                return None
            # Prefer the image's own upload timestamp so a freshly re-uploaded
            # thumbnail on a legacy product resolves to R2 rather than
            # Cloudinary. The created_at column on ProductImage was added in
            # migration 0013 — guard against schema mismatch (column missing
            # in DB) by treating ANY exception as "no per-image timestamp".
            try:
                created_at = getattr(first, 'created_at', None) or obj.created_at
            except Exception:
                created_at = obj.created_at
            return safe_image_url(first.image, self.context.get('request'), created_at=created_at)
        except Exception as e:
            print(f"[ProductPreviewSerializer.get_thumbnail] {e}")
            try:
                first = obj.images.first()
                return first.image.url if first and first.image else None
            except Exception:
                return None


class CategoryLightSerializer(serializers.ModelSerializer):
    """Category rows without `homepage_products`.

    `homepage_products` costs one random-ordered product query per category,
    so a 30-category list runs 30 of them. Only the home page's category grid
    reads that field — the filter chips, dropdowns and signup forms that make
    up most of the traffic to this endpoint never touch it, and ask for
    `?light=1` instead.
    """
    name = serializers.SerializerMethodField()
    product_count = serializers.IntegerField(read_only=True, default=0)
    shop_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Category
        fields = ['id', 'name', 'name_en', 'name_rw', 'slug', 'image',
                  'product_count', 'shop_count']

    def get_name(self, obj):
        return obj.name_en


class CategorySerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    product_count = serializers.IntegerField(read_only=True, default=0)
    # Number of publicly visible SHOPS in this category (VendorProfile.category),
    # as opposed to product_count which counts products. The shop directory
    # filters and labels its category chips with this.
    shop_count = serializers.IntegerField(read_only=True, default=0)
    homepage_products = serializers.SerializerMethodField()

    class Meta:
        model = Category
        fields = ['id', 'name', 'name_en', 'name_rw', 'slug', 'image',
                  'product_count', 'shop_count', 'homepage_products']

    def get_name(self, obj):
        return obj.name_en

    def get_homepage_products(self, obj):
        # Schema-mismatch guard: prefetch_related('images') hydrates the
        # ProductImage rows, including any new columns added by recent
        # migrations. If migration 0013_productimage_created_at hasn't been
        # applied to the live DB the SELECT raises OperationalError and the
        # whole categories endpoint 500s. Catch that here and return an
        # empty list so the rest of the category payload (name, slug,
        # product_count) still renders.
        try:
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
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning(
                'CategorySerializer.get_homepage_products failed for category=%s: %s',
                getattr(obj, 'id', '?'), e,
            )
            return []


class ShopCategorySerializer(CategorySerializer):
    """Category row for the shop directory's filter chips.

    Same as CategorySerializer minus `homepage_products`, which runs a
    random-ordered product query PER CATEGORY (`order_by('?')[:6]`). The shop
    directory renders chip labels only — it never reads that field — so paying
    for one such query per category on every /shops load is pure waste.
    """

    class Meta(CategorySerializer.Meta):
        fields = [f for f in CategorySerializer.Meta.fields if f != 'homepage_products']


class AdminCategorySerializer(serializers.ModelSerializer):
    """
    Write-enabled category serializer for the admin / catalog-manager
    category-management endpoint (`/api/admin/categories/`).

    Kept deliberately lean — no `homepage_products` (which runs a heavy
    per-row product query) so create/edit stay fast. `slug` is optional on
    write: when omitted or blank it is auto-generated from `name_en` and
    de-duplicated with a numeric suffix. `image` accepts a file upload.
    """
    slug = serializers.SlugField(required=False, allow_blank=True, max_length=50)
    product_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Category
        fields = ['id', 'name_en', 'name_rw', 'slug', 'image', 'product_count']

    def _unique_slug(self, base, instance=None):
        from django.utils.text import slugify
        base = slugify(base) or 'category'
        candidate = base
        n = 2
        qs = Category.objects.all()
        if instance is not None:
            qs = qs.exclude(pk=instance.pk)
        while qs.filter(slug=candidate).exists():
            candidate = f'{base}-{n}'
            n += 1
        return candidate

    def validate_name_en(self, value):
        value = (value or '').strip()
        if not value:
            raise serializers.ValidationError('English name is required.')
        return value

    def create(self, validated_data):
        slug = (validated_data.get('slug') or '').strip()
        validated_data['slug'] = self._unique_slug(slug or validated_data['name_en'])
        # Mirror English name into Kinyarwanda when the latter is left blank.
        if not (validated_data.get('name_rw') or '').strip():
            validated_data['name_rw'] = validated_data['name_en']
        return super().create(validated_data)

    def update(self, instance, validated_data):
        if 'slug' in validated_data:
            slug = (validated_data.get('slug') or '').strip()
            base = slug or validated_data.get('name_en') or instance.name_en
            validated_data['slug'] = self._unique_slug(base, instance=instance)
        if 'name_rw' in validated_data and not (validated_data.get('name_rw') or '').strip():
            validated_data['name_rw'] = validated_data.get('name_en') or instance.name_en
        return super().update(instance, validated_data)


class ProductImageSerializer(serializers.ModelSerializer):
    image = serializers.SerializerMethodField()

    class Meta:
        model = ProductImage
        fields = ['id', 'image', 'is_main']

    def get_image(self, obj):
        try:
            if not obj.image:
                return None
            # Prefer the image's own upload timestamp so re-uploads onto
            # legacy products resolve to R2 instead of being treated as
            # Cloudinary-era based on the parent product's age. Fall back
            # to the product's created_at for rows that predate the
            # ProductImage.created_at column (NULL on legacy rows). Wrap
            # access in try/except so a missing DB column doesn't 500 the
            # request — degrades to product-level created_at gracefully.
            try:
                created_at = getattr(obj, 'created_at', None)
            except Exception:
                created_at = None
            if created_at is None and obj.product_id:
                created_at = getattr(obj.product, 'created_at', None)
            return safe_image_url(obj.image, self.context.get('request'), created_at=created_at)
        except Exception as e:
            print(f"[ProductImageSerializer.get_image] {e}")
            try:
                return obj.image.url
            except Exception:
                return None

class ProductVariantOutSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductVariant
        fields = ['kind', 'label', 'value']


class ProductSpecOutSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductSpec
        fields = ['label', 'value']


class ProductHighlightOutSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductHighlight
        fields = ['text']

    def to_representation(self, obj):
        # Frontend treats highlights as a flat list of strings.
        return obj.text


class ProductLanguageOutSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductLanguage
        fields = ['name']

    def to_representation(self, obj):
        return obj.name


class ServicePackageFeatureOutSerializer(serializers.ModelSerializer):
    class Meta:
        model = ServicePackageFeature
        fields = ['text']

    def to_representation(self, obj):
        return obj.text


class ServicePackageOutSerializer(serializers.ModelSerializer):
    features = ServicePackageFeatureOutSerializer(many=True, read_only=True)

    class Meta:
        model = ServicePackage
        fields = ['name', 'price', 'delivery_days', 'revisions', 'features']


class ServiceFaqOutSerializer(serializers.ModelSerializer):
    class Meta:
        model = ServiceFaq
        fields = ['q_en', 'a_en', 'q_rw', 'a_rw']


class ServicePortfolioItemOutSerializer(serializers.ModelSerializer):
    class Meta:
        model = ServicePortfolioItem
        fields = ['image_url', 'title', 'subtitle']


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
    # True when this specific product is sold wholesale — driven by its own
    # minimum_order_quantity (>1). Lets a "both" shop mix retail and
    # wholesale items in one catalogue and still flip each card correctly.
    is_wholesale = serializers.SerializerMethodField()
    discount_percentage = serializers.SerializerMethodField()
    rating = serializers.SerializerMethodField()
    review_count = serializers.SerializerMethodField()
    is_service = serializers.BooleanField(read_only=True)
    sold_count = serializers.SerializerMethodField()

    # ── Nested READ output (one row per item) ─────────────────────────────
    specs      = ProductSpecOutSerializer(many=True, read_only=True)
    highlights = ProductHighlightOutSerializer(many=True, read_only=True)
    languages  = ProductLanguageOutSerializer(many=True, read_only=True)
    variants   = ProductVariantOutSerializer(many=True, read_only=True)
    packages   = ServicePackageOutSerializer(many=True, read_only=True)
    faqs       = ServiceFaqOutSerializer(many=True, read_only=True)
    portfolio  = ServicePortfolioItemOutSerializer(many=True, read_only=True)

    # ── Nested WRITE input (JSON-stringified arrays from FormData) ────────
    # When present, the matching set of related rows is fully replaced. When
    # absent (missing field), existing rows are left alone — so PATCH that
    # touches only `price` doesn't wipe a service's packages.
    specs_data      = _NestedListField(write_only=True, required=False)
    highlights_data = _NestedListField(write_only=True, required=False)
    languages_data  = _NestedListField(write_only=True, required=False)
    variants_data   = _NestedListField(write_only=True, required=False)
    packages_data   = _NestedListField(write_only=True, required=False)
    faqs_data       = _NestedListField(write_only=True, required=False)
    portfolio_data  = _NestedListField(write_only=True, required=False)
    # How long ago the shop set or confirmed this price
    # (products/price_freshness.py). The product page turns 'aging' / 'stale'
    # into a "check with the seller" note.
    price_age_days = serializers.SerializerMethodField()
    price_status = serializers.SerializerMethodField()

    class Meta:
        model = Product
        fields = [
            'id', 'vendor', 'vendor_id', 'vendor_email', 'vendor_phone', 'vendor_shop_name',
            'vendor_phone_number', 'vendor_whatsapp_number',
            'vendor_payment_phone', 'vendor_payment_name', 'vendor_profile',
            'category', 'category_slug', 'category_name_en', 'category_name_rw',
            'name_en', 'name_rw', 'description_en', 'description_rw',
            'tagline_en', 'tagline_rw', 'video_url',
            'price', 'original_price', 'discount_percentage',
            'price_confirmed_at', 'price_age_days', 'price_status',
            'stock', 'minimum_order_quantity', 'is_wholesale',
            'is_active', 'created_at', 'view_count', 'sold_count',
            'images', 'uploaded_images', 'delete_images',
            'admin_vendor_id', 'like_count', 'is_liked',
            'rating', 'review_count',
            # PHYSICAL / SERVICE structure
            'kind', 'is_service',
            'service_type_en', 'service_type_rw',
            'service_delivery_days', 'service_revisions', 'service_location',
            'about_en', 'about_rw',
            'specs', 'highlights', 'languages', 'variants',
            'packages', 'faqs', 'portfolio',
            'specs_data', 'highlights_data', 'languages_data', 'variants_data',
            'packages_data', 'faqs_data', 'portfolio_data',
        ]
        read_only_fields = ['vendor', 'vendor_id', 'created_at', 'is_service', 'sold_count',
                            'price_confirmed_at']

    def get_price_age_days(self, obj):
        from products.price_freshness import price_age_days
        return price_age_days(getattr(obj, 'price_confirmed_at', None))

    def get_price_status(self, obj):
        from products.price_freshness import price_status
        return price_status(getattr(obj, 'price_confirmed_at', None))

    def get_sold_count(self, obj):
        """Distinct completed orders that contained this product. Used for
        the '235 sold' counter on the detail page. Returns 0 when the orders
        app isn't installed / no rows yet."""
        try:
            from orders.models import OrderItem
            return (
                OrderItem.objects
                .filter(product=obj)
                .values('order_id').distinct().count()
            )
        except Exception:
            return 0

    def to_internal_value(self, data):
        """Normalise the repeated-key FormData shape for uploaded_images.

        Most HTTP clients send ListField data as repeated flat keys
        (`uploaded_images`, `uploaded_images`, ...) rather than the indexed
        shape DRF's ListField expects. Convert before the parent validator
        runs so every file is captured regardless of encoding.
        """
        if hasattr(data, 'getlist'):
            files = data.getlist('uploaded_images')
            if files:
                data = data.copy()
                data.setlist('uploaded_images', files)
        return super().to_internal_value(data)

    def validate_kind(self, value):
        if value and value.upper() not in {Product.KIND_PHYSICAL, Product.KIND_SERVICE}:
            raise serializers.ValidationError("kind must be 'PHYSICAL' or 'SERVICE'.")
        return value.upper() if value else value

    def validate(self, attrs):
        """SERVICE rows never carry stock — force it to 0 either when the
        update sets `kind=SERVICE` or when the existing row is already a
        service. Defence-in-depth for direct API callers; the editor pages
        already coerce this client-side."""
        new_kind = attrs.get('kind')
        effective_kind = (
            new_kind
            if new_kind is not None
            else (self.instance.kind if self.instance else Product.KIND_PHYSICAL)
        )
        if effective_kind == Product.KIND_SERVICE:
            attrs['stock'] = 0
        return super().validate(attrs)

    def get_like_count(self, obj):
        return obj.like_count

    def get_is_liked(self, obj):
        request = self.context.get('request')
        if request and request.user and request.user.is_authenticated:
            return obj.likes.filter(user=request.user).exists()
        return False

    def get_is_wholesale(self, obj):
        try:
            if (getattr(obj, 'minimum_order_quantity', 1) or 1) > 1:
                return True
            # Legacy: a pure-wholesale shop marks every product wholesale even
            # when no explicit per-product MOQ was set. BOTH shops do NOT get
            # this shop-wide override — their items go by MOQ alone.
            return getattr(obj.vendor.vendor_profile, 'shop_type', None) == 'WHOLESALE'
        except Exception:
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

    # ── Nested-write helpers ──────────────────────────────────────────────
    # Each replaces the whole set of related rows for a product. Called from
    # create() AFTER the product exists; called from update() inside a
    # transaction so a half-applied rewrite never persists.

    @staticmethod
    def _replace_specs(product, rows):
        ProductSpec.objects.filter(product=product).delete()
        clean = []
        for i, row in enumerate(rows or []):
            if not isinstance(row, dict):
                continue
            label = str(row.get('label') or '').strip()[:60]
            value = str(row.get('value') or '').strip()[:120]
            if label and value:
                clean.append(ProductSpec(product=product, label=label, value=value, order=i))
        if clean:
            ProductSpec.objects.bulk_create(clean)

    @staticmethod
    def _replace_highlights(product, rows):
        ProductHighlight.objects.filter(product=product).delete()
        clean = []
        for i, text in enumerate(rows or []):
            text = str(text or '').strip()[:80]
            if text:
                clean.append(ProductHighlight(product=product, text=text, order=i))
        if clean:
            ProductHighlight.objects.bulk_create(clean)

    @staticmethod
    def _replace_languages(product, rows):
        ProductLanguage.objects.filter(product=product).delete()
        clean = []
        for i, name in enumerate(rows or []):
            name = str(name or '').strip()[:50]
            if name:
                clean.append(ProductLanguage(product=product, name=name, order=i))
        if clean:
            ProductLanguage.objects.bulk_create(clean)

    @staticmethod
    def _replace_variants(product, rows):
        """Replace every variant row (colour swatches, storage tiers, sizes)."""
        ProductVariant.objects.filter(product=product).delete()
        clean = []
        allowed_kinds = {ProductVariant.KIND_COLOR, ProductVariant.KIND_STORAGE, ProductVariant.KIND_SIZE}
        for i, row in enumerate(rows or []):
            if not isinstance(row, dict):
                continue
            kind = str(row.get('kind') or '').strip().upper()
            if kind not in allowed_kinds:
                continue
            label = str(row.get('label') or '').strip()[:40]
            if not label:
                continue
            value = str(row.get('value') or '').strip()[:40]
            clean.append(ProductVariant(
                product=product, kind=kind, label=label, value=value, order=i,
            ))
        if clean:
            ProductVariant.objects.bulk_create(clean)

    @staticmethod
    def _replace_packages(product, rows):
        # Cascading delete clears ServicePackageFeature rows automatically.
        ServicePackage.objects.filter(product=product).delete()
        for i, row in enumerate(rows or []):
            if not isinstance(row, dict):
                continue
            name = str(row.get('name') or '').strip()[:20]
            if not name:
                continue
            try:
                price = max(0, int(float(row.get('price') or 0)))
            except (TypeError, ValueError):
                price = 0
            delivery_days = row.get('delivery_days')
            try:
                delivery_days = int(delivery_days) if delivery_days not in (None, '') else None
            except (TypeError, ValueError):
                delivery_days = None
            revisions = row.get('revisions')
            try:
                revisions = int(revisions) if revisions not in (None, '') else None
            except (TypeError, ValueError):
                revisions = None
            pkg = ServicePackage.objects.create(
                product=product, name=name, price=price,
                delivery_days=delivery_days, revisions=revisions, order=i,
            )
            features = row.get('features') or []
            if isinstance(features, list):
                feat_rows = []
                for j, feat in enumerate(features):
                    feat = str(feat or '').strip()[:80]
                    if feat:
                        feat_rows.append(ServicePackageFeature(package=pkg, text=feat, order=j))
                if feat_rows:
                    ServicePackageFeature.objects.bulk_create(feat_rows)

    @staticmethod
    def _replace_faqs(product, rows):
        ServiceFaq.objects.filter(product=product).delete()
        clean = []
        for i, row in enumerate(rows or []):
            if not isinstance(row, dict):
                continue
            q_en = str(row.get('q_en') or '').strip()[:200]
            a_en = str(row.get('a_en') or '').strip()
            q_rw = str(row.get('q_rw') or '').strip()[:200]
            a_rw = str(row.get('a_rw') or '').strip()
            if q_en or q_rw:
                clean.append(ServiceFaq(
                    product=product, q_en=q_en, a_en=a_en, q_rw=q_rw, a_rw=a_rw, order=i,
                ))
        if clean:
            ServiceFaq.objects.bulk_create(clean)

    @staticmethod
    def _replace_portfolio(product, rows):
        ServicePortfolioItem.objects.filter(product=product).delete()
        clean = []
        for i, row in enumerate(rows or []):
            if not isinstance(row, dict):
                continue
            # Accept either `image_url` (canonical) or `image` (legacy editor key).
            image_url = str(row.get('image_url') or row.get('image') or '').strip()[:500]
            if not image_url:
                continue
            title = str(row.get('title') or '').strip()[:120]
            subtitle = str(row.get('subtitle') or '').strip()[:200]
            clean.append(ServicePortfolioItem(
                product=product, image_url=image_url,
                title=title, subtitle=subtitle, order=i,
            ))
        if clean:
            ServicePortfolioItem.objects.bulk_create(clean)

    def _apply_nested_writes(self, product, validated_data):
        """Pop every `*_data` field off `validated_data` and apply it. Fields
        that weren't sent are left untouched (existing rows preserved)."""
        if 'specs_data' in validated_data:
            self._replace_specs(product, validated_data.pop('specs_data'))
        if 'highlights_data' in validated_data:
            self._replace_highlights(product, validated_data.pop('highlights_data'))
        if 'languages_data' in validated_data:
            self._replace_languages(product, validated_data.pop('languages_data'))
        if 'variants_data' in validated_data:
            self._replace_variants(product, validated_data.pop('variants_data'))
        if 'packages_data' in validated_data:
            self._replace_packages(product, validated_data.pop('packages_data'))
        if 'faqs_data' in validated_data:
            self._replace_faqs(product, validated_data.pop('faqs_data'))
        if 'portfolio_data' in validated_data:
            self._replace_portfolio(product, validated_data.pop('portfolio_data'))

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

        # Pull every nested write off the payload before passing scalars
        # through to Product.objects.create() — otherwise Django would
        # complain about unknown kwargs.
        nested_data = {
            k: validated_data.pop(k)
            for k in list(validated_data.keys())
            if k.endswith('_data')
        }

        with transaction.atomic():
            try:
                product = Product.objects.create(vendor=vendor_user, **validated_data)
            except Exception as e:
                raise serializers.ValidationError({'detail': str(e)})

            for idx, image in enumerate(uploaded_images):
                ProductImage.objects.create(product=product, image=image, is_main=(idx == 0))

            # Now apply the nested rows (in the same transaction).
            self._apply_nested_writes(product, nested_data)

        return product

    def update(self, instance, validated_data):
        uploaded_images = validated_data.pop('uploaded_images', [])
        delete_image_ids = validated_data.pop('delete_images', [])
        admin_vendor_id = validated_data.pop('admin_vendor_id', None)
        user = self.context['request'].user

        # Ensure user is the vendor, admin, or catalog manager
        is_privileged = user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'CATALOG_MANAGER'}
        if instance.vendor != user and not is_privileged:
            raise serializers.ValidationError({'detail': 'You can only edit your own products'})

        # Privileged users can reassign the product to a different vendor.
        if is_privileged and admin_vendor_id:
            try:
                new_vendor = User.objects.get(pk=admin_vendor_id)
            except User.DoesNotExist:
                raise serializers.ValidationError({'admin_vendor_id': 'Vendor user not found'})
            instance.vendor = new_vendor

        # Pull nested writes off so the scalar-field setattr loop below
        # doesn't try to setattr a list onto a relation manager.
        nested_data = {
            k: validated_data.pop(k)
            for k in list(validated_data.keys())
            if k.endswith('_data')
        }

        with transaction.atomic():
            if delete_image_ids:
                ProductImage.objects.filter(
                    id__in=delete_image_ids, product=instance,
                ).delete()

            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()

            for idx, image in enumerate(uploaded_images):
                # First new image is main only when the product currently has
                # no other images (preserves existing main otherwise).
                is_main = (idx == 0 and not instance.images.exists())
                ProductImage.objects.create(product=instance, image=image, is_main=is_main)

            self._apply_nested_writes(instance, nested_data)

        return instance


class ProductListSerializer(ProductSerializer):
    """Read-only serializer for the product LIST and FEED endpoints.

    Identical field set to `ProductSerializer` — the frontend's product grid,
    cards and local filters keep every key they read today — but the three
    per-row aggregate fields are served from queryset annotations instead of
    issuing their own query per product, and the nested vendor profile drops
    the collections no card renders (see ProductCardVendorProfileSerializer).

    Measured on a 24-product page: 561 queries -> 12.

    The detail path (`retrieve`) deliberately keeps the full `ProductSerializer`
    so a product/service page still gets vendor_rating, completed_orders,
    top_products and social_links.
    """

    vendor_profile = ProductCardVendorProfileSerializer(
        source='vendor.vendor_profile', read_only=True)

    class Meta(ProductSerializer.Meta):
        # The vendor's payout identity is not catalogue data. A listing page
        # was publishing `vendor_email`, `vendor_payment_phone` and
        # `vendor_payment_name` for every vendor on the page, to anyone, signed
        # in or not. Checkout reads them for the single vendor being paid from
        # `GET /api/shops/<vendor_user_id>/payment-details/`; the product
        # DETAIL serializer keeps them, so buy-now is unaffected.
        fields = [f for f in ProductSerializer.Meta.fields if f not in {
            'vendor_email', 'vendor_payment_phone', 'vendor_payment_name',
        }]

    # NOTE: these test for the *presence* of the annotation, not for a truthy
    # value. A product with no reviews annotates `_rating_avg` to NULL, which
    # is the correct answer (None) — checking `is None` instead would treat
    # every review-less product as "not annotated" and fall back to a query
    # per row, which is exactly the N+1 these annotations exist to remove.

    def get_rating(self, obj):
        if not hasattr(obj, '_rating_avg'):
            return super().get_rating(obj)
        avg = obj._rating_avg
        return round(avg, 1) if avg is not None else None

    def get_review_count(self, obj):
        if not hasattr(obj, '_review_count'):
            return super().get_review_count(obj)
        return obj._review_count or 0

    def get_sold_count(self, obj):
        if not hasattr(obj, '_sold_count'):
            return super().get_sold_count(obj)
        return obj._sold_count or 0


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


class VendorReviewSerializer(serializers.ModelSerializer):
    """Read/write representation of a shop (vendor) review."""
    reviewer_name = serializers.CharField(source='user.username', read_only=True)

    class Meta:
        model = VendorReview
        fields = ['id', 'user', 'reviewer_name', 'rating', 'comment', 'created_at']
        read_only_fields = ['id', 'user', 'created_at']

    def validate_rating(self, value):
        if not 1 <= value <= 5:
            raise serializers.ValidationError('Rating must be between 1 and 5.')
        return value
