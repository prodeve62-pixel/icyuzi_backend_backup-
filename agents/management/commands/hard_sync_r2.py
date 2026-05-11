"""
Hard-sync the R2 bucket with the database.

Scenario this exists for
------------------------
Most image fields in the DB store a relative key like
`products/abc.jpg`, NOT a full Cloudinary URL — so a text filter on
`__icontains='cloudinary'` returns 0 rows, even though the underlying
object is missing from the R2 bucket. This command ignores the DB text
entirely and asks R2 directly: "is this key present?". When R2 says no,
the file is rebuilt by re-downloading from the legacy Cloudinary cloud
under the SAME relative key, then uploaded to R2 in place.

Because the upload uses the existing key, the database does not need
to be modified — `instance.image.url` will start working again as soon
as the object lands in R2.

Usage
-----
    python manage.py hard_sync_r2
    python manage.py hard_sync_r2 --dry-run
    python manage.py hard_sync_r2 --model ProductImage
    python manage.py hard_sync_r2 --limit 100
    python manage.py hard_sync_r2 --cloud dzjid0ndq
"""

import sys
import time

import boto3
import requests
from botocore.client import Config as BotoConfig
from botocore.exceptions import ClientError
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from agents.storage_views import _REGISTRY


# Default Cloudinary cloud name. Override at the command line with --cloud.
DEFAULT_CLOUDINARY_CLOUD = 'dzjid0ndq'

# Sync targets are sourced from the canonical _REGISTRY in storage_views so
# this command and the diagnostic dashboard cannot drift apart. Covers every
# image-bearing field — including all VendorProfile assets (profile_image,
# cover_image, tin_file) — plus Category, ProductImage, VendorSubscription
# payment proofs, and TargetedPremiumBrand logos/covers.
_MODEL_FIELDS = [(spec['model'], list(spec['fields'])) for spec in _REGISTRY]

# Errors that justify a single retry on the Cloudinary download.
_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class Counter:
    def __init__(self):
        self.checked = 0
        self.found_in_r2 = 0
        self.missing_in_r2 = 0
        self.rescued = 0
        self.failed = 0
        self.skipped_empty = 0
        self.skipped_absolute = 0
        self.errors = []  # (model, pk, field, key, reason)


def _build_r2_client():
    """
    Build a fresh boto3 S3 client pointed at the configured R2 bucket.
    Uses sigv4 because R2 (and S3 since 2020) require it for any new bucket.
    """
    if not getattr(settings, 'AWS_STORAGE_BUCKET_NAME', None):
        raise CommandError(
            'R2 is not configured: AWS_STORAGE_BUCKET_NAME is unset. '
            'Set the R2_* environment variables before running this command.'
        )
    return boto3.client(
        's3',
        endpoint_url=settings.AWS_S3_ENDPOINT_URL,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        config=BotoConfig(signature_version='s3v4', retries={'max_attempts': 3}),
        region_name='auto',
    )


def _is_404(exc):
    """Return True if a botocore ClientError represents a missing object."""
    if not isinstance(exc, ClientError):
        return False
    code = exc.response.get('Error', {}).get('Code', '')
    status = exc.response.get('ResponseMetadata', {}).get('HTTPStatusCode')
    return code in ('404', 'NoSuchKey', 'NotFound') or status == 404


