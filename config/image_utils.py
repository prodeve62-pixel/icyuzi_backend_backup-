from django.conf import settings
from django.utils import timezone as _tz
from datetime import datetime as _dt

# All images created before this moment live on Cloudinary.
# Images created on or after this moment live on Cloudflare R2.
R2_CUTOFF = _tz.make_aware(_dt(2026, 4, 28, 0, 0, 0))

CLOUDINARY_BASE = 'https://res.cloudinary.com/dzjid0ndq/image/upload/v1/'


def _absolutize(url, request):
    """Promote a relative URL to absolute. Prefers ``request``; otherwise
    falls back to ``settings.BACKEND_BASE_URL`` so callers without an HTTP
    request (signals, management commands, internal serializer reuse) still
    return an absolute URL the frontend can load."""
    if not url or not url.startswith('/'):
        return url
    if request is not None:
        return request.build_absolute_uri(url)
    base = (getattr(settings, 'BACKEND_BASE_URL', '') or '').rstrip('/')
    if base:
        return base + url
    return url


def safe_image_url(image_field, request=None, created_at=None):
    """
    Returns the correct absolute URL for a Django ImageField.

    Strategy:
    1. If the value stored in the DB is already an absolute URL
       (e.g. old Cloudinary URLs like https://res.cloudinary.com/...)
       return it directly — do NOT route through the storage backend,
       which would prefix it with the R2 custom domain.
    2. If a ``created_at`` datetime is provided and it falls before the
       R2 cutoff (April 28 2026), the image was uploaded to Cloudinary.
       Construct a direct Cloudinary URL so old relative paths don't 404
       on R2.
    3. Otherwise call field.url, letting the configured storage backend
       (R2MediaStorage) generate the URL, then make it absolute via the
       request if one is available.
    """
    if not image_field:
        return None
    try:
        name = str(image_field.name or '')
        if not name:
            return None

        # Already an absolute URL (old rows that stored the full Cloudinary URL)
        if name.startswith(('http://', 'https://')):
            return name

        # Pre-R2 relative path → build Cloudinary URL directly
        if created_at is not None and created_at < R2_CUTOFF:
            return f'{CLOUDINARY_BASE}{name}'

        # Post-R2 image → let the storage backend (R2MediaStorage) handle it.
        # If R2 is configured, ``url`` is already absolute and _absolutize
        # returns it unchanged. If not (local dev / misconfigured prod), it
        # gets promoted to absolute via request or BACKEND_BASE_URL.
        return _absolutize(image_field.url, request)
    except Exception:
        return None
