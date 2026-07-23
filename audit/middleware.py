"""
Thread-local request context so model signals can attribute a database
change to the user who made it.

Django signals (post_save / post_delete) carry no request, so there is no
built-in way to know *who* triggered a change. This middleware stashes the
current request in a thread-local at the start of each request and clears it
at the end; ``audit.signals`` reads the acting user + client IP from it.

Actor resolution has two sources, in priority order:

1. An *explicit* user set via ``set_current_user()`` — called from
   ``users.auth.JWTCookieAuthentication`` once a JWT (cookie or Bearer) is
   validated. This is required because DRF resolves the JWT user lazily
   inside the view, so ``request.user`` from Django's AuthenticationMiddleware
   is still ``AnonymousUser`` at middleware time for API calls.
2. ``request.user`` from the stored request — covers session-authenticated
   writes made through the Django admin panel.
"""
import threading

_state = threading.local()


def _get_client_ip(request):
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    if xff:
        # First hop is the original client (Railway/Cloudflare append proxies).
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


class CurrentRequestMiddleware:
    """Store the active request in a thread-local for the audit signals."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        _state.request = request
        _state.explicit_user = None
        _state.ip = _get_client_ip(request)
        try:
            return self.get_response(request)
        finally:
            # Always clear so a pooled worker thread never leaks one request's
            # actor into the next request (or into a background thread).
            _state.request = None
            _state.explicit_user = None
            _state.ip = None


def set_current_user(user):
    """Record the authenticated user for the current request (called by auth)."""
    if getattr(_state, 'request', None) is not None:
        _state.explicit_user = user


def get_current_user():
    # 1) Explicit user from DRF/JWT authentication.
    user = getattr(_state, 'explicit_user', None)
    if user is not None and getattr(user, 'is_authenticated', False):
        return user
    # 2) Session user from a stored request (Django admin panel).
    request = getattr(_state, 'request', None)
    if request is not None:
        req_user = getattr(request, 'user', None)
        if req_user is not None and getattr(req_user, 'is_authenticated', False):
            return req_user
    return None


def get_current_ip():
    return getattr(_state, 'ip', None)
