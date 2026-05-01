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
# Registry — every model/field pair that may contain a Cloudinary URL.
# Order matters for migration: largest tables first so partial runs are useful.
# ---------------------------------------------------------------------------
_REGISTRY = [
    {'model': ProductImage,         'fields': ['image']},
    {'model': VendorProfile,        'fields': ['profile_image', 'cover_image', 'tin_file']},
    {'model': Category,             'fields': ['image']},
    {'model': VendorSubscription,   'fields': ['payment_proof']},
    {'model': TargetedPremiumBrand, 'fields': ['logo', 'cover_image']},
]

_CLOUDINARY_MARKER = 'cloudinary.com'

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

class StorageStatsView(APIView):
    """
    GET /api/admin/storage/stats/

    Returns a breakdown of Cloudinary vs R2/local file counts for every
    image-bearing model.  No side effects — safe to call at any time.

    Response shape
    --------------
    {
        "cloudinary_count": 50,
        "r2_count": 120,
        "breakdown": [
            {
                "model": "ProductImage",
                "cloudinary": 45,
                "r2": 110,
                "fields": [
                    {"field": "image", "cloudinary": 45, "r2": 110}
                ]
            },
            ...
        ]
    }
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        total_cloudinary = 0
        total_r2 = 0
        breakdown = []

        for spec in _REGISTRY:
            model = spec['model']
            model_cloudinary = 0
            model_r2 = 0
            fields_detail = []

            for field in spec['fields']:
                has_value = _has_value_q(field)
                cld_count = model.objects.filter(has_value & _cld_q(field)).count()
                r2_count  = model.objects.filter(has_value & ~_cld_q(field)).count()

                fields_detail.append({
                    'field': field,
                    'cloudinary': cld_count,
                    'r2': r2_count,
                })
                model_cloudinary += cld_count
                model_r2 += r2_count

            breakdown.append({
                'model': model.__name__,
                'cloudinary': model_cloudinary,
                'r2': model_r2,
                'fields': fields_detail,
            })
            total_cloudinary += model_cloudinary
            total_r2 += model_r2

        return Response({
            'cloudinary_count': total_cloudinary,
            'r2_count': total_r2,
            'breakdown': breakdown,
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
