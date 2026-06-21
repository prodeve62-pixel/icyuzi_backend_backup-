from rest_framework import permissions
from django.utils import timezone
from datetime import timedelta
from users.models import VendorProfile


def _is_on_trial(vendor):
    """
    True for brand-new vendors within their 24-hour free trial window.
    Mirrors _public_shop_q() — trial = is_approved=False AND created_at >= now()-24h.
    is_approved=True means the vendor has/had a paid plan and can never re-enter trial.
    """
    if vendor.is_approved or not vendor.created_at:
        return False
    return vendor.created_at >= timezone.now() - timedelta(hours=24)


class IsDriverRole(permissions.BasePermission):
    """Passes for users with role=DRIVER who have an active DeliveryDriver profile."""
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return (
            getattr(user, 'role', '') == 'DRIVER' or user.is_superuser
        ) and hasattr(user, 'delivery_driver') and user.delivery_driver.is_active


class IsDriverUser(permissions.BasePermission):
    """
    Passes for any user with role=DRIVER (or superuser), regardless of whether
    their DeliveryDriver profile exists or is_active.

    Use for list/retrieve and self-management endpoints (PATCH /drivers/me/) so
    that newly-registered or temporarily-deactivated drivers are never locked out
    of their own dashboard.  For write actions that require an active driver
    profile (accept/pickup/complete) keep using IsDriverRole instead.
    """
    def has_permission(self, request, view):
        user = request.user
        return bool(
            user and user.is_authenticated
            and (getattr(user, 'role', '').upper() == 'DRIVER' or user.is_superuser)
        )


class IsVendorOrDriverOrAdmin(permissions.BasePermission):
    """
    Gate for the DeliveryViewSet list/retrieve actions — passes for any caller
    that has a legitimate role in the delivery system:
      - approved vendors (and trial vendors)
      - active drivers (role=DRIVER with a linked DeliveryDriver profile)
      - admins / superusers
    get_queryset() then scopes the returned rows to that caller's role so
    each party only ever sees their own records.
    """
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.is_superuser or getattr(user, 'role', '').upper() == 'ADMIN':
            return True
        if hasattr(user, 'vendor_profile'):
            vp = user.vendor_profile
            return vp.is_approved or _is_on_trial(vp)
        if getattr(user, 'role', '') == 'DRIVER':
            return hasattr(user, 'delivery_driver') and user.delivery_driver.is_active
        return False


class IsVendor(permissions.BasePermission):
    """Allows access to approved vendors AND vendors currently on their free trial."""
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if not hasattr(user, 'vendor_profile'):
            return False
        vp = user.vendor_profile
        return vp.is_approved or _is_on_trial(vp)


class IsVIPStandardOrHigher(permissions.BasePermission):
    """
    Allows access to VIP Standard/Premium/Enterprise vendors AND trial vendors.
    Trial vendors get full access to encourage upgrade.
    """
    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if not hasattr(request.user, 'vendor_profile'):
            return False
        vendor = request.user.vendor_profile
        if _is_on_trial(vendor):
            return True
        active_subscription = vendor.subscriptions.filter(
            status='APPROVED',
            is_active=True
        ).first()
        if not active_subscription:
            return False
        return active_subscription.package in ('STANDARD', 'PREMIUM', 'BUSINESS')


class IsVIPPremium(permissions.BasePermission):
    """
    Allows access to VIP Premium (10k) AND Enterprise (40k) vendors plus
    trial vendors. Enterprise gets everything Premium gets — historically
    this only checked for PREMIUM which silently locked Enterprise out of
    driver-assignment and other premium-only features.
    """
    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if not hasattr(request.user, 'vendor_profile'):
            return False
        vendor = request.user.vendor_profile
        if _is_on_trial(vendor):
            return True
        active_subscription = vendor.subscriptions.filter(
            status='APPROVED',
            is_active=True
        ).first()
        if not active_subscription:
            return False
        return active_subscription.package in ('PREMIUM', 'BUSINESS')


class IsDeliveryDriver(permissions.BasePermission):
    """Allows access only to delivery drivers."""
    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            hasattr(request.user, 'delivery_driver') and
            request.user.delivery_driver.is_active
        )


def get_vip_tier(user):
    """
    Returns the vendor's active subscription package: 'STANDARD' (Basic),
    'PREMIUM' (VIP), 'BUSINESS' (Enterprise), or None. Trial vendors are
    treated as BUSINESS so they get full delivery access while they decide.
    Historical BASIC subscriptions (3,000 RWF tier, retired) are mapped to
    STANDARD for feature-gating since that is the new entry-level tier.
    """
    if not hasattr(user, 'vendor_profile'):
        return None
    vendor = user.vendor_profile
    if _is_on_trial(vendor):
        return 'BUSINESS'
    active_subscription = vendor.subscriptions.filter(
        status='APPROVED',
        is_active=True
    ).first()
    if not active_subscription:
        return None
    pkg = active_subscription.package
    # Legacy 3,000 RWF tier was retired; treat as the new entry-level tier.
    if pkg == 'BASIC':
        return 'STANDARD'
    return pkg


def get_search_radius(vip_tier):
    """Get delivery search radius in km based on VIP tier."""
    radius_map = {
        'STANDARD': 5,     # Basic
        'PREMIUM':  15,    # VIP
        'BUSINESS': 25,    # Enterprise — everything VIP has + wider reach
        'BASIC':    2,     # retired tier; kept for safety
    }
    return radius_map.get(vip_tier, 2)

