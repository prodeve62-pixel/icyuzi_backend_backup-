def safe_image_url(image_field, request=None):
    """
    Returns the correct absolute URL for a Django ImageField.

    Strategy:
    1. If the value stored in the DB is already an absolute URL
       (e.g. old Cloudinary URLs like https://res.cloudinary.com/...)
       return it directly — do NOT route through the storage backend,
       which would prefix it with the R2 custom domain.
    2. Otherwise call field.url, letting the configured storage backend
       (R2MediaStorage) generate the URL, then make it absolute via the
       request if one is available.
    """
    if not image_field:
        return None
    try:
        name = str(image_field.name or '')
        if name.startswith(('http://', 'https://')):
            return name
        url = image_field.url
        if request is not None:
            return request.build_absolute_uri(url)
        return url
    except Exception:
        return None
