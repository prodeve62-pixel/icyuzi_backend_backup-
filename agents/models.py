from django.db import models
from django.conf import settings
from django.utils import timezone


class AgentTerritory(models.Model):
    """
    Daily territory claim for a field agent.
    Each agent submits their working location for the day.
    The unique constraint on (location_name, date) prevents two agents
    from claiming the exact same area on the same day.
    """
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='territory_claims',
    )
    location_name = models.CharField(max_length=255)
    notes = models.TextField(blank=True, default='')
    date = models.DateField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'agent_territories'
        constraints = [
            models.UniqueConstraint(
                fields=['location_name', 'date'],
                name='unique_territory_per_day',
            ),
        ]
        ordering = ['-date', '-created_at']

    def __str__(self):
        return f"{self.agent.username} – {self.location_name} ({self.date})"


class AgentCommission(models.Model):
    """
    Tracks whether an agent's commission for a specific vendor subscription
    has been paid out by the admin.

    One record per (agent, subscription) pair.  Records are created lazily
    the first time an admin views or processes payouts for that agent.
    """
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='commissions',
    )
    vendor = models.ForeignKey(
        'users.VendorProfile',
        on_delete=models.CASCADE,
        related_name='agent_commissions',
    )
    subscription = models.ForeignKey(
        'users.VendorSubscription',
        on_delete=models.CASCADE,
        related_name='agent_commissions',
    )
    # Commission amount in RWF as determined by COMMISSION_MAP at time of record creation
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    is_paid = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'agent_commissions'
        # Each subscription can only have one commission record per agent
        constraints = [
            models.UniqueConstraint(
                fields=['agent', 'subscription'],
                name='unique_commission_per_subscription',
            ),
        ]
        ordering = ['-created_at']

    def __str__(self):
        state = 'PAID' if self.is_paid else 'PENDING'
        return f"{self.agent.username} → {self.vendor.shop_name}: {self.amount} RWF [{state}]"
