"""
Admin Storage Management — Cloudinary → Cloudflare R2 migration utilities.

Endpoints
---------
GET  /api/admin/storage/stats/    — count Cloudinary vs R2 files per model
POST /api/admin/storage/migrate/  — migrate one batch and return progress

Design notes
------------
The migration is intentionally batched (default 20 per call) so the frontend
can call it in a loop and display a live progress bar without hitting the
30-second Railway request timeout.  Each POST is idempotent: rows whose key
is already present in R2 are skipped automatically.

Critical: the database stores RELATIVE R2 keys (e.g. `products/abc.jpg`),
not full Cloudinary URLs. Filtering on `field__contains='cloudinary'`
matches zero rows even when 800+ keys are missing from the bucket. The
migration must therefore physically check R2 for every row and rescue
the missing ones from the legacy Cloudinary cloud under the same key.
"""

import os
import time
import requests as http_requests
from django.conf import settings as dj_settings
from django.core.files.base import ContentFile
from django.db.models import Q
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework import status

from users.permissions import IsAdminRole
from users.models import VendorProfile, VendorSubscription, TargetedPremiumBrand
from products.models import ProductImage, Category


# ---------------------------------------------------------------------------
# Registry — every model/field pair that may contain an image.
# This is the SINGLE source of truth for both the storage diagnostic endpoint
# and the management commands (run_r2_migration, hard_sync_r2). Adding a new
# image field anywhere in the codebase only requires touching this list.
# Order matters for migration: largest tables first so partial runs are useful.
# ---------------------------------------------------------------------------
_REGISTRY = [
    {'model': ProductImage,         'fields': ['image']},
    {'model': VendorProfile,        'fields': ['profile_image', 'cover_image', 'tin_file']},
    {'model': Category,             'fields': ['image']},
    {'model': VendorSubscription,   'fields': ['payment_proof']},
    {'model': TargetedPremiumBrand, 'fields': ['logo', 'cover_image']},
]

# Per-model display labels surfaced in the diagnostic dashboard. The dashboard
# now mirrors the full registry so no image-bearing model is silently skipped
# — vendor profile/cover/TIN, subscription proofs, and premium-brand assets
# all get their own row.
_DASHBOARD_MODELS = [
    {'model': ProductImage,         'label': 'Product Image',         'fields': ['image']},
    {'model': VendorProfile,        'label': 'Vendor Profile',        'fields': ['profile_image', 'cover_image', 'tin_file']},
    {'model': Category,             'label': 'Category',              'fields': ['image']},
    {'model': VendorSubscription,   'label': 'Subscription Proof',    'fields': ['payment_proof']},
    {'model': TargetedPremiumBrand, 'label': 'Premium Brand',         'fields': ['logo', 'cover_image']},
]

# Cloudinary URLs are always served from this host. Matching against the full
# host (rather than just 'cloudinary.com') avoids false positives on any
# unrelated domain that happens to contain the substring.
_CLOUDINARY_MARKER = 'res.cloudinary.com'

# MIME type → file extension fallback when the filename has no extension
_MIME_EXT = {
    'jpeg': 'jpg', 'jpg': 'jpg', 'png': 'png', 'gif': 'gif',
    'webp': 'webp', 'pdf': 'pdf', 'octet-stream': 'bin',
}


def _cld_q(field):
    """Q filter: field value contains cloudinary.com."""
    return Q(**{f'{field}__contains': _CLOUDINARY_MARKER})


def _has_value_q(field):
    """Q filter: field is not null and not empty string."""
    return Q(**{f'{field}__isnull': False}) & ~Q(**{f'{field}': ''})


