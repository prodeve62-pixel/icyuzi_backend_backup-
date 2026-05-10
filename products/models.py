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

class Product(models.Model):
    # Discriminator for physical-product vs service listings. Existing rows
    # default to PHYSICAL on migration so the 800 legacy products keep their
    # current behaviour. The detail page, listings, and vendor forms branch
    # on this value to render the right experience.
    KIND_PHYSICAL = 'PHYSICAL'
    KIND_SERVICE  = 'SERVICE'
    KIND_CHOICES = [
        (KIND_PHYSICAL, 'Physical Product'),
        (KIND_SERVICE,  'Service'),
    ]

    vendor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='products')
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, related_name='products')
    kind = models.CharField(max_length=16, choices=KIND_CHOICES, default=KIND_PHYSICAL)
    name_en = models.CharField(max_length=255, default='')
    name_rw = models.CharField(max_length=255, default='')
    description_en = models.TextField(default='')
    description_rw = models.TextField(default='')
    price = models.DecimalField(max_digits=10, decimal_places=2)
    original_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    stock = models.PositiveIntegerField(default=0)
    # image field removed in favor of ProductImage model
    is_active = models.BooleanField(default=True)
    view_count = models.PositiveIntegerField(default=0)
    like_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # ── Service-only fields (NULL for physical products) ─────────────────
    # Wired up in Phase 1 so the API/admin can already accept them; the
    # service detail page and vendor service-create flow consume them in
    # later phases. Physical products ignore everything below.
    delivery_days = models.PositiveIntegerField(null=True, blank=True)
    revisions     = models.PositiveIntegerField(null=True, blank=True)
    requires_quote = models.BooleanField(default=False)

    # JSON shapes (validated lightly in the serializer):
    #   packages = [
    #     {"name": "Basic", "price": 15000, "delivery_days": 2,
    #      "revisions": 1, "features": ["Logo concept", "JPG & PNG"]},
    #     ...
    #   ]
    #   faqs = [{"question_en": "...", "answer_en": "...",
    #            "question_rw": "...", "answer_rw": "..."}, ...]
    #   service_features = ["100% Original Concepts", "Source Files", ...]
    #   portfolio_media  = [{"url": "...", "label": "...", "type": "image|video"}, ...]
    packages         = models.JSONField(null=True, blank=True)
    faqs             = models.JSONField(null=True, blank=True)
    service_features = models.JSONField(null=True, blank=True)
    portfolio_media  = models.JSONField(null=True, blank=True)

    # 768-dim semantic embedding (Gemini text-embedding-004) used by the AI
    # assistant's hybrid search. Backfilled by `manage.py embed_products`
    # in nightly cron — NULL just means "not yet embedded" and the search
    # falls back to FULLTEXT-only ranking for that row.
    embedding = models.JSONField(null=True, blank=True)
    embedding_updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            # Covers main public listing: WHERE is_active=TRUE ORDER BY created_at DESC
            models.Index(fields=['is_active', 'created_at'], name='product_active_created_idx'),
            # Covers vendor dashboard: WHERE vendor_id=X AND is_active=TRUE
            models.Index(fields=['vendor', 'is_active'], name='product_vendor_active_idx'),
            # Covers category filter: WHERE category_id=X AND is_active=TRUE
            models.Index(fields=['category', 'is_active'], name='product_category_active_idx'),
            # Covers ?kind= filtering on listing pages
            models.Index(fields=['kind', 'is_active'], name='product_kind_active_idx'),
        ]

    def __str__(self):
        return self.name_en

    @property
    def is_service(self):
        return self.kind == self.KIND_SERVICE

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
