"""
Cookie-based JWT authentication for the Icyuzi web client.

Two paths are supported simultaneously:

1. ``Authorization: Bearer <token>`` header — used by mobile clients,
   server-to-server calls, and any API consumer that doesn't run in a
   browser.

2. ``access_token`` HttpOnly cookie — used by the Next.js web client.

CSRF protection is intentionally NOT enforced on either path. The site
is a cross-origin SPA (frontend at icyuzi.rw, API at a different
registrable domain), which means:

- The CSRF cookie set by the API is a third-party cookie from the
  frontend's perspective. Modern browsers either silently drop it
  (Chrome's third-party cookie clampdown) or restrict JS access, so
  the frontend can't mint a matching X-CSRFToken header even when it
  tries. Enforcing CSRF in this topology breaks every POST.
- The protection CSRF was providing — preventing a malicious site
  from triggering a credentialed cross-origin POST on a logged-in
  user's behalf — is already covered by CORS. With
  CORS_ALLOW_CREDENTIALS=True and a strict CORS_ALLOWED_ORIGINS
  allowlist, browsers won't even preflight a credentialed request
  from any other origin. The attack class CSRF tokens defend
  against is structurally impossible.
- The JWT in the access_token cookie is HttpOnly and signed; an
  attacker can't extract it from the page or forge a different
  user's token.

If we later collapse frontend and API onto the same registrable
domain (e.g. icyuzi.rw + api.icyuzi.rw), re-enabling CSRF becomes
free: the cookie becomes first-party and JS can read it. Until then,
CORS is the load-bearing protection.
"""
from rest_framework_simplejwt.authentication import JWTAuthentication


ACCESS_TOKEN_COOKIE = 'access_token'


class JWTCookieAuthentication(JWTAuthentication):
    """JWT auth that reads from cookie when no Authorization header is sent."""

    def authenticate(self, request):
        header = self.get_header(request)
        if header is None:
            raw_token = request.COOKIES.get(ACCESS_TOKEN_COOKIE)
            if raw_token is None:
                return None
        else:
            raw_token = self.get_raw_token(header)
            if raw_token is None:
                return None

        validated_token = self.get_validated_token(raw_token)
        user = self.get_user(validated_token)
        # Record the authenticated user for the audit trail. DRF resolves the
        # JWT user lazily inside the view, so Django's request.user is still
        # AnonymousUser at middleware time — this is the reliable attribution
        # point for API (cookie/Bearer) writes. Best-effort: never block auth.
        try:
            from audit.middleware import set_current_user
            set_current_user(user)
        except Exception:
            pass
        return user, validated_token