def _count_remaining(r2_keys=None):
    """
    Return the count of image rows whose underlying file is NOT physically
    present in the R2 bucket — including rows whose value is still a full
    Cloudinary URL. The DB-text check that used to live here was useless
    because the database stores relative keys, not URLs.

    Pass a precomputed `r2_keys` set to avoid re-listing the bucket. When
    omitted the bucket is listed once at call time.
    """
    if r2_keys is None:
        try:
            r2_keys = _list_r2_keys()
        except Exception:
            r2_keys = set()

    total = 0
    for spec in _REGISTRY:
        for field in spec['fields']:
            qs = (
                spec['model'].objects
                .filter(_has_value_q(field))
                .only('pk', field)
            )
            for instance in qs.iterator(chunk_size=500):
                raw = (str(getattr(instance, field) or '') or '').strip()
                if not raw:
                    continue
                if raw.startswith(('http://', 'https://')):
                    total += 1
                    continue
                if raw not in r2_keys:
                    total += 1
    return total


# ---------------------------------------------------------------------------
# Migration helpers shared between the batched HTTP endpoint and the
# management commands. Same logic, two callers — keeps behaviour consistent.
# ---------------------------------------------------------------------------

# Default Cloudinary cloud name for legacy image rescue. Override at runtime
# via the LEGACY_CLOUDINARY_CLOUD env var if your account name changes.
_LEGACY_CLOUDINARY_CLOUD = os.environ.get('LEGACY_CLOUDINARY_CLOUD', 'dzjid0ndq')

# Transient HTTP errors that justify a single retry on the rescue download.
_RETRYABLE_HTTP = {408, 425, 429, 500, 502, 503, 504}


def _legacy_cloudinary_url(key, cloud=_LEGACY_CLOUDINARY_CLOUD):
    """Reconstruct the legacy Cloudinary URL for a given relative R2 key."""
    return f'https://res.cloudinary.com/{cloud}/image/upload/v1/{key}'


def _download_with_retry(url, *, timeout=30, retries=1):
    """GET `url`, retrying once on 429 / network blips. Returns (bytes, content_type)."""
    last_exc = None
    for attempt in range(retries + 1):
        try:
            resp = http_requests.get(url, timeout=timeout)
        except (http_requests.ConnectionError, http_requests.Timeout) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(2)
                continue
            raise
        if resp.status_code in _RETRYABLE_HTTP and attempt < retries:
            ra = resp.headers.get('Retry-After')
            time.sleep(int(ra) if ra and ra.isdigit() else 2)
            continue
        resp.raise_for_status()
        return resp.content, resp.headers.get('content-type', 'application/octet-stream')
    if last_exc:
        raise last_exc
    raise RuntimeError(f'Exhausted retries for {url}')


def _r2_put(key, body, content_type):
    """Upload bytes to R2 at the EXACT key supplied. Returns nothing on success."""
    from django.core.files.storage import default_storage
    client = default_storage.connection.meta.client
    client.put_object(
        Bucket=dj_settings.AWS_STORAGE_BUCKET_NAME,
        Key=key,
        Body=body,
        ContentType=content_type,
        CacheControl='max-age=86400',
    )


def _safe_filename(url, content_type_header=''):
    """
    Derive a safe filename from a Cloudinary URL.

    Cloudinary URLs often look like:
      https://res.cloudinary.com/<cloud>/image/upload/v123/path/filename.jpg
    The last path segment (before '?') is used; extension is inferred from
    the Content-Type header when absent from the URL itself.
    """
    path = url.split('?')[0].rstrip('/')
    filename = os.path.basename(path) or 'file'
    if '.' not in filename:
        mime_sub = content_type_header.split('/')[-1].split(';')[0].strip().lower()
        ext = _MIME_EXT.get(mime_sub, mime_sub)
        if ext:
            filename = f'{filename}.{ext}'
    return filename


# ---------------------------------------------------------------------------
# Stats endpoint
# ---------------------------------------------------------------------------

def _list_r2_keys():
    """
    Return a set of every object key currently in the R2 bucket.

    The DB stores RELATIVE keys (e.g. `products/abc.jpg`), not full
    Cloudinary URLs, so a textual filter on the field can't tell a migrated
    row apart from one whose underlying file is missing. The honest answer
    is to ask R2 directly. One paginated `list_objects_v2` call is cheap
    even for buckets with tens of thousands of keys.
    """
    from django.core.files.storage import default_storage
    from django.conf import settings as dj_settings

    keys = set()
    client = default_storage.connection.meta.client
    bucket = dj_settings.AWS_STORAGE_BUCKET_NAME
    paginator = client.get_paginator('list_objects_v2')
    for page in paginator.paginate(Bucket=bucket):
        for obj in page.get('Contents', []) or []:
            keys.add(obj['Key'])
    return keys


