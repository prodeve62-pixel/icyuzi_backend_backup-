from django.db import models
from django.conf import settings


class Report(models.Model):
    REASON_CHOICES = (
        ('SPAM', 'Spam or misleading'),
        ('COUNTERFEIT', 'Counterfeit or fake product'),
        ('INAPPROPRIATE', 'Inappropriate content'),
        ('FRAUD', 'Fraud or scam'),
        ('WRONG_PRICE', 'Wrong price / bait-and-switch'),
        ('POOR_QUALITY', 'Poor product quality'),
        ('OTHER', 'Other'),
    )

    STATUS_CHOICES = (
        ('PENDING', 'Pending'),
        ('REVIEWED', 'Reviewed'),
        ('RESOLVED', 'Resolved'),
        ('DISMISSED', 'Dismissed'),
    )

    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='reports_submitted',
    )
    # Nullable FKs: a report targets either a shop or a product (or both)
    shop = models.ForeignKey(
        'users.VendorProfile',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='reports',
    )
    product = models.ForeignKey(
        'products.Product',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='reports',
    )
    reason = models.CharField(max_length=20, choices=REASON_CHOICES)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='PENDING')
    admin_note = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reports_reviewed',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'created_at'], name='report_status_idx'),
        ]

    def __str__(self):
        target = f'shop#{self.shop_id}' if self.shop_id else f'product#{self.product_id}'
        return f'Report #{self.id} by {self.reporter_id} → {target} ({self.reason})'
