"""Template resolution and assignment — the only place that decides which
design a shop's website renders with."""

from django.core.exceptions import ObjectDoesNotExist

from .models import LEGACY_SLUG, ShopTemplateAssignment, StoreTemplate


def get_assignment(shop):
    try:
        return shop.template_assignment
    except ObjectDoesNotExist:
        return None


def effective_template_slug(shop):
    """The design the shop's website should render with right now.

    No assignment, or an assigned template an admin has since disabled →
    the existing design. The frontend applies the same fallback for any slug
    it has no component for, so a template can be added to the database
    before or after its code ships without breaking a shop.
    """
    assignment = get_assignment(shop)
    if assignment is None:
        return LEGACY_SLUG
    template = assignment.template
    return template.slug if template.is_active else LEGACY_SLUG


def default_template():
    """The active template new shops start with, or None."""
    return StoreTemplate.objects.filter(is_default=True, is_active=True).first()


def assign_template(shop, template, *, by=None, locked=None):
    """Create or update the shop's assignment. `locked=None` leaves the lock as is."""
    assignment = get_assignment(shop)
    if assignment is None:
        assignment = ShopTemplateAssignment(shop=shop, template=template)
    assignment.template = template
    if locked is not None:
        assignment.is_locked = bool(locked)
    if by is not None and getattr(by, 'is_authenticated', False):
        assignment.assigned_by = by
    assignment.save()
    shop.template_assignment = assignment
    return assignment


def set_lock(shop, locked, *, by=None):
    """Lock or unlock a shop's template. Locking a shop that never chose a
    template pins it to the design it is showing now."""
    assignment = get_assignment(shop)
    if assignment is None:
        template = StoreTemplate.objects.filter(slug=effective_template_slug(shop)).first()
        if template is None:
            return None
        return assign_template(shop, template, by=by, locked=locked)
    assignment.is_locked = bool(locked)
    if by is not None and getattr(by, 'is_authenticated', False):
        assignment.assigned_by = by
    assignment.save(update_fields=['is_locked', 'assigned_by', 'updated_at'])
    return assignment
