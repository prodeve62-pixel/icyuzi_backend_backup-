from django.db import models
from django.conf import settings
from django.core.validators import MinValueValidator


class ShareSystemConfig(models.Model):
    """
    Singleton configuration for the Icyuzi share system.
    The live share price = base_price + (active_subscriptions * subscription_multiplier).
    Only one row ever exists (pk=1); use ShareSystemConfig.get() everywhere.
    """
    base_price = models.DecimalField(
        max_digits=10, decimal_places=2, default=300,
        help_text='Starting share price in RWF before subscription multiplier',
    )
    subscription_multiplier = models.DecimalField(
        max_digits=6, decimal_places=2, default=5,
        help_text='RWF added to the price per active vendor subscription',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Share System Config'
        verbose_name_plural = 'Share System Config'

    def save(self, *args, **kwargs):
        # Enforce singleton: always stored at pk=1
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return f'Share Config — base={self.base_price} RWF, multiplier={self.subscription_multiplier} RWF/sub'


class ShareTransaction(models.Model):
    """
    Records every share purchase request.
    Created as PENDING when a user submits a buy request.
    Admin approves → shares are credited to the user's SharePortfolio.
    """
    STATUS_PENDING = 'PENDING'
    STATUS_APPROVED = 'APPROVED'
    STATUS_REJECTED = 'REJECTED'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_REJECTED, 'Rejected'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='share_transactions',
    )
    shares_amount = models.PositiveIntegerField(
        validators=[MinValueValidator(10)],
        help_text='Number of shares purchased (minimum 10)',
    )
    # Snapshot of price at the moment of purchase so ROI is always accurate
    price_per_share_at_time = models.DecimalField(max_digits=10, decimal_places=2)
    total_cost = models.DecimalField(max_digits=14, decimal_places=2)
    payment_reference = models.CharField(
        max_length=100, blank=True,
        help_text='MoMo transaction ID or other payment proof reference',
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    notes = models.TextField(blank=True, help_text='Admin notes on approval or rejection')
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='approved_share_transactions',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return (
            f'{self.user.username} – {self.shares_amount} shares '
            f'@ {self.price_per_share_at_time} RWF [{self.status}]'
        )


class SharePortfolio(models.Model):
    """
    Running equity position per user.
    Updated atomically inside a transaction whenever a ShareTransaction is approved.
    Never written directly by users — only by the admin approval action.
    """
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='share_portfolio',
    )
    total_shares = models.PositiveIntegerField(default=0)
    total_invested = models.DecimalField(
        max_digits=14, decimal_places=2, default=0,
        help_text='Cumulative RWF spent on approved transactions',
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.user.username}: {self.total_shares} shares ({self.total_invested} RWF invested)'
