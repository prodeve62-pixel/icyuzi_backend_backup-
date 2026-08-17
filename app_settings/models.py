from django.conf import settings
from django.db import models
from django.utils import timezone


class PlatformSettings(models.Model):
    """
    Singleton model — only one row should ever exist (pk=1).
    Stores platform-wide settings like the Android APK download URL and the
    maintenance-notice switch.
    """
    android_apk_url = models.URLField(
        blank=True,
        null=True,
        default=None,
        help_text='Google Drive (or other) link to the latest Android APK.',
    )
    app_version = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        default=None,
        help_text='Human-readable version string, e.g. "1.0.3".',
    )
    # ── Maintenance notice ────────────────────────────────────────────────
    # The frontend middleware reads this flag on every (cached) request and
    # sends visitors to /maintenance while it is True. Admins flip it from
    # the dashboard — no redeploy, no env var change.
    maintenance_mode = models.BooleanField(
        default=False,
        help_text='When on, visitors see the /maintenance notice instead of the site.',
    )
    maintenance_started_at = models.DateTimeField(
        blank=True,
        null=True,
        default=None,
        help_text='When maintenance mode was last switched on.',
    )
    maintenance_updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        blank=True,
        null=True,
        default=None,
        on_delete=models.SET_NULL,
        related_name='+',
        help_text='Last admin who flipped the maintenance switch.',
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Platform Settings'
        verbose_name_plural = 'Platform Settings'

    def __str__(self):
        return f'PlatformSettings (v{self.app_version or "—"})'

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def set_maintenance(self, enabled, user=None):
        """
        Flip the maintenance switch, stamping who did it and when it started.

        `maintenance_started_at` is only refreshed when the notice goes from
        off to on, so re-saving while it is already on doesn't restart the
        clock the dashboard shows.
        """
        enabled = bool(enabled)
        if enabled and not self.maintenance_mode:
            self.maintenance_started_at = timezone.now()
        elif not enabled:
            self.maintenance_started_at = None

        self.maintenance_mode = enabled
        self.maintenance_updated_by = user if (user and user.is_authenticated) else None
        self.save(update_fields=[
            'maintenance_mode',
            'maintenance_started_at',
            'maintenance_updated_by',
            'updated_at',
        ])
        return self
