"""
Role-Based Access Control (RBAC) permission classes for Icyuzi.

Usage
-----
1. As a decorator on function-based views:

    from users.permissions import require_role

    @api_view(['GET'])
    @permission_classes([require_role('ADMIN', 'FINANCE')])
    def payment_report(request): ...

2. On class-based views / ViewSets:

    from users.permissions import IsAdminRole, IsModeratorOrAdmin

    class SomeViewSet(viewsets.ModelViewSet):
        permission_classes = [IsAdminRole]

Role hierarchy
--------------
CUSTOMER  — regular buyer, no elevated access
VENDOR    — shop owner, manages their own products/orders
MODERATOR — can review/approve products, manage listings
SUPPORT   — can read orders and user data, cannot modify roles
FINANCE   — can access payment/subscription reports
ADMIN     — full backend access (all of the above)
superuser — Django superuser, bypasses every role check
"""

from rest_framework.permissions import BasePermission


# ---------------------------------------------------------------------------
# Core factory
# ---------------------------------------------------------------------------

def require_role(*allowed_roles):
    """
    Return a DRF permission class that passes only when the authenticated
    user's role (case-insensitive) is in `allowed_roles`.

    Django superusers always pass regardless of their role field.

    Example:
        @permission_classes([require_role('ADMIN', 'FINANCE')])
        def view(request): ...
    """
    normalised = {r.upper() for r in allowed_roles}

    class RolePermission(BasePermission):
        def has_permission(self, request, view):
            user = request.user
            if not (user and user.is_authenticated):
                return False
            if user.is_superuser:
                return True
            return getattr(user, 'role', '').upper() in normalised

    RolePermission.__name__ = f"RequireRole[{','.join(sorted(normalised))}]"
    RolePermission.__doc__ = f"Allows access only to roles: {', '.join(sorted(normalised))}."
    return RolePermission


# ---------------------------------------------------------------------------
# Convenience classes (ready-to-use, no factory call needed)
# ---------------------------------------------------------------------------

class IsAdminRole(BasePermission):
    """Passes for ADMIN role and Django superusers."""
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return user.is_superuser or getattr(user, 'role', '') == 'ADMIN'


class IsStaffRole(BasePermission):
    """Passes for any elevated role: ADMIN, MODERATOR, SUPPORT, FINANCE."""
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'MODERATOR', 'SUPPORT', 'FINANCE'}


class IsModeratorOrAdmin(BasePermission):
    """Passes for ADMIN or MODERATOR (e.g. content/product approval routes)."""
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'MODERATOR'}


class IsFinanceOrAdmin(BasePermission):
    """Passes for ADMIN or FINANCE (e.g. subscription/payment routes)."""
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'FINANCE'}


class IsSupportOrAdmin(BasePermission):
    """Passes for ADMIN or SUPPORT (e.g. read-only customer/order data)."""
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'SUPPORT'}


class IsCatalogManagerOrAdmin(BasePermission):
    """
    Passes for ADMIN or CATALOG_MANAGER.
    CATALOG_MANAGER has strictly limited access — product endpoints only.
    All other admin endpoints must explicitly exclude this role.
    """
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.is_superuser or user.is_staff:
            return True
        return getattr(user, 'role', '') in {'ADMIN', 'CATALOG_MANAGER'}


# Public alias matching the naming used by frontend RBAC docs.
IsAdminOrCatalogManager = IsCatalogManagerOrAdmin


class IsAgentOrAdmin(BasePermission):
    """
    Passes for ADMIN or AGENT (field agent).
    AGENT access is strictly limited to agent-specific endpoints
    (territory claims, vendor onboarding, agent dashboard).
    """
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'AGENT'}


class IsOwnerOrReadOnly(BasePermission):
    """
    Object-level permission — safe HTTP methods (GET, HEAD, OPTIONS) are always
    allowed; writes (POST, PUT, PATCH, DELETE) are restricted to the object's
    owner and elevated admin roles.

    Owner detection (duck-typed, in priority order):
      obj.vendor_id   — Product (vendor FK → User)
      obj.user_id     — VendorProfile, Notification, …
      obj.customer_id — Order

    Apply by including this class in a view's permission_classes *and* ensuring
    the view calls self.get_object() (which triggers check_object_permissions).
    """
    from rest_framework.permissions import SAFE_METHODS as _SAFE

    _ADMIN_ROLES = frozenset({'ADMIN', 'MODERATOR', 'CATALOG_MANAGER'})

    def has_object_permission(self, request, view, obj):
        if request.method in self._SAFE:
            return True
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.is_superuser or getattr(user, 'role', '') in self._ADMIN_ROLES:
            return True
        # Resolve owner by duck-typing — avoids coupling this class to specific models.
        for attr in ('vendor_id', 'user_id', 'customer_id'):
            owner_pk = getattr(obj, attr, None)
            if owner_pk is not None:
                return owner_pk == user.pk
        return False
