from django.db import models
from django.conf import settings


class AppDownloadRecord(models.Model):
    """
    One row per app download event.
    user is null for unauthenticated (anonymous) downloads.
    """
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='app_downloads',
    )
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']

    def __str__(self):
        who = self.user.email if self.user else 'Anonymous'
        return f'Download by {who} at {self.timestamp}'
