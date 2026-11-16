from django.db import models
from django.conf import settings

class Category(models.Model):
    name_en = models.CharField(max_length=100)
    name_rw = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)
    image = models.ImageField(upload_to='categories/', blank=True, null=True)

    class Meta:
        verbose_name_plural = "Categories"
        ordering = ['name_en']

    def __str__(self):
        return self.name_en

def _price_key(value):
    """Compare prices by value, so 1000 and Decimal('1000.00') are the same price."""
    from decimal import Decimal, InvalidOperation
    if value is None or value == '':
        return None
    try:
        return Decimal(str(value)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return str(value)


class Product(models.Model):
    KIND_PHYSICAL = 'PHYSICAL'
    KIND_SERVICE = 'SERVICE'
    KIND_CHOICES = [
        (KIND_PHYSICAL, 'Physical Product'),
        (KIND_SERVICE, 'Service'),
    ]

    vendor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='products')
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, related_name='products')
    name_en = models.CharField(max_length=255, default='')
    name_rw = models.CharField(max_length=255, default='')
    description_en = models.TextField(default='')
    description_rw = models.TextField(default='')
    price = models.DecimalField(max_digits=10, decimal_places=2)
    original_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    stock = models.PositiveIntegerField(default=0)
    # Wholesale minimum-order-quantity. 1 = no minimum (retail). When
    # > 1, the cart layer rejects any add-to-cart that doesn't meet
    # the threshold and the checkout enforces it server-side too.
    # Set per-product so a wholesale shop can mix MOQs (rice 5,
    # cement 20, egg tray 10, etc.).
    minimum_order_quantity = models.PositiveIntegerField(default=1)
    is_active = models.BooleanField(default=True)
    view_count = models.PositiveIntegerField(default=0)
    like_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    # When the shop last set or confirmed this price (products/price_freshness.py).
    # Moves only when price / original_price change or the vendor confirms —
    # unlike updated_at, which any save (stock, embedding…) bumps.
    price_confirmed_at = models.DateTimeField(null=True, blank=True, db_index=True)

    # 768-dim semantic embedding (Gemini text-embedding-004) used by the AI
    # assistant's hybrid search. Backfilled by `manage.py embed_products`.
    embedding = models.JSONField(null=True, blank=True)
    embedding_updated_at = models.DateTimeField(null=True, blank=True)

    # PHYSICAL vs SERVICE discriminator. Stock/cart layers treat SERVICE
    # listings as always-in-stock; specs/highlights only apply to PHYSICAL;
    # packages/faqs/portfolio/service_* fields only apply to SERVICE.
    kind = models.CharField(
        max_length=10, choices=KIND_CHOICES, default=KIND_PHYSICAL, db_index=True,
    )

    # Short marketing tagline that appears under the product name on detail
    # pages and inside product cards (e.g. "Unique, modern and memorable
    # logos for your brand"). Distinct from description_* which is long-form.
    tagline_en = models.CharField(max_length=160, blank=True, default='')
    tagline_rw = models.CharField(max_length=160, blank=True, default='')

    # Optional intro video (YouTube / vimeo / R2 URL). Surfaced as the "Play
    # Video" pill over the hero on both product and service detail pages.
    video_url = models.URLField(max_length=500, blank=True, default='')

    # Service sub-category — finer-grained than the Category FK. Shown in the
    # breadcrumb ("Graphic Design > Logo Design") and the service-info table.
    # Only meaningful when kind=SERVICE.
    service_type_en = models.CharField(max_length=60, blank=True, default='')
    service_type_rw = models.CharField(max_length=60, blank=True, default='')

    # Service-level header info. NULL/blank when kind=PHYSICAL.
    service_delivery_days = models.PositiveIntegerField(null=True, blank=True)
    service_revisions = models.PositiveIntegerField(null=True, blank=True)
    service_location = models.CharField(max_length=120, blank=True, default='')

    # About-the-service copy (rendered on the service detail page). AI-generated
    # or vendor-written. Falls back to description_* when blank in the UI.
    about_en = models.TextField(blank=True, default='')
    about_rw = models.TextField(blank=True, default='')

    @property
    def is_service(self):
        return self.kind == self.KIND_SERVICE

    _PRICE_FIELDS = ('price', 'original_price')

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        # Remember the prices as loaded, so save() can tell a real price
        # change from a save that only touched stock or the description.
        instance._loaded_prices = tuple(getattr(instance, f, None) for f in cls._PRICE_FIELDS)
        return instance

    def save(self, *args, **kwargs):
        from django.utils import timezone
        current = tuple(getattr(self, f, None) for f in self._PRICE_FIELDS)
        loaded = getattr(self, '_loaded_prices', None)
        changed = loaded is None or tuple(map(_price_key, loaded)) != tuple(map(_price_key, current))
        if changed or self.price_confirmed_at is None:
            self.price_confirmed_at = timezone.now()
            update_fields = kwargs.get('update_fields')
            if update_fields is not None and 'price_confirmed_at' not in update_fields:
                kwargs['update_fields'] = list(update_fields) + ['price_confirmed_at']
        super().save(*args, **kwargs)
        self._loaded_prices = current

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['is_active', 'created_at'], name='product_active_created_idx'),
            models.Index(fields=['vendor', 'is_active'], name='product_vendor_active_idx'),
            models.Index(fields=['category', 'is_active'], name='product_category_active_idx'),
        ]

    def __str__(self):
        return self.name_en

