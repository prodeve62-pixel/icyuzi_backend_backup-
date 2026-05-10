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
    vendor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='products')
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, related_name='products')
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

    # 768-dim semantic embedding (Gemini text-embedding-004) used by the AI
    # assistant's hybrid search. Backfilled by `manage.py embed_products`
    # in nightly cron — NULL just means "not yet embedded" and the search
    # falls back to FULLTEXT-only ranking for that row.
    embedding = models.JSONField(null=True, blank=True)
    embedding_updated_at = models.DateTimeField(null=True, blank=True)

    # Single-column home for all structured product/service data that
    # doesn't deserve its own column. NULL on legacy rows — every reader
    # treats missing/None as an empty dict.
    #
    # Shape (all keys optional):
    #   {
    #     "kind": "PHYSICAL" | "SERVICE",           # default PHYSICAL
    #     "specs":     [{"label": "...", "value": "..."}, ...],
    #     "highlights": ["Fast charging", "Original", ...],
    #     "service": {
    #       "delivery_days": 4,
    #       "revisions": 3,
    #       "location": "Kigali, Rwanda",
    #       "languages": ["English", "Kinyarwanda"],
    #       "experience_years": 3,
    #       "completed_orders": 230,
    #       "packages": [
    #         {"name": "Basic", "price": 15000, "delivery_days": 2,
    #          "revisions": 1, "features": ["..."]}, ...
    #       ],
    #       "portfolio": [
    #         {"image": "url", "title": "...", "subtitle": "..."}, ...
    #       ],
    #       "faqs": [
    #         {"q_en": "...", "a_en": "...",
    #          "q_rw": "...", "a_rw": "..."}, ...
    #       ]
    #     }
    #   }
    metadata = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            # Covers main public listing: WHERE is_active=TRUE ORDER BY created_at DESC
            models.Index(fields=['is_active', 'created_at'], name='product_active_created_idx'),
            # Covers vendor dashboard: WHERE vendor_id=X AND is_active=TRUE
            models.Index(fields=['vendor', 'is_active'], name='product_vendor_active_idx'),
            # Covers category filter: WHERE category_id=X AND is_active=TRUE
            models.Index(fields=['category', 'is_active'], name='product_category_active_idx'),
        ]

    def __str__(self):
        return self.name_en

    @property
    def kind(self):
        """'PHYSICAL' or 'SERVICE' — defaults to PHYSICAL on legacy rows."""
        meta = self.metadata or {}
        k = (meta.get('kind') or 'PHYSICAL').upper()
        return 'SERVICE' if k == 'SERVICE' else 'PHYSICAL'

    @property
    def is_service(self):
        return self.kind == 'SERVICE'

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
