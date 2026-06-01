from django.conf import settings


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

    - If the DB stored a full absolute URL (legacy rows that recorded the
      Cloudinary URL verbatim), return it unchanged — the storage backend
      can't rewrite those, and the migration job will eventually replace
      them with R2 keys.
    - Otherwise call ``field.url`` and let the configured storage backend
      (``R2MediaStorage`` in production) generate the URL, then promote it
      to absolute if needed.

    The ``created_at`` parameter is accepted for backwards compatibility
    with existing callers but is no longer used: now that the
    Cloudinary→R2 migration is complete, R2 is the sole source of truth
    for image bytes.
    """
    if not image_field:
        return None
    try:
        name = str(image_field.name or '')
        if not name:
            return None
        if name.startswith(('http://', 'https://')):
            return name
        return _absolutize(image_field.url, request)
    except Exception:
        return None