class ProductComment(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='comments')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='product_comments',
    )
    author_name = models.CharField(max_length=100)
    content = models.TextField()
    parent = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='replies',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f"Comment by {self.author_name} on {self.product.name_en}"

class ProductImage(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(upload_to='products/')
    is_main = models.BooleanField(default=False)
    # Per-image upload timestamp. Used by config.image_utils.safe_image_url to
    # decide whether the file lives on Cloudinary (pre-cutoff) or R2 (post-
    # cutoff) — the parent Product.created_at is unreliable because admins
    # re-upload images on legacy products long after the storage migration.
    # Null on rows that predate this column; serializers fall back to the
    # product's created_at in that case.
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)

    def __str__(self):
        return f"Image for {self.product.name_en}"


class Review(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='reviews')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reviews')
    rating = models.PositiveSmallIntegerField()  # 1–5
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        unique_together = [('product', 'user')]

    def __str__(self):
        return f'Review by {self.user_id} on product {self.product_id} ({self.rating}★)'


class VendorReview(models.Model):
    """A customer's review of a *shop* (the VendorProfile), as opposed to the
    product-scoped `Review` above. One review per user per shop. Powers the
    "review this store" UI in the mobile app and web storefront.
    """
    vendor = models.ForeignKey(
        'users.VendorProfile', on_delete=models.CASCADE, related_name='shop_reviews')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='vendor_reviews')
    rating = models.PositiveSmallIntegerField()  # 1–5
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        unique_together = [('vendor', 'user')]

    def __str__(self):
        return f'ShopReview by {self.user_id} on vendor {self.vendor_id} ({self.rating}★)'


# ─────────────────────────────────────────────────────────────────────────────
#  Structured product/service detail rows
# ─────────────────────────────────────────────────────────────────────────────
# Everything below is one row per item, FK back to Product. Replace metadata
# JSON. Editor sends arrays, serializer wipes-and-recreates on update so the
# UI's "remove a row" gesture maps cleanly to a DELETE.


class ProductVariant(models.Model):
    """Selectable variant for a physical product (colour swatch, storage tier,
    size, etc.). Informational only — does not affect price or stock yet.
    The detail page renders these as the colour-dot row and the storage/size
    chips above the quantity picker.
    """
    KIND_COLOR = 'COLOR'
    KIND_STORAGE = 'STORAGE'
    KIND_SIZE = 'SIZE'
    KIND_CHOICES = [
        (KIND_COLOR, 'Color'),
        (KIND_STORAGE, 'Storage'),
        (KIND_SIZE, 'Size'),
    ]

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='variants')
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    label = models.CharField(max_length=40)
    # COLOR rows use this for the swatch hex (#000000). STORAGE/SIZE rows leave it blank.
    value = models.CharField(max_length=40, blank=True, default='')
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['kind', 'order', 'id']

    def __str__(self):
        return f'{self.kind}: {self.label}'


class ProductSpec(models.Model):
    """Specifications row — physical products only (e.g. RAM=8GB)."""
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='specs')
    label = models.CharField(max_length=60)
    value = models.CharField(max_length=120)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return f'{self.label}: {self.value}'


class ProductHighlight(models.Model):
    """Marketing highlight — physical products only (e.g. "100% Original")."""
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='highlights')
    text = models.CharField(max_length=80)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return self.text


class ProductLanguage(models.Model):
    """Language a service is offered in (e.g. "English"). Service only."""
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='languages')
    name = models.CharField(max_length=50)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return self.name


class ServicePackage(models.Model):
    """Service pricing tier (Basic / Standard / Premium)."""
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='packages')
    name = models.CharField(max_length=20)
    price = models.PositiveIntegerField()
    delivery_days = models.PositiveIntegerField(null=True, blank=True)
    revisions = models.PositiveIntegerField(null=True, blank=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return f'{self.name} ({self.price} RWF)'


class ServicePackageFeature(models.Model):
    """Bullet-point feature inside a service package."""
    package = models.ForeignKey(ServicePackage, on_delete=models.CASCADE, related_name='features')
    text = models.CharField(max_length=80)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return self.text


class ServiceFaq(models.Model):
    """Bilingual FAQ row attached to a service."""
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='faqs')
    q_en = models.CharField(max_length=200, blank=True, default='')
    a_en = models.TextField(blank=True, default='')
    q_rw = models.CharField(max_length=200, blank=True, default='')
    a_rw = models.TextField(blank=True, default='')
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return (self.q_en or self.q_rw or 'FAQ')[:50]


class ServicePortfolioItem(models.Model):
    """Past-work showcase entry on a service (URL-based image gallery)."""
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='portfolio')
    image_url = models.URLField(max_length=500)
    title = models.CharField(max_length=120, blank=True, default='')
    subtitle = models.CharField(max_length=200, blank=True, default='')
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return self.title or self.image_url[:50]
