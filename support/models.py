from django.db import models
from django.conf import settings


class SupportTicket(models.Model):
    CATEGORY_CHOICES = (
        ('ORDER', 'Order issue'),
        ('PAYMENT', 'Payment'),
        ('ACCOUNT', 'Account'),
        ('VENDOR', 'Vendor / Shop'),
        ('DELIVERY', 'Delivery'),
        ('OTHER', 'Other'),
    )

    PRIORITY_CHOICES = (
        ('LOW', 'Low'),
        ('MEDIUM', 'Medium'),
        ('HIGH', 'High'),
    )

    STATUS_CHOICES = (
        ('OPEN', 'Open'),
        ('IN_PROGRESS', 'In progress'),
        ('RESOLVED', 'Resolved'),
        ('CLOSED', 'Closed'),
    )

    # Author. Nullable so guests can file a ticket using `guest_email`.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='support_tickets',
    )
    # Guest fallback fields — only populated when `user` is null.
    guest_name = models.CharField(max_length=120, blank=True, default='')
    guest_email = models.EmailField(blank=True, default='')

    subject = models.CharField(max_length=180)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='OTHER')
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES, default='MEDIUM')
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='OPEN', db_index=True)

    # Staff member handling the ticket (admin or SUPPORT role).
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='assigned_tickets',
    )

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    # When the first staff reply hit — used to derive avg response time.
    first_response_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', '-created_at'], name='ticket_status_created_idx'),
        ]

    def __str__(self):
        return f"#{self.pk} {self.subject} ({self.status})"


class SupportTicketMessage(models.Model):
    ticket = models.ForeignKey(SupportTicket, on_delete=models.CASCADE, related_name='messages')
    # Sender; nullable so guest replies (via email reply-in, future) can be stored.
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='support_messages',
    )
    # Marks who wrote it without leaking sender identity to the customer.
    # 'CUSTOMER' = ticket author, 'STAFF' = admin/support agent.
    sender_role = models.CharField(
        max_length=10,
        choices=(('CUSTOMER', 'Customer'), ('STAFF', 'Staff')),
    )
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f"msg #{self.pk} on ticket #{self.ticket_id}"


class SupportTicketRating(models.Model):
    """Customer satisfaction rating, captured once after a ticket is CLOSED."""
    ticket = models.OneToOneField(SupportTicket, on_delete=models.CASCADE, related_name='rating')
    score = models.PositiveSmallIntegerField()  # 1..5
    comment = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"rating {self.score}/5 on ticket #{self.ticket_id}"
