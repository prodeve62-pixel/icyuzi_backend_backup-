from django.conf import settings
from django.db import models
from django.utils import timezone


class TeamMember(models.Model):
    """A person on the "Meet Our Team" strip of the public About page.

    This lived as a hardcoded `TEAM` array in the frontend's about/page.js, so
    every joiner, leaver, job-title change or spelling fix was a code edit and a
    deploy. It is data, not code — admins manage it from
    /dashboard/admin/staff with no redeploy.

    Deliberately NOT tied to `User`. Most of the team have no account on the
    marketplace, and the two ideas diverge anyway: a staff account is about
    permissions, this is about who the public sees. Linking them would mean
    inventing dormant accounts just to appear on a web page.

    A photo can arrive either way:
      - `photo`      an upload, stored in R2 like every other image
      - `photo_url`  an absolute URL, for the files already sitting in the
                     media bucket under their original (messy) filenames
    `photo_display` prefers the upload and falls back to the URL, so the
    existing bucket links keep working untouched.
    """

    name = models.CharField(max_length=120)
    role_en = models.CharField(max_length=120, help_text='Job title in English.')
    role_rw = models.CharField(
        max_length=120, blank=True, default='',
        help_text="Job title in Kinyarwanda. Falls back to the English title when blank.",
    )
    photo = models.ImageField(upload_to='team/', blank=True, null=True)
    photo_url = models.URLField(
        max_length=500, blank=True, default='',
        help_text='Used when no photo is uploaded — e.g. a file already in the media bucket.',
    )
    order = models.PositiveIntegerField(
        default=0,
        help_text='Lowest first. The CEO is 0; ties fall back to name.',
    )
    is_active = models.BooleanField(
        default=True,
        help_text='Unticked hides the person from the About page without deleting them.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'name']
        verbose_name = 'Team Member'
        verbose_name_plural = 'Team Members'

    def __str__(self):
        return f'{self.name} — {self.role_en}'

    @property
    def photo_display(self):
        """The URL the About page should render, or '' when there is none.

        An uploaded file wins over the pasted URL. Touching `.url` on an
        ImageField whose backing file has gone raises, so a missing file
        degrades to the URL rather than 500-ing the whole team endpoint.
        """
        if self.photo:
            try:
                return self.photo.url
            except Exception:
                pass
        return self.photo_url or ''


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
