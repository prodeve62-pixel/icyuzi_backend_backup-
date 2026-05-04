"""
Audit shop image fields against the Cloudflare R2 bucket.

Usage:
    python manage.py audit_images                # 10 vendors, all image fields
    python manage.py audit_images --limit 5      # first 5
    python manage.py audit_images --fix          # repair stale paths in-place

What it prints per row:
    - Raw DB value (the path stored on the ImageField)
    - Classification: empty / absolute-cloudinary / absolute-other / relative
    - safe_image_url() output (what the API actually returns)
    - field.url (raw storage backend URL)
    - R2 head_object probe — exists / missing / not-r2-key
"""

from urllib.parse import urlparse

from django.conf import settings
from django.core.management.base import BaseCommand

from config.image_utils import safe_image_url
from users.models import VendorProfile


FIELDS = ('profile_image', 'cover_image')


def classify(raw):
    if not raw:
        return 'empty'
    if raw.startswith('http://') or raw.startswith('https://'):
        if 'res.cloudinary.com' in raw:
            return 'absolute-cloudinary'
        return 'absolute-other'
    return 'relative'


def get_r2_client():
    """Return (client, bucket_name) tuple, or (None, None) if R2 isn't configured."""
    bucket = getattr(settings, 'AWS_STORAGE_BUCKET_NAME', None)
    endpoint = getattr(settings, 'AWS_S3_ENDPOINT_URL', None)
    key_id = getattr(settings, 'AWS_ACCESS_KEY_ID', None)
    secret = getattr(settings, 'AWS_SECRET_ACCESS_KEY', None)
    if not all([bucket, endpoint, key_id, secret]):
        return None, None

    import boto3
    client = boto3.client(
        's3',
        endpoint_url=endpoint,
        aws_access_key_id=key_id,
        aws_secret_access_key=secret,
        region_name='auto',
    )
    return client, bucket


def probe_r2(client, bucket, key):
    """Returns (exists: bool, detail: str)."""
    if client is None:
        return False, 'r2-not-configured'
    if not key or key.startswith(('http://', 'https://')):
        return False, 'not-an-r2-key'

    from botocore.exceptions import ClientError
    try:
        client.head_object(Bucket=bucket, Key=key)
        return True, 'OK'
    except ClientError as exc:
        code = exc.response.get('Error', {}).get('Code', '?')
        return False, f'missing ({code})'
    except Exception as exc:
        return False, f'error: {exc}'


class Command(BaseCommand):
    help = 'Audit Vendor profile/cover images against the Cloudflare R2 bucket.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=10,
                            help='How many VendorProfile rows to inspect (default 10).')
        parser.add_argument('--fix', action='store_true',
                            help='Clear DB rows whose value points to an R2 key that does not exist.')

    def handle(self, *args, **opts):
        limit = opts['limit']
        do_fix = opts['fix']

        self.stdout.write(self.style.MIGRATE_HEADING(
            f'Auditing first {limit} VendorProfile rows '
            f'(fix={do_fix})'
        ))

        client, bucket = get_r2_client()
        if client is None:
            self.stdout.write(self.style.WARNING(
                'R2 is not configured in this environment — '
                'the script will print DB values but cannot probe the bucket.'
            ))
        else:
            self.stdout.write(f'R2 bucket: {bucket}')

        cleared = 0

        for vp in VendorProfile.objects.order_by('id')[:limit]:
            self.stdout.write(self.style.MIGRATE_LABEL(
                f'\n--- VendorProfile id={vp.id}  user_id={vp.user_id}  '
                f'shop_name={getattr(vp, "shop_name", "?")!r}  '
                f'created_at={vp.created_at.isoformat() if vp.created_at else "?"}'
            ))

            for field_name in FIELDS:
                field = getattr(vp, field_name)
                raw = str(field.name) if field else ''
                kind = classify(raw)
                self.stdout.write(f'  {field_name}:')
                self.stdout.write(f'    raw DB value : {raw!r}')
                self.stdout.write(f'    classified   : {kind}')

                if not raw:
                    continue

                # safe_image_url is what the API actually returns
                try:
                    api_url = safe_image_url(field, request=None,
                                             created_at=None)
                    self.stdout.write(f'    safe_image_url: {api_url}')
                except Exception as exc:
                    self.stdout.write(self.style.ERROR(
                        f'    safe_image_url ERROR: {exc}'
                    ))

                # field.url — raw storage backend output
                try:
                    storage_url = field.url
                    self.stdout.write(f'    field.url     : {storage_url}')
                except Exception as exc:
                    self.stdout.write(self.style.ERROR(
                        f'    field.url ERROR: {exc}'
                    ))

                # R2 probe (only sensible for relative paths — absolute URLs
                # weren't uploaded to R2 in the first place)
                if kind == 'relative':
                    exists, detail = probe_r2(client, bucket, raw)
                    style = self.style.SUCCESS if exists else self.style.ERROR
                    self.stdout.write(style(f'    R2 head_object: {detail}'))

                    if not exists and do_fix and client is not None:
                        # Stale relative path that no longer points to a real
                        # object. Clearing avoids the 404 in the frontend.
                        setattr(vp, field_name, None)
                        vp.save(update_fields=[field_name])
                        cleared += 1
                        self.stdout.write(self.style.WARNING(
                            f'    --fix: cleared {field_name} on '
                            f'VendorProfile id={vp.id}'
                        ))
                elif kind == 'absolute-cloudinary':
                    self.stdout.write('    R2 head_object: skipped '
                                      '(absolute Cloudinary URL — served direct, not via R2)')
                elif kind == 'absolute-other':
                    parsed = urlparse(raw)
                    self.stdout.write(f'    R2 head_object: skipped '
                                      f'(absolute URL host={parsed.netloc})')

        if do_fix:
            self.stdout.write(self.style.SUCCESS(
                f'\nDone. Cleared {cleared} stale image references.'
            ))
        else:
            self.stdout.write(self.style.SUCCESS('\nDone (read-only).'))
