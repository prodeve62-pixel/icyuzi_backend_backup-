from rest_framework import permissions
from users.models import VendorProfile


class IsDriverRole(permissions.BasePermission):
    """Passes for users with role=DRIVER who have an active DeliveryDriver profile."""
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return (
            getattr(user, 'role', '') == 'DRIVER' or user.is_superuser
        ) and hasattr(user, 'delivery_driver') and user.delivery_driver.is_active


class IsVendor(permissions.BasePermission):
    """
    Allows access only to vendors
    """
    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            hasattr(request.user, 'vendor_profile') and
            request.user.vendor_profile.is_approved
        )


class IsVIPStandardOrHigher(permissions.BasePermission):
    """
    Allows access only to VIP Standard (VIP 2) and VIP Premium (VIP 3) vendors
    """
    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        
        if not hasattr(request.user, 'vendor_profile'):
            return False
        
        vendor = request.user.vendor_profile
        
        # Check active subscription
        active_subscription = vendor.subscriptions.filter(
            status='APPROVED',
            is_active=True
        ).first()
        
        if not active_subscription:
            return False
        
        # Check package tier
        allowed_packages = ['STANDARD', 'PREMIUM']
        return active_subscription.package in allowed_packages


class IsVIPPremium(permissions.BasePermission):
    """
    Allows access only to VIP Premium (VIP 3) vendors
    """
    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        
        if not hasattr(request.user, 'vendor_profile'):
            return False
        
        vendor = request.user.vendor_profile
        
        # Check active subscription
        active_subscription = vendor.subscriptions.filter(
            status='APPROVED',
            is_active=True
        ).first()
        
        if not active_subscription:
            return False
        
        # Check package tier
        return active_subscription.package == 'PREMIUM'


class IsDeliveryDriver(permissions.BasePermission):
    """
    Allows access only to delivery drivers
    """
    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            hasattr(request.user, 'delivery_driver') and
            request.user.delivery_driver.is_active
        )


def get_vip_tier(user):
    """
    Helper function to get the VIP tier of a vendor
    Returns: 'BASIC', 'STANDARD', 'PREMIUM', or None
    """
    if not hasattr(user, 'vendor_profile'):
        return None
    
    vendor = user.vendor_profile
    active_subscription = vendor.subscriptions.filter(
        status='APPROVED',
        is_active=True
    ).first()
    
    if not active_subscription:
        return None
    
    return active_subscription.package


def get_search_radius(vip_tier):
    """
    Get search radius based on VIP tier
    Returns radius in kilometers
    """
    radius_map = {
        'BASIC': 2,        # Very limited
        'STANDARD': 5,     # Limited to nearby areas
        'PREMIUM': 15,     # City-wide coverage in Kigali
    }
    return radius_map.get(vip_tier, 2)
