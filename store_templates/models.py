"""
Store website templates.

A shop's *website* (https://<handle>.icyuzi.rw) can be drawn with one of
several designs. The designs themselves live in the frontend
(`src/components/shop-templates/<slug>/`); this app only stores which designs
exist, which are switched on, which one new shops start with, and which one
each shop uses.

Nothing here touches the marketplace shop page (/@handle), which always keeps
the existing design, or the shop/product data, which every template reads
through the same storefront API.

`default` is the existing storefront design. It is the fallback for every
shop that has no assignment, and for any shop whose template has been
switched off, so it can never be disabled itself.
"""

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models, transaction

LEGACY_SLUG = 'default'

# Slugs share URL space with admin routes (/admin/store-templates/shops/).
RESERVED_SLUGS = {'shops'}

slug_validator = RegexValidator(
    r'^[a-z0-9]+(?:-[a-z0-9]+)*$',
    'Use lowercase letters, numbers and single hyphens, e.g. "modern-minimal".',
)


class StoreTemplate(models.Model):
    """One website design. Its `slug` must match a frontend registry key."""

    slug = models.CharField(max_length=64, unique=True, validators=[slug_validator])
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    best_for = models.CharField(
        max_length=200, blank=True,
        help_text='Short list of business types it suits, shown to vendors.')
    preview_image = models.URLField(
        blank=True,
        help_text='Optional screenshot. Without one the dashboard draws the '
                  "template's built-in thumbnail.")
    is_active = models.BooleanField(
        default=True,
        help_text='Vendors can only choose active templates. Shops already on a '
                  'disabled template fall back to the default design.')
    is_default = models.BooleanField(
        default=False,
        help_text='The template new shops start with. Exactly one at a time.')
    is_premium = models.BooleanField(
        default=False,
        help_text='Premium designs need a VIP or Enterprise plan. Other designs '
                  'need any paid plan; the standard design is free for everyone.')
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['sort_order', 'name']
        verbose_name = 'Store template'

    def __str__(self):
        return f'{self.name} ({self.slug})'

    @property
    def is_legacy(self):
        return self.slug == LEGACY_SLUG

    def save(self, *args, **kwargs):
        # The existing design is the safety net: it is never switched off.
        if self.is_legacy:
            self.is_active = True
        with transaction.atomic():
            if self.is_default:
                StoreTemplate.objects.exclude(pk=self.pk).filter(is_default=True) \
                    .update(is_default=False)
            super().save(*args, **kwargs)


class ShopTemplateAssignment(models.Model):
    """Which template a shop's website uses.

    A separate table rather than a column on VendorProfile, so the template
    system adds no migration to the shop model. No row = the default design.
    """

    shop = models.OneToOneField(
        'users.VendorProfile', on_delete=models.CASCADE,
        related_name='template_assignment')
    template = models.ForeignKey(
        StoreTemplate, on_delete=models.PROTECT, related_name='assignments')
    is_locked = models.BooleanField(
        default=False,
        help_text='Set by an admin: the vendor cannot change the template '
                  'until an admin unlocks it.')
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Shop template assignment'

    def __str__(self):
        lock = ' (locked)' if self.is_locked else ''
        return f'{self.shop} → {self.template.slug}{lock}'
