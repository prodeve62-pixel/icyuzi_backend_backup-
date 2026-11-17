from django.db import models
from django.conf import settings


class AppDownloadRecord(models.Model):
    """One row per app download event."""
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


class SiteVisit(models.Model):
    """
    One row per tracked page hit.  Intentionally lightweight — no user FK
    so anonymous visits count equally with authenticated ones.
    ip_address and session_key are both optional; store whichever the
    frontend/middleware provides.
    """
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    session_key = models.CharField(max_length=40, blank=True, default='')
    # A random id the browser keeps in localStorage (one per device/browser).
    # "Unique visitors" = distinct visitor_id. Rows written before it existed
    # have '' and each counts as one visitor.
    visitor_id = models.CharField(max_length=64, blank=True, default='', db_index=True)
    # Where the visit landed — host tells the marketplace from a shop website
    # (<handle>.icyuzi.rw).
    host = models.CharField(max_length=100, blank=True, default='')
    path = models.CharField(max_length=255, blank=True, default='')
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['timestamp'], name='sitevisit_timestamp_idx'),
        ]

    def __str__(self):
        return f'Visit from {self.ip_address or self.session_key or "unknown"} at {self.timestamp}'

