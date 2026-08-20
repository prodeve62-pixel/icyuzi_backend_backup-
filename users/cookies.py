"""
Helpers for setting and clearing the access/refresh JWT cookies.

The cookies share three properties everywhere:
- HttpOnly        → JavaScript can't read them, neutralising XSS token theft.
- SameSite=Lax    → blocks CSRF on top-level cross-site requests but still
                    allows the user to navigate to the site from links.
- Secure (in prod)→ only sent over HTTPS.

Domain is derived from the host the response is going out on, not fixed in
settings. When the API answers on a host under one of JWT_COOKIE_PARENT_DOMAINS
(api.icyuzi.rw), the cookie is widened to that parent ('.icyuzi.rw') so the
site at icyuzi.rw receives it too. On any other host — the Railway domain,
localhost — the domain is left unset and the browser scopes the cookie to that
host exactly.

That distinction matters: a fixed Domain='.icyuzi.rw' makes browsers reject
every Set-Cookie coming from up.railway.app, which is why this was previously
left unset everywhere. Deriving it per request keeps the Railway host working
while letting the real domain share one cookie across api. and www.

Without the widening, anything served from icyuzi.rw that needs the caller's
credentials — the admin broadcast route handler, for one — never receives the
cookie, because a cookie set by api.icyuzi.rw with no Domain is host-only.
"""
from django.conf import settings


ACCESS_TOKEN_COOKIE = 'access_token'
REFRESH_TOKEN_COOKIE = 'refresh_token'


def cookie_domain_for(request):
    """The Domain attribute to use for this response, or None for host-only.

    Returns a parent domain only when the request host already sits under it,
    so a Set-Cookie can never name a domain the browser would reject.
    """
    static = getattr(settings, 'JWT_COOKIE_DOMAIN', None) or None
    if static:
        return static
    if request is None:
        return None

    host = (request.get_host() or '').split(':')[0].strip().lower()
    if not host:
        return None

    for parent in getattr(settings, 'JWT_COOKIE_PARENT_DOMAINS', ()) or ():
        bare = parent.strip().lstrip('.').lower()
        if not bare:
            continue
        if host == bare or host.endswith('.' + bare):
            return '.' + bare
    return None


def _cookie_kwargs(request=None):
    """Return shared cookie attributes derived from settings and the request."""
    return {
        'domain': cookie_domain_for(request),
        'secure': getattr(settings, 'JWT_COOKIE_SECURE', not settings.DEBUG),
        'httponly': True,
        'samesite': getattr(settings, 'JWT_COOKIE_SAMESITE', 'Lax'),
        'path': '/',
    }


def _ttl_seconds(timedelta_value):
    return int(timedelta_value.total_seconds())


def set_jwt_cookies(response, *, access, refresh=None, request=None):
    """Attach the access cookie (always) and refresh cookie (if provided).

    Pass `request` so the cookie can be scoped to the parent domain when the
    API is answering on a subdomain of the site.
    """
    kwargs = _cookie_kwargs(request)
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


def clear_jwt_cookies(response, request=None):
    """Remove both cookies. Used by logout.

    Deletes at both scopes: a cookie set before the parent-domain widening is
    host-only, and a delete naming the wrong domain leaves it in place — which
    would look like logout silently failing.
    """
    domains = {None, cookie_domain_for(request)}
    for domain in domains:
        response.delete_cookie(ACCESS_TOKEN_COOKIE, domain=domain, path='/')
        response.delete_cookie(REFRESH_TOKEN_COOKIE, domain=domain, path='/')
    return response
