from django.db import models


class PlatformSettings(models.Model):
    """
    Singleton model — only one row should ever exist (pk=1).
    Stores platform-wide settings like the Android APK download URL.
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
