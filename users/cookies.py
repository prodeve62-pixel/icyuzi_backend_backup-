"""
Helpers for setting and clearing the access/refresh JWT cookies.

The cookies share three properties everywhere:
- HttpOnly        → JavaScript can't read them, neutralising XSS token theft.
- SameSite=Lax    → blocks CSRF on top-level cross-site requests but still
                    allows the user to navigate to the site from links.
- Secure (in prod)→ only sent over HTTPS.

The Domain attribute is read from JWT_COOKIE_DOMAIN. Production sets
this to '.icyuzi.rw' so cookies set by api.icyuzi.rw are also sent on
requests to www.icyuzi.rw. Local dev leaves it unset so the browser
defaults to localhost.
"""
from django.conf import settings


ACCESS_TOKEN_COOKIE = 'access_token'
REFRESH_TOKEN_COOKIE = 'refresh_token'


def _cookie_kwargs():
    """Return shared cookie attributes derived from settings."""
    return {
        'domain': getattr(settings, 'JWT_COOKIE_DOMAIN', None) or None,
        'secure': getattr(settings, 'JWT_COOKIE_SECURE', not settings.DEBUG),
        'httponly': True,
        'samesite': getattr(settings, 'JWT_COOKIE_SAMESITE', 'Lax'),
        'path': '/',
    }


def _ttl_seconds(timedelta_value):
    return int(timedelta_value.total_seconds())


def set_jwt_cookies(response, *, access, refresh=None):
    """Attach the access cookie (always) and refresh cookie (if provided)."""
    kwargs = _cookie_kwargs()
    response.set_cookie(
        ACCESS_TOKEN_COOKIE,
        str(access),
        max_age=_ttl_seconds(settings.SIMPLE_JWT['ACCESS_TOKEN_LIFETIME']),
        **kwargs,
    )
    if refresh is not None:
        response.set_cookie(
            REFRESH_TOKEN_COOKIE,
            str(refresh),
            max_age=_ttl_seconds(settings.SIMPLE_JWT['REFRESH_TOKEN_LIFETIME']),
            **kwargs,
        )
    return response


def clear_jwt_cookies(response):
    """Remove both cookies. Used by logout."""
    domain = getattr(settings, 'JWT_COOKIE_DOMAIN', None) or None
    response.delete_cookie(ACCESS_TOKEN_COOKIE, domain=domain, path='/')
    response.delete_cookie(REFRESH_TOKEN_COOKIE, domain=domain, path='/')
    return response