def _download_from_cloudinary(url, *, timeout=30):
    """
    GET the legacy Cloudinary URL, returning (bytes, content_type).
    A single retry covers 429s and transient network blips; permanent
    errors (404, etc.) bubble up.
    """
    for attempt in (1, 2):
        try:
            resp = requests.get(url, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            if attempt == 2:
                raise
            time.sleep(2)
            continue

        if resp.status_code in _RETRYABLE_STATUS and attempt == 1:
            ra = resp.headers.get('Retry-After')
            time.sleep(int(ra) if ra and ra.isdigit() else 2)
            continue

        resp.raise_for_status()
        return resp.content, resp.headers.get('content-type', 'application/octet-stream')


def _upload_to_r2(client, *, bucket, key, body, content_type):
    """Put the in-memory bytes at the EXACT same key the DB already references."""
    client.put_object(
        Bucket=bucket,
        Key=key,
        Body=body,
        ContentType=content_type,
        CacheControl='max-age=86400',
    )


class Command(BaseCommand):
    help = (
        'Walk every image-bearing row (ProductImage, VendorProfile profile/'
        'cover/TIN, Category, VendorSubscription, TargetedPremiumBrand), '
        'head_object the file in R2, and re-upload from Cloudinary if missing.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Report only — never download or upload.')
        parser.add_argument('--limit', type=int, default=None,
                            help='Stop after checking this many records.')
        parser.add_argument('--model', type=str, default=None,
                            help='Restrict to a single model by class name '
                                 '(e.g. ProductImage, VendorProfile, Category, '
                                 'VendorSubscription, TargetedPremiumBrand).')
        parser.add_argument('--cloud', type=str, default=DEFAULT_CLOUDINARY_CLOUD,
                            help='Cloudinary cloud name to rebuild URLs from '
                                 f'(default: {DEFAULT_CLOUDINARY_CLOUD}).')
        parser.add_argument('--timeout', type=int, default=30,
                            help='HTTP timeout per Cloudinary download (default 30s).')
        parser.add_argument('--sleep', type=float, default=0.0,
                            help='Seconds to sleep between rows so the live '
                                 'Gunicorn workers stay responsive while the '
                                 'sync runs (e.g. 0.3). Default 0 (full speed).')

    def handle(self, *args, **opts):
        dry_run = opts['dry_run']
        limit = opts['limit']
        only_model = opts['model']
        cloud = opts['cloud']
        timeout = max(1, opts['timeout'])
        sleep_between = max(0.0, opts['sleep'])

        targets = _MODEL_FIELDS
        if only_model:
            targets = [(m, f) for (m, f) in _MODEL_FIELDS if m.__name__ == only_model]
            if not targets:
                raise CommandError(
                    f'Unknown model {only_model!r}. Choices: '
                    + ', '.join(m.__name__ for (m, _) in _MODEL_FIELDS)
                )

        client = _build_r2_client()
        bucket = settings.AWS_STORAGE_BUCKET_NAME
        cld_prefix = f'https://res.cloudinary.com/{cloud}/image/upload/v1/'

        self.stdout.write(self.style.HTTP_INFO(
            f'Hard-syncing R2 bucket {bucket!r} against the database. '
            f'{"DRY RUN — " if dry_run else ""}Cloudinary fallback: {cld_prefix}'
        ))

        c = Counter()

        for model, fields in targets:
            qs = model.objects.all()
            self.stdout.write('')
            self.stdout.write(self.style.MIGRATE_HEADING(
                f'>> {model.__name__} ({qs.count()} rows, fields: {", ".join(fields)})'
            ))

            for instance in qs.iterator(chunk_size=200):
                if limit is not None and c.checked >= limit:
                    break
                for field in fields:
                    if limit is not None and c.checked >= limit:
                        break

                    descriptor = getattr(instance, field, None)
                    if descriptor is None:
                        continue
                    key = (getattr(descriptor, 'name', '') or '').strip()
                    if not key:
                        c.skipped_empty += 1
                        continue
                    # Absolute URLs aren't R2 keys at all — skip cleanly so
                    # head_object doesn't 400 on a malformed key.
                    if key.startswith(('http://', 'https://')):
                        c.skipped_absolute += 1
                        continue

                    c.checked += 1
                    label = f'{model.__name__}#{instance.pk}.{field} → {key}'

                    # 1. Physical check.
                    try:
                        client.head_object(Bucket=bucket, Key=key)
                        c.found_in_r2 += 1
                        self.stdout.write(
                            f'  [{c.checked:>5}] Found in R2: Skipping... {label}'
                        )
                        continue
                    except ClientError as exc:
                        if not _is_404(exc):
                            c.failed += 1
                            c.errors.append(
                                (model.__name__, instance.pk, field, key,
                                 f'head_object error: {exc}')
                            )
                            self.stdout.write(self.style.ERROR(
                                f'  [{c.checked:>5}] R2 head_object failed: {label} — {exc}'
                            ))
                            continue

                    # 2. Missing — try to rescue from Cloudinary.
                    c.missing_in_r2 += 1
                    cloud_url = cld_prefix + key
                    self.stdout.write(self.style.WARNING(
                        f'  [{c.checked:>5}] Missing in R2: Downloading from Cloudinary... {label}'
                    ))

                    if dry_run:
                        continue

                    try:
                        body, ctype = _download_from_cloudinary(cloud_url, timeout=timeout)
                    except Exception as exc:
                        c.failed += 1
                        c.errors.append(
                            (model.__name__, instance.pk, field, key,
                             f'Cloudinary download failed: {exc}')
                        )
                        self.stdout.write(self.style.ERROR(
                            f'           ! Cloudinary download FAILED ({exc}) — {cloud_url}'
                        ))
                        continue

                    try:
                        _upload_to_r2(
                            client,
                            bucket=bucket,
                            key=key,
                            body=body,
                            content_type=ctype,
                        )
                    except Exception as exc:
                        c.failed += 1
                        c.errors.append(
                            (model.__name__, instance.pk, field, key,
                             f'R2 put_object failed: {exc}')
                        )
                        self.stdout.write(self.style.ERROR(
                            f'           ! R2 upload FAILED ({exc})'
                        ))
                        continue

                    c.rescued += 1
                    self.stdout.write(self.style.SUCCESS(
                        f'           + Rescued ({len(body):,} bytes, {ctype})'
                    ))

                    # Yield CPU/network back to the live Gunicorn workers
                    # between rescues so the production API stays responsive.
                    if sleep_between > 0:
                        time.sleep(sleep_between)

            if limit is not None and c.checked >= limit:
                break

        # ---------- summary ----------
        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING('=== Summary ==='))
        self.stdout.write(f'Records checked:     {c.checked}')
        self.stdout.write(self.style.SUCCESS(f'Found in R2:         {c.found_in_r2}'))
        self.stdout.write(self.style.WARNING(f'Missing in R2:       {c.missing_in_r2}'))
        if dry_run:
            self.stdout.write(self.style.WARNING(
                f'Rescued:             0 (dry run — no files uploaded)'
            ))
        else:
            self.stdout.write(self.style.SUCCESS(f'Rescued from CLD:    {c.rescued}'))
        if c.skipped_empty or c.skipped_absolute:
            self.stdout.write(
                f'Skipped empty/abs:   {c.skipped_empty + c.skipped_absolute} '
                f'(empty: {c.skipped_empty}, absolute URL: {c.skipped_absolute})'
            )
        if c.failed:
            self.stdout.write(self.style.ERROR(f'Failed:              {c.failed}'))
            self.stdout.write('First 20 failures:')
            for row in c.errors[:20]:
                m, pk, f, k, reason = row
                self.stdout.write(f'  - {m}#{pk}.{f}: {reason}')
                self.stdout.write(f'      key: {k}')
            if c.failed > 20:
                self.stdout.write(f'  ... and {c.failed - 20} more')

        # Non-zero exit on total failure so CI/cron picks it up.
        if c.failed and not c.rescued and not c.found_in_r2:
            sys.exit(1)
