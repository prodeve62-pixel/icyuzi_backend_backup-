from django.conf import settings
from django.db import models


class Notification(models.Model):
    TYPE_CHOICES = (
        ('ORDER_UPDATE',     'Order Update'),
        ('NEW_ORDER_VENDOR', 'New Order (Vendor)'),
        ('PROMO',            'Promotion'),
        ('SYSTEM',           'System'),
    )

    # Null recipient = global broadcast visible to every authenticated user
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications',
        null=True,
        blank=True,
    )
    notification_type = models.CharField(
        max_length=20,
        choices=TYPE_CHOICES,
        default='SYSTEM',
    )
    title = models.CharField(max_length=255)
    message = models.TextField()
    is_read = models.BooleanField(default=False)
    link = models.CharField(max_length=500, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['recipient', 'created_at'], name='notif_recipient_created_idx'),
            models.Index(fields=['recipient', 'is_read'],    name='notif_recipient_read_idx'),
        ]

    def __str__(self):
        target = str(self.recipient) if self.recipient_id else 'BROADCAST'
        return f'[{self.notification_type}] {self.title} → {target}'
