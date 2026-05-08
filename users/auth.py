"""
Cookie-based JWT authentication for the Icyuzi web client.

Two paths are supported simultaneously:

1. ``Authorization: Bearer <token>`` header — used by mobile clients,
   server-to-server calls, and any API consumer that doesn't run in a
   browser. CSRF protection does NOT apply here because Authorization
   headers are not auto-attached by browsers.

2. ``access_token`` HttpOnly cookie — used by the Next.js web client.
   Because cookies ARE auto-attached by browsers, every state-changing
   request through this path must additionally pass Django's CSRF
   check. We enforce it inline so even view classes that don't think
   about CSRF still get the protection.

Phase 1 of the cookie migration. The frontend has not yet been
switched over to cookies, but the backend already handles either
shape so the deploy is non-breaking.
"""
from django.conf import settings
from django.middleware.csrf import CsrfViewMiddleware
from rest_framework import exceptions
from rest_framework_simplejwt.authentication import JWTAuthentication


ACCESS_TOKEN_COOKIE = 'access_token'


class _CSRFCheck(CsrfViewMiddleware):
    """Subclass to expose Django's CSRF reason without raising 403."""

    def _reject(self, request, reason):
        return reason


class JWTCookieAuthentication(JWTAuthentication):
    """JWT auth that reads from cookie when no Authorization header is sent.

    When authentication succeeds via the cookie path, Django's CSRF check
    is enforced — otherwise an attacker could exploit the auto-cookie
    behavior of browsers to issue cross-site requests on behalf of a
    logged-in user.
    """

    def authenticate(self, request):
        header = self.get_header(request)
        if header is None:
            raw_token = request.COOKIES.get(ACCESS_TOKEN_COOKIE)
            if raw_token is None:
                return None
            authenticated_via_cookie = True
        else:
            raw_token = self.get_raw_token(header)
            if raw_token is None:
                return None
            authenticated_via_cookie = False

        validated_token = self.get_validated_token(raw_token)
        user = self.get_user(validated_token)

        if authenticated_via_cookie:
            self._enforce_csrf(request)

        return user, validated_token

    def _enforce_csrf(self, request):
        """Run Django's CSRF middleware against this request.

        Skipped on safe HTTP methods (GET/HEAD/OPTIONS/TRACE) because
        the underlying middleware does the same — but we keep the call
        explicit so the intent is obvious to a future reader.
        """
        if request.method in ('GET', 'HEAD', 'OPTIONS', 'TRACE'):
            return
        check = _CSRFCheck(get_response=lambda r: None)
        check.process_request(request)
        reason = check.process_view(request, callback=None, callback_args=(), callback_kwargs={})
        if reason:
            raise exceptions.PermissionDenied(f'CSRF Failed: {reason}')
