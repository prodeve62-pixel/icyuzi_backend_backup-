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
30-second Railway request timeout.  Each POST is idempotent: already-migrated
files are skipped automatically because they no longer contain 'cloudinary.com'.
"""

import os
import requests as http_requests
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


def _count_remaining():
    """Return total number of Cloudinary-hosted files still to migrate."""
    total = 0
    for spec in _REGISTRY:
        for field in spec['fields']:
            total += spec['model'].objects.filter(_cld_q(field)).count()
    return total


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

        migrated = 0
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

                # Fetch only what we have budget for; filter once at DB level.
                qs = list(model.objects.filter(_cld_q(field))[:budget])

                for instance in qs:
                    url = str(getattr(instance, field) or '')
                    if _CLOUDINARY_MARKER not in url:
                        # Already migrated between the query and this iteration
                        budget -= 1
                        continue

                    try:
                        resp = http_requests.get(url, timeout=30)
                        resp.raise_for_status()

                        filename = _safe_filename(
                            url, resp.headers.get('content-type', '')
                        )

                        # field.save() uses the model's upload_to + default
                        # storage backend (R2) to write the file, then updates
                        # the field's name attribute.  save=False lets us batch
                        # the DB write ourselves with update_fields for safety.
                        field_descriptor = getattr(instance, field)
                        field_descriptor.save(
                            filename,
                            ContentFile(resp.content),
                            save=False,
                        )
                        instance.save(update_fields=[field])
                        migrated += 1

                    except Exception as exc:
                        failed += 1
                        errors.append({
                            'model': model.__name__,
                            'pk': instance.pk,
                            'field': field,
                            'url': url,
                            'error': str(exc),
                        })

                    budget -= 1

        remaining = _count_remaining()

        return Response({
            'migrated': migrated,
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