class StorageStatsView(APIView):
    """
    GET /api/admin/storage/stats/

    Returns the ABSOLUTE-TRUTH breakdown of which image rows are physically
    present in the R2 bucket and which are not. The DB stores relative
    keys rather than full Cloudinary URLs, so we cannot tell a healthy R2
    row apart from an orphaned one by reading the field text alone — the
    only reliable check is to list the R2 bucket and compare keys.

    For each model we report:
      - total           total rows in the table
      - on_r2           rows whose tracked image field(s) point at a key
                        that ACTUALLY EXISTS in the R2 bucket
      - legacy          rows whose tracked image field is non-empty but the
                        key is missing from R2 (still on Cloudinary, lost,
                        or otherwise needing rescue)
      - percent_broken  legacy / total, rounded to a whole percent

    A row with multiple tracked fields is counted as `legacy` if ANY of its
    fields is missing from R2, so a vendor with one healthy and one
    orphaned image is reported as pending.

    Empty image fields don't count toward either bucket — they're neither
    on R2 nor pending migration.

    No side effects — safe to call at any time.
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        # 1. Snapshot the bucket once, then compare keys in memory.
        try:
            r2_keys = _list_r2_keys()
        except Exception as exc:
            return Response(
                {
                    'error': 'Failed to list R2 bucket',
                    'detail': str(exc),
                    'hint': 'Check that R2_* env vars are set and django-storages is configured.',
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        breakdown = []
        grand_total = 0
        grand_on_r2 = 0
        grand_legacy = 0

        for spec in _DASHBOARD_MODELS:
            model = spec['model']
            fields = spec['fields']

            total = model.objects.count()
            on_r2 = 0
            legacy = 0

            # Pull only the PK + tracked fields, and only rows that have at
            # least one populated image — empty rows are neither on R2 nor
            # pending and would skew the percentages.
            any_value_q = Q()
            for f in fields:
                any_value_q |= _has_value_q(f)
            qs = model.objects.filter(any_value_q).only('pk', *fields) if fields else model.objects.none()

            for instance in qs.iterator(chunk_size=500):
                row_has_value = False
                row_missing = False
                for field in fields:
                    raw = (str(getattr(instance, field) or '') or '').strip()
                    if not raw:
                        continue
                    row_has_value = True
                    # Anything that's still a full URL is definitionally not
                    # on R2 under that key — count it as legacy.
                    if raw.startswith(('http://', 'https://')):
                        row_missing = True
                        continue
                    if raw not in r2_keys:
                        row_missing = True
                if not row_has_value:
                    continue
                if row_missing:
                    legacy += 1
                else:
                    on_r2 += 1

            percent_broken = round((legacy / total) * 100) if total else 0

            breakdown.append({
                'model': spec['label'],
                'total': total,
                'on_r2': on_r2,
                'legacy': legacy,
                'percent_broken': percent_broken,
                'fields': fields,
            })
            grand_total += total
            grand_on_r2 += on_r2
            grand_legacy += legacy

        grand_percent = round((grand_legacy / grand_total) * 100) if grand_total else 0

        return Response({
            'breakdown': breakdown,
            'totals': {
                'total': grand_total,
                'on_r2': grand_on_r2,
                'legacy': grand_legacy,
                'percent_broken': grand_percent,
            },
            'r2_total_objects': len(r2_keys),
            # Legacy keys retained for any older clients still polling.
            'cloudinary_count': grand_legacy,
            'r2_count': grand_on_r2,
        })


# ---------------------------------------------------------------------------
# Migration endpoint
# ---------------------------------------------------------------------------

class StorageMigrateView(APIView):
    """
    POST /api/admin/storage/migrate/

    Migrates one batch of Cloudinary images to R2 and returns progress.
    Call repeatedly (e.g. every 2 seconds from the frontend) until
    `remaining` reaches 0.

    Request body (JSON, all optional)
    ----------------------------------
    batch_size  int   Files to process this call — default 20, capped at 50.
                      Lower values reduce timeout risk; raise only if images
                      are small (e.g. category thumbnails).

    Response
    --------
    {
        "migrated":   12,      // successfully uploaded to R2 this batch
        "failed":      1,      // download/save errors this batch
        "remaining":  37,      // Cloudinary files still pending (all models)
        "done":       false,   // true when remaining == 0
        "errors": [
            {
                "model": "ProductImage",
                "pk": 42,
                "field": "image",
                "url": "https://res.cloudinary.com/...",
                "error": "HTTPError: 404 Client Error"
            }
        ]
    }

    How to call from the frontend
    ------------------------------
    async function runMigration() {
        let remaining = Infinity;
        while (remaining > 0) {
            const res = await fetch('/api/admin/storage/migrate/', {
                method: 'POST',
                headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
                body: JSON.stringify({ batch_size: 20 }),
            });
            const data = await res.json();
            updateProgressUI(data);
            remaining = data.remaining;
            if (data.done) break;
            await new Promise(r => setTimeout(r, 500)); // brief pause between batches
        }
    }
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def post(self, request):
        try:
            batch_size = int(request.data.get('batch_size', 20))
        except (TypeError, ValueError):
            batch_size = 20
        batch_size = max(1, min(batch_size, 50))

        # Snapshot the bucket once per batch so every row is checked against
        # the same set of keys (and we only pay one list_objects call).
        try:
            r2_keys = _list_r2_keys()
        except Exception as exc:
            return Response(
                {
                    'error': 'Failed to list R2 bucket',
                    'detail': str(exc),
                    'hint': 'Check that R2_* env vars are set and django-storages is configured.',
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        migrated = 0
        skipped = 0       # already on R2 or empty — counted but not billed against budget
        failed = 0
        errors = []
        budget = batch_size

        for spec in _REGISTRY:
            if budget <= 0:
                break
            model = spec['model']

            for field in spec['fields']:
                if budget <= 0:
                    break

                qs = (
                    model.objects
                    .filter(_has_value_q(field))
                    .only('pk', field)
                )

                for instance in qs.iterator(chunk_size=200):
                    if budget <= 0:
                        break

                    raw = (str(getattr(instance, field) or '') or '').strip()
                    if not raw:
                        continue

                    # Two failure modes to repair:
                    #   1. value is a relative key — file should be in R2 at that
                    #      key; if it isn't, rescue from Cloudinary and put_object
                    #      back to the SAME key (no DB write needed).
                    #   2. value is a full Cloudinary URL — download it, then
                    #      stream into R2 via the field descriptor so the model's
                    #      upload_to gives it a fresh key, and update the DB.
                    is_url = raw.startswith(('http://', 'https://'))

                    if not is_url and raw in r2_keys:
                        # Already on R2 — nothing to do.
                        skipped += 1
                        continue

                    label = {
                        'model': model.__name__,
                        'pk': instance.pk,
                        'field': field,
                    }

                    try:
                        if is_url:
                            # Path A — full URL (legacy Cloudinary text in DB).
                            content, ctype = _download_with_retry(raw, timeout=30, retries=1)
                            filename = _safe_filename(raw, ctype)
                            descriptor = getattr(instance, field)
                            descriptor.save(filename, ContentFile(content), save=False)
                            new_path = str(getattr(instance, field) or '')
                            if not new_path or new_path.startswith(('http://', 'https://')):
                                raise RuntimeError(f'Storage backend returned unexpected path: {new_path!r}')
                            instance.save(update_fields=[field])
                            migrated += 1
                            r2_keys.add(new_path)
                        else:
                            # Path B — relative key, missing from R2. Rebuild the
                            # legacy Cloudinary URL from the key and rescue under
                            # the SAME key. The DB never needs to change.
                            cloud_url = _legacy_cloudinary_url(raw)
                            content, ctype = _download_with_retry(cloud_url, timeout=30, retries=1)
                            _r2_put(raw, content, ctype)
                            migrated += 1
                            r2_keys.add(raw)

                    except Exception as exc:
                        failed += 1
                        errors.append({
                            **label,
                            'value': raw,
                            'error': f'{type(exc).__name__}: {exc}',
                        })

                    budget -= 1

        remaining = _count_remaining(r2_keys)

        return Response({
            'migrated': migrated,
            'skipped': skipped,
            'failed': failed,
            'remaining': remaining,
            'done': remaining == 0,
            'errors': errors,
        })


# ---------------------------------------------------------------------------
# Audit endpoint — find DB rows whose image path doesn't actually exist on R2
# ---------------------------------------------------------------------------

class StorageAuditView(APIView):
    """
    GET /api/admin/storage/audit/

    Compares every image-bearing DB row against the actual R2 bucket and
    reports which paths are missing — useful after a partial migration where
    the DB was updated but the file upload never landed.

    Process
    -------
    1. List every object key in the R2 bucket (one paginated boto3 call).
    2. Walk the same _REGISTRY used by the migration job.
    3. For each row with a non-empty relative-path image field, check whether
       that key is in the R2 set. Skip rows whose value is still a full URL
       (legacy Cloudinary etc.) — those are a separate problem.

    Query params
    ------------
    show_all=true   Return every missing path. Default caps at 200 to keep
                    the response small enough for browser inspection.

    Response
    --------
    {
        "r2_total_objects": 405,
        "summary": [
            {"model": "ProductImage", "field": "image",
             "total": 1148, "on_r2": 405, "missing": 743, "skipped_url": 0}
        ],
        "missing_count": 743,
        "missing_sample": [
            {"model": "ProductImage", "pk": 42, "field": "image",
             "path": "products/foo.jpg"}
        ],
        "missing_truncated": true
    }
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        from django.core.files.storage import default_storage
        from django.conf import settings

        show_all = (request.query_params.get('show_all') or '').lower() == 'true'

        # 1. Build the set of R2 object keys.
        r2_keys = set()
        try:
            client = default_storage.connection.meta.client
            bucket = settings.AWS_STORAGE_BUCKET_NAME
            paginator = client.get_paginator('list_objects_v2')
            for page in paginator.paginate(Bucket=bucket):
                for obj in page.get('Contents', []):
                    r2_keys.add(obj['Key'])
        except Exception as exc:
            return Response(
                {
                    'error': 'Failed to list R2 bucket',
                    'detail': str(exc),
                    'hint': 'Check that R2_* env vars are set and django-storages is configured.',
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        # 2. Walk the registry.
        summary = []
        all_missing = []

        for spec in _REGISTRY:
            model = spec['model']
            for field in spec['fields']:
                qs = model.objects.filter(_has_value_q(field))
                total = 0
                on_r2 = 0
                missing_for_field = []
                skipped_url = 0

                for instance in qs.iterator():
                    val = str(getattr(instance, field) or '').strip()
                    if not val:
                        continue
                    total += 1
                    # Full-URL values (e.g. legacy Cloudinary) are not stored on R2
                    # under that key. Counted separately so the missing total
                    # only reflects relative-path rows.
                    if val.startswith(('http://', 'https://')):
                        skipped_url += 1
                        continue
                    if val in r2_keys:
                        on_r2 += 1
                    else:
                        missing_for_field.append({
                            'model': model.__name__,
                            'pk': instance.pk,
                            'field': field,
                            'path': val,
                        })

                summary.append({
                    'model': model.__name__,
                    'field': field,
                    'total': total,
                    'on_r2': on_r2,
                    'missing': len(missing_for_field),
                    'skipped_url': skipped_url,
                })
                all_missing.extend(missing_for_field)

        # 3. Cap missing sample unless show_all explicitly requested.
        cap = 200
        truncated = (not show_all) and len(all_missing) > cap
        sample = all_missing if show_all else all_missing[:cap]

        return Response({
            'r2_total_objects': len(r2_keys),
            'summary': summary,
            'missing_count': len(all_missing),
            'missing_sample': sample,
            'missing_truncated': truncated,
        })
