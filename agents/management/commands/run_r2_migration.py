"""
Bulletproof Cloudinary → Cloudflare R2 migration.

Usage
-----
    python manage.py run_r2_migration                  # migrate everything
    python manage.py run_r2_migration --limit 50       # cap rows processed
    python manage.py run_r2_migration --dry-run        # report only, no writes
    python manage.py run_r2_migration --model ProductImage
    python manage.py run_r2_migration --retries 5 --timeout 45

How it works
------------
The DB stores RELATIVE R2 keys (e.g. `products/abc.jpg`), not full
Cloudinary URLs, so a textual filter on `field__contains='cloudinary'`
misses rows whose underlying object is missing from R2. This command
therefore physically checks the bucket for every image-bearing row:

1.  Lists every key in the configured R2 bucket once via list_objects_v2.
2.  Walks every (model, field) pair in `_REGISTRY` from agents.storage_views.
3.  For each non-empty image field:
      - if the value is a key already in R2 → skip
      - if the value is still a full Cloudinary URL → download with
        retries, stream into R2 via the field descriptor (so a fresh
        upload_to key is generated), and update the DB only after the
        upload is confirmed.
      - if the value is a relative key NOT present in R2 → rebuild the
        legacy Cloudinary URL
        (https://res.cloudinary.com/<cloud>/image/upload/v1/<key>),
        download it, and put it back at the SAME key. The DB is not
        touched, since the key is already correct.

The command is idempotent — successive runs only process rows whose
files are still missing from R2 — so it's safe to re-run after a
partial run, network blip, or crash.
"""

import os
import sys
import time
from contextlib import contextmanager

import requests
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from agents.storage_views import (
    _REGISTRY,
    _safe_filename,
    _list_r2_keys,
    _legacy_cloudinary_url,
    _r2_put,
    _LEGACY_CLOUDINARY_CLOUD,
)


# Backoff schedule: (attempt index) -> seconds to sleep before retrying.
# Caps at attempt 5 with 16 seconds — total worst-case wait per file ~30s.
_BACKOFF = [2, 4, 8, 16]

# Errors that justify a retry. Anything else (404, 410, malformed URL …) is
# considered a permanent failure and the row is skipped.
_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class MigrationStats:
    """Counters shared across the run for the final summary."""

    def __init__(self):
        self.processed = 0
        self.migrated = 0
        self.skipped = 0   # already on R2
        self.failed = 0
        self.empty = 0
        self.errors = []   # list[(model, pk, field, value, reason)]


@contextmanager
def _progress(total, stream):
    """
    Minimal in-place progress bar. Avoids pulling in tqdm so the command
    runs on a bare Railway shell with nothing extra installed.
    """
    state = {'i': 0}

    def tick(label=''):
        state['i'] += 1
        if total <= 0:
            return
        pct = (state['i'] / total) * 100
        bar_width = 30
        filled = int(bar_width * state['i'] / total)
        bar = '#' * filled + '-' * (bar_width - filled)
        msg = f'\r[{bar}] {state["i"]}/{total} ({pct:5.1f}%) {label}'
        try:
            cols = os.get_terminal_size().columns
        except OSError:
            cols = 120
        stream.write(msg[: cols - 1].ljust(cols - 1))
        stream.flush()

    yield tick
    stream.write('\n')
    stream.flush()


def _download_with_retries(url, *, timeout, retries, log):
    """
    GET `url` with retries on transient failures. Returns (bytes, content_type).
    Raises the final exception if every retry is exhausted.
    """
    last_exc = None
    for attempt in range(retries + 1):
        try:
            resp = requests.get(url, timeout=timeout)
            if resp.status_code in _RETRYABLE_STATUS:
                ra = resp.headers.get('Retry-After')
                wait = (
                    int(ra)
                    if ra and ra.isdigit()
                    else _BACKOFF[min(attempt, len(_BACKOFF) - 1)]
                )
                log(
                    f'  ! HTTP {resp.status_code} (attempt {attempt + 1}/{retries + 1}), '
                    f'retrying in {wait}s'
                )
                time.sleep(wait)
                continue
            resp.raise_for_status()
            return resp.content, resp.headers.get('content-type', 'application/octet-stream')
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_exc = exc
            wait = _BACKOFF[min(attempt, len(_BACKOFF) - 1)]
            log(
                f'  ! {type(exc).__name__} (attempt {attempt + 1}/{retries + 1}), '
                f'retrying in {wait}s'
            )
            time.sleep(wait)
        except requests.HTTPError as exc:
            raise exc

    raise last_exc or RuntimeError(f'Exhausted retries downloading {url}')


