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
        return user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'CATALOG_MANAGER'}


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
