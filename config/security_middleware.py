"""
Two small guards for the API host (api.icyuzi.rw / the Railway host).

NoIndexMiddleware
    This service only serves the REST API and the Django admin — every public
    page lives on the frontend (icyuzi.rw). Nothing here belongs in a search
    engine, yet Google had indexed the admin login ("Log in | Icyuzi Admin").
    Every response now carries ``X-Robots-Tag: noindex, nofollow, noarchive``.

    Deliberately NOT done with a robots.txt ``Disallow: /``: a crawler that is
    told not to fetch a URL never sees its noindex either, so a page that is
    already indexed would stay in the results (as a bare URL) indefinitely.
    Letting it be crawled with noindex is what removes it.

AdminLoginThrottleMiddleware
    Django's admin login has no attempt limit of its own, and its URL is no
    longer a secret. After ADMIN_LOGIN_MAX_FAILURES failed attempts within
    ADMIN_LOGIN_WINDOW_SECONDS, further login POSTs get a 429 until the window
    passes. Failures are counted per client IP *and* per submitted username,
    so rotating a spoofed X-Forwarded-For header doesn't buy more guesses at
    one account. A successful login clears both counters.
"""
from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.urls import reverse

ROBOTS_VALUE = 'noindex, nofollow, noarchive'


class NoIndexMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response['X-Robots-Tag'] = ROBOTS_VALUE
        return response


def _client_ip(request):
    # Cloudflare sets CF-Connecting-IP to the real visitor; Railway's proxy
    # appends to X-Forwarded-For. Either can be forged by a client that
    # reaches the origin directly — hence the per-username counter as well.
    ip = request.META.get('HTTP_CF_CONNECTING_IP')
    if ip:
        return ip.strip()
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR') or 'unknown'


class AdminLoginThrottleMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.max_failures = getattr(settings, 'ADMIN_LOGIN_MAX_FAILURES', 5)
        self.window = getattr(settings, 'ADMIN_LOGIN_WINDOW_SECONDS', 15 * 60)
        self._login_path = None

    def login_path(self):
        if self._login_path is None:
            self._login_path = reverse('admin:login')
        return self._login_path

    def _keys(self, request):
        username = (request.POST.get('username') or '').strip().lower()
        keys = [f'admin-login-fail:ip:{_client_ip(request)}']
        if username:
            keys.append(f'admin-login-fail:user:{username}')
        return keys

    def __call__(self, request):
        if request.method != 'POST' or request.path != self.login_path():
            return self.get_response(request)

        keys = self._keys(request)
        if any((cache.get(k) or 0) >= self.max_failures for k in keys):
            minutes = max(1, self.window // 60)
            return HttpResponse(
                f'Too many failed sign-in attempts. Try again in {minutes} minutes.',
                status=429,
                content_type='text/plain; charset=utf-8',
            )

        response = self.get_response(request)

        # The admin login answers a wrong password by re-rendering the form
        # (200) and a right one with a redirect (302).
        if response.status_code == 200:
            for k in keys:
                try:
                    cache.incr(k)
                except ValueError:
                    cache.set(k, 1, self.window)
        elif response.status_code in (301, 302):
            cache.delete_many(keys)
        return response
