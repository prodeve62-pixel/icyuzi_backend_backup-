"""
Shop handles and the storefront URL built from them.

A shop lives at its own subdomain — `https://<handle>.icyuzi.rw` — so a handle
is now a DNS label, not just a path segment. That narrows what a handle may
be:

- lowercase a–z, 0–9 and hyphen only (no underscore, dot or uppercase)
- 3–63 characters
- no leading or trailing hyphen
- no hyphen in both the 3rd and 4th place (`xn--…` is how DNS spells an
  internationalised name; `ab--cd` would be read the same way)
- not one of RESERVED_HANDLES — those subdomains are ours

Handles saved before this rule existed are grandfathered: `shop_url()` falls
back to `<FRONTEND_URL>/store/<handle>` for them, so a legacy shop keeps a
working link. `python manage.py report_unsafe_handles` lists them.

The frontend keeps a copy of RESERVED_SUBDOMAINS and the same regex in
`src/lib/shopUrl.js`. Change one, change both.
"""
import re

from django.conf import settings
from django.core.exceptions import ValidationError


# Subdomains that are infrastructure or the main site, never a shop. `media`
# is the live R2 media domain; the rest are names we have or will want.
RESERVED_HANDLES = frozenset({
    'www', 'api', 'admin', 'app', 'static', 'cdn', 'mail', 'staging', 'dev',
    'media', 'assets', 'img', 'images', 'files',
    'smtp', 'imap', 'pop', 'webmail', 'mx', 'ns1', 'ns2', 'ftp',
    'blog', 'help', 'support', 'status', 'docs', 'test', 'beta', 'demo',
    'preview', 'dashboard', 'auth', 'login', 'account', 'shop', 'shops',
    'store', 'stores', 'icyuzi',
})

_DNS_LABEL = re.compile(r'^[a-z0-9](?:[a-z0-9-]{1,61}[a-z0-9])$')


def shop_root_domain():
    """`icyuzi.rw` in production; overridable for a staging zone."""
    return (getattr(settings, 'SHOP_ROOT_DOMAIN', '') or 'icyuzi.rw').strip().lower().strip('.')


def normalize_handle(value):
    """What a vendor typed → the form we store: trimmed, lowercased, no `@`."""
    return (value or '').strip().lstrip('@').strip().lower()


def handle_problem(handle):
    """Why `handle` can't be a shop subdomain, or None when it can."""
    if not handle:
        return 'Shop handle is required.'
    if len(handle) < 3 or len(handle) > 63:
        return 'Shop handle must be between 3 and 63 characters.'
    if not _DNS_LABEL.match(handle):
        return ('Shop handle may only contain lowercase letters, numbers and hyphens, '
                'and cannot start or end with a hyphen.')
    if handle[2:4] == '--':
        return 'Shop handle cannot have two hyphens in the 3rd and 4th place.'
    if handle in RESERVED_HANDLES:
        return f'"{handle}" is reserved. Please choose another handle.'
    return None


def is_dns_safe_handle(handle):
    return handle_problem(handle) is None


def validate_shop_handle(value):
    """Django-style validator: raises ValidationError, returns nothing."""
    problem = handle_problem(value)
    if problem:
        raise ValidationError(problem, code='invalid_handle')


def shop_url(handle):
    """The public URL of a shop, or None when it has no handle.

    A DNS-safe handle gets its subdomain. A grandfathered one (underscore,
    uppercase, too short…) can't be a hostname, so it keeps the path form on
    the main site, which the frontend still serves.
    """
    if not handle:
        return None
    clean = normalize_handle(handle)
    if is_dns_safe_handle(clean):
        return f'https://{clean}.{shop_root_domain()}'
    frontend = (getattr(settings, 'FRONTEND_URL', '') or 'https://www.icyuzi.rw').rstrip('/')
    return f'{frontend}/store/{handle}'


def shop_handle_from_origin(origin):
    """`https://sammy.icyuzi.rw` → `sammy`; anything else → None.

    Used to tell an order placed on a shop's own website apart from one
    placed on the marketplace, from the browser's Origin header.
    """
    raw = (origin or '').strip().lower()
    if '://' in raw:
        raw = raw.split('://', 1)[1]
    host = raw.split('/', 1)[0]
    root = shop_root_domain()
    if ':' not in root:
        host = host.split(':', 1)[0]
    if not host.endswith(f'.{root}'):
        return None
    label = host[: -(len(root) + 1)]
    if not label or '.' in label:
        return None
    return label if is_dns_safe_handle(label) else None