def _migrate_url_row(instance, field, content, ctype, *, log):
    """
    For rows whose DB value is a full Cloudinary URL: stream the bytes
    through the field descriptor so the model's upload_to gives the
    object a fresh key, then commit the new path to the DB only after
    the storage write confirms.
    """
    descriptor = getattr(instance, field)
    descriptor.save(_safe_filename(str(getattr(instance, field) or ''), ctype),
                    ContentFile(content), save=False)
    new_path = str(getattr(instance, field) or '')
    if not new_path or new_path.startswith(('http://', 'https://')):
        raise RuntimeError(f'Storage backend returned unexpected path: {new_path!r}')
    with transaction.atomic():
        instance.save(update_fields=[field])
    return new_path


class Command(BaseCommand):
    help = (
        'Walk every image-bearing row, physically check whether the file '
        'exists in R2, and rescue missing files from the legacy Cloudinary '
        'cloud under the same key. Idempotent and safe to re-run.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--limit',
            type=int,
            default=None,
            help='Stop after processing this many rows total.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Report what would be migrated without downloading or writing.',
        )
        parser.add_argument(
            '--model',
            type=str,
            default=None,
            help='Restrict migration to a single model by class name (e.g. ProductImage).',
        )
        parser.add_argument(
            '--retries',
            type=int,
            default=4,
            help='Number of retry attempts per file on transient failures (default 4).',
        )
        parser.add_argument(
            '--timeout',
            type=int,
            default=30,
            help='Per-request HTTP timeout in seconds (default 30).',
        )
        parser.add_argument(
            '--cloud',
            type=str,
            default=_LEGACY_CLOUDINARY_CLOUD,
            help='Cloudinary cloud name to rebuild URLs from '
                 f'(default: {_LEGACY_CLOUDINARY_CLOUD}).',
        )
        parser.add_argument(
            '--sleep',
            type=float,
            default=0.0,
            help=(
                'Seconds to sleep between rows. Use a small value '
                '(e.g. 0.3) when running on a live production container '
                'so Gunicorn workers stay responsive while the migration '
                'runs. Default 0 (full speed).'
            ),
        )

    def handle(self, *args, **opts):
        limit = opts['limit']
        dry_run = opts['dry_run']
        only_model = opts['model']
        retries = max(0, opts['retries'])
        timeout = max(1, opts['timeout'])
        cloud = opts['cloud']
        sleep_between = max(0.0, opts['sleep'])

        registry = _REGISTRY
        if only_model:
            registry = [s for s in _REGISTRY if s['model'].__name__ == only_model]
            if not registry:
                raise CommandError(
                    f'Unknown model {only_model!r}. Choices: '
                    + ', '.join(s['model'].__name__ for s in _REGISTRY)
                )

        # 1. Snapshot the bucket once. Failure here means R2 isn't reachable
        #    and there's no point continuing.
        try:
            r2_keys = _list_r2_keys()
        except Exception as exc:
            raise CommandError(
                f'Could not list R2 bucket: {exc}\n'
                'Check that R2_* environment variables are set and the bucket '
                'is reachable from this environment.'
            )

        self.stdout.write(self.style.HTTP_INFO(
            f'R2 bucket inventory: {len(r2_keys):,} object(s).'
        ))

        # 2. Tally the work — count rows whose key is missing from R2 OR
        #    whose value is still a full URL.
        plan = []  # list[(model, field, [instance, …])]
        total_missing = 0
        for spec in registry:
            model = spec['model']
            for field in spec['fields']:
                missing = []
                qs = (
                    model.objects
                    .only('pk', field)
                    .iterator(chunk_size=500)
                )
                # We need to filter at row level since membership testing
                # against r2_keys can't be expressed as a Q.
                base_qs = model.objects.only('pk', field)
                for instance in base_qs.iterator(chunk_size=500):
                    raw = (str(getattr(instance, field) or '') or '').strip()
                    if not raw:
                        continue
                    if raw.startswith(('http://', 'https://')):
                        missing.append(instance)
                        continue
                    if raw not in r2_keys:
                        missing.append(instance)
                if missing:
                    plan.append((model, field, missing))
                    total_missing += len(missing)

        if total_missing == 0:
            self.stdout.write(self.style.SUCCESS(
                'Nothing to migrate — every tracked image is already on R2.'
            ))
            return

        if limit is not None:
            self.stdout.write(
                f'Found {total_missing} missing/legacy file(s); will stop after {limit}.'
            )
        else:
            self.stdout.write(
                f'Found {total_missing} missing/legacy file(s) — rescuing from Cloudinary cloud {cloud!r}.'
            )

        if dry_run:
            for model, field, missing in plan:
                self.stdout.write(f'  - {model.__name__}.{field}: {len(missing)} row(s)')
            self.stdout.write(self.style.WARNING('Dry run — no files downloaded or written.'))
            return

        stats = MigrationStats()
        budget = limit if limit is not None else total_missing
        log = lambda msg: self.stdout.write(msg)

        with _progress(min(total_missing, budget), self.stdout) as tick:
            for model, field, missing in plan:
                for instance in missing:
                    if stats.processed >= budget:
                        break

                    raw = (str(getattr(instance, field) or '') or '').strip()
                    if not raw:
                        stats.empty += 1
                        continue

                    stats.processed += 1
                    label = f'{model.__name__} #{instance.pk}.{field}'
                    is_url = raw.startswith(('http://', 'https://'))

                    # Re-check membership — another worker (or an earlier
                    # iteration of this loop) may have rescued the same key.
                    if not is_url and raw in r2_keys:
                        stats.skipped += 1
                        tick(f'skip {label}')
                        continue

                    download_url = raw if is_url else _legacy_cloudinary_url(raw, cloud)

                    try:
                        content, ctype = _download_with_retries(
                            download_url, timeout=timeout, retries=retries, log=log,
                        )
                        if is_url:
                            new_path = _migrate_url_row(instance, field, content, ctype, log=log)
                            r2_keys.add(new_path)
                            tick(f'ok   {label} → {new_path} (URL→R2)')
                        else:
                            _r2_put(raw, content, ctype)
                            r2_keys.add(raw)
                            tick(f'ok   {label} → {raw} (rescued)')
                        stats.migrated += 1

                    except Exception as exc:
                        stats.failed += 1
                        stats.errors.append(
                            (model.__name__, instance.pk, field, raw, str(exc))
                        )
                        tick(f'FAIL {label}: {exc}')

                    # Yield CPU/network back to the live Gunicorn workers
                    # between rows so the production API stays responsive.
                    if sleep_between > 0:
                        time.sleep(sleep_between)

                if stats.processed >= budget:
                    break

        # ---------- summary ----------
        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(
            f'Migrated:  {stats.migrated}'
        ))
        if stats.skipped:
            self.stdout.write(f'Skipped:   {stats.skipped} (already on R2)')
        if stats.failed:
            self.stdout.write(self.style.ERROR(f'Failed:    {stats.failed}'))
            self.stdout.write('First 20 failures:')
            for row in stats.errors[:20]:
                m, pk, f, v, reason = row
                self.stdout.write(f'  - {m}#{pk}.{f}: {reason}')
                self.stdout.write(f'      value: {v}')
            if stats.failed > 20:
                self.stdout.write(f'  ... and {stats.failed - 20} more')

        # Non-zero exit on total failure so CI / deploy hooks pick it up.
        if stats.failed and not stats.migrated:
            sys.exit(1)
