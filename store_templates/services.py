"""Template resolution and assignment — the only place that decides which
design a shop's website renders with, and which designs a vendor may pick."""

from django.core.exceptions import ObjectDoesNotExist
from django.utils import timezone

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


# ── Who may pick which design ───────────────────────────────────────────────
#
# Previewing is free for everyone (the frontend renders any design with the
# shop's own data, no API call). *Applying* one is a plan feature:
#   standard design (the default)  → every shop, always
#   other designs                  → any paid plan (Basic / VIP / Enterprise)
#   premium designs (is_premium)   → VIP or Enterprise
# A free trial is not a paid plan. Admins assigning a design are not checked.

PAID_PACKAGES = {'STANDARD', 'PREMIUM', 'BUSINESS', 'BASIC'}
PREMIUM_PACKAGES = {'PREMIUM', 'BUSINESS'}
PLAN_LABELS = {'STANDARD': 'Basic', 'PREMIUM': 'VIP', 'BUSINESS': 'Enterprise',
               'FREE_TRIAL': 'Free trial', 'BASIC': 'Basic (legacy)'}


def current_package(shop):
    """The package of the shop's running subscription, or None (expired,
    never subscribed, or only the automatic first-day trial)."""
    today = timezone.now().date()
    if not (shop.is_approved and shop.subscription_expiry and shop.subscription_expiry >= today):
        return None
    latest = shop.subscriptions.filter(status='APPROVED').order_by('-created_at').first()
    return latest.package if latest else None


def template_access(shop):
    package = current_package(shop)
    return {
        'plan': package,
        'plan_label': PLAN_LABELS.get(package, package) if package else None,
        'subscription_expiry': shop.subscription_expiry.isoformat() if shop.subscription_expiry else None,
        'can_change': package in PAID_PACKAGES,
        'can_use_premium': package in PREMIUM_PACKAGES,
    }


def is_free_template(template):
    return template.slug == LEGACY_SLUG or template.is_default


def template_blocker(shop, template, access=None):
    """None if the vendor may apply `template`, else the reason code:
    'subscription_required' or 'premium_required'."""
    if is_free_template(template) or template.slug == effective_template_slug(shop):
        return None   # the free design, or re-saving the one already live
    access = access or template_access(shop)
    if template.is_premium:
        return None if access['can_use_premium'] else 'premium_required'
    return None if access['can_change'] else 'subscription_required'
