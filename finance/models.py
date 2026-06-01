from django.conf import settings
from django.db import models


class BusinessExpense(models.Model):
    """
    A single outflow of business funds — server bills, marketing spend,
    payroll, ops. The admin Finance dashboard reads from this table to
    show what's been spent this month and where it went.
    """

    class Currency(models.TextChoices):
        USD = 'USD', 'USD'
        RWF = 'RWF', 'RWF'

    class Category(models.TextChoices):
        INFRASTRUCTURE = 'Infrastructure', 'Infrastructure'
        MARKETING      = 'Marketing',      'Marketing'
        PAYROLL        = 'Payroll',        'Payroll'
        OPERATIONS     = 'Operations',     'Operations'

    title         = models.CharField(max_length=200)
    amount        = models.DecimalField(max_digits=14, decimal_places=2)
    currency      = models.CharField(max_length=3, choices=Currency.choices, default=Currency.RWF)
    category      = models.CharField(max_length=20, choices=Category.choices, default=Category.OPERATIONS)
    date_incurred = models.DateField()
    is_recurring  = models.BooleanField(default=False)
    receipt       = models.FileField(upload_to='finance/receipts/', blank=True, null=True)
    notes         = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='logged_expenses',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-date_incurred', '-created_at')
        indexes = [
            models.Index(fields=('date_incurred',)),
            models.Index(fields=('category', 'date_incurred')),
        ]

    def __str__(self):
        return f'{self.date_incurred} — {self.title} ({self.amount} {self.currency})'
