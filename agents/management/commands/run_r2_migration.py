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
1.  Walks every (model, field) pair in `_REGISTRY` from agents.storage_views
    that still contains a `res.cloudinary.com` URL.
2.  Downloads the file into memory with `requests`, retrying on 429 / network
    errors with exponential backoff.
3.  Uploads the in-memory file to the configured default storage (Cloudflare
    R2 in production, via django-storages / boto3).
4.  Only after the upload returns a confirmed key does it persist the new
    path to the database (`instance.save(update_fields=[field])`).

The command is fully idempotent: rows whose value no longer contains the
Cloudinary marker are skipped, so it's safe to run again after a partial
run or a crash.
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
    _CLOUDINARY_MARKER,
    _cld_q,
    _safe_filename,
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
        self.skipped = 0
        self.failed = 0
        self.errors = []  # list[(model, pk, field, url, reason)]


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
        # Clamp to terminal width so long URLs don't wrap and corrupt the bar.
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
                # Honor Retry-After when the server provides one.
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
            return resp.content, resp.headers.get('content-type', '')
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_exc = exc
            wait = _BACKOFF[min(attempt, len(_BACKOFF) - 1)]
            log(
                f'  ! {type(exc).__name__} (attempt {attempt + 1}/{retries + 1}), '
                f'retrying in {wait}s'
            )
            time.sleep(wait)
        except requests.HTTPError as exc:
            # Non-retryable HTTP error — fail fast.
            raise exc

    raise last_exc or RuntimeError(f'Exhausted retries downloading {url}')


def _upload_and_persist(instance, field, content, filename):
    """
    Save `content` to default storage under the model field's `upload_to`,
    then commit the new path to the DB ONLY after the storage write
    confirms — so a failed upload never overwrites the legacy URL.
    """
    descriptor = getattr(instance, field)

    # Write to the storage backend first. `save=False` keeps Django from
    # immediately writing to the DB so we control the commit.
    descriptor.save(filename, ContentFile(content), save=False)

    # Sanity-check: the descriptor's name should now be a relative R2 path,
    # NOT a Cloudinary URL. If something went wrong, refuse to update.
    new_path = str(getattr(instance, field) or '')
    if not new_path or _CLOUDINARY_MARKER in new_path:
        raise RuntimeError(
            f'Storage backend returned an unexpected path: {new_path!r}'
        )

    with transaction.atomic():
        instance.save(update_fields=[field])

    return new_path


class Command(BaseCommand):
    help = 'Migrate every Cloudinary-hosted image referenced in the database to Cloudflare R2.'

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

    def handle(self, *args, **opts):
        limit = opts['limit']
        dry_run = opts['dry_run']
        only_model = opts['model']
        retries = max(0, opts['retries'])
        timeout = max(1, opts['timeout'])

        registry = _REGISTRY
        if only_model:
            registry = [s for s in _REGISTRY if s['model'].__name__ == only_model]
            if not registry:
                raise CommandError(
                    f'Unknown model {only_model!r}. Choices: '
                    + ', '.join(s['model'].__name__ for s in _REGISTRY)
                )

        # --- Tally the work up front so the progress bar has a real total. ---
        plan = []  # list[(model, field, queryset)]
        total = 0
        for spec in registry:
            model = spec['model']
            for field in spec['fields']:
                qs = model.objects.filter(_cld_q(field)).only('pk', field)
                count = qs.count()
                if count:
                    plan.append((model, field, qs))
                    total += count

        if total == 0:
            self.stdout.write(self.style.SUCCESS('Nothing to migrate — every image is already on R2.'))
            return

        if limit is not None:
            self.stdout.write(f'Found {total} legacy file(s); will stop after {limit}.')
        else:
            self.stdout.write(f'Found {total} legacy file(s) on Cloudinary.')

        if dry_run:
            for model, field, qs in plan:
                self.stdout.write(f'  - {model.__name__}.{field}: {qs.count()} row(s)')
            self.stdout.write(self.style.WARNING('Dry run — no files downloaded or written.'))
            return

        stats = MigrationStats()
        budget = limit if limit is not None else total
        log = lambda msg: self.stdout.write(msg)

        with _progress(min(total, budget), self.stdout) as tick:
            for model, field, qs in plan:
                # Iterate at the DB level so we don't hold 1000s of rows in RAM.
                for instance in qs.iterator(chunk_size=100):
                    if stats.processed >= budget:
                        break

                    stats.processed += 1
                    url = str(getattr(instance, field) or '')
                    label = f'{model.__name__} #{instance.pk}.{field}'

                    if _CLOUDINARY_MARKER not in url:
                        # Already migrated since the queryset was materialized.
                        stats.skipped += 1
                        tick(f'skip {label}')
                        continue

                    try:
                        content, ctype = _download_with_retries(
                            url, timeout=timeout, retries=retries, log=log,
                        )
                        filename = _safe_filename(url, ctype)
                        new_path = _upload_and_persist(instance, field, content, filename)
                        stats.migrated += 1
                        tick(f'ok   {label} -> {new_path}')
                    except Exception as exc:
                        stats.failed += 1
                        stats.errors.append(
                            (model.__name__, instance.pk, field, url, str(exc))
                        )
                        tick(f'FAIL {label}: {exc}')

                if stats.processed >= budget:
                    break

        # --- Final summary ---
        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(
            f'Migrated:  {stats.migrated}'
        ))
        if stats.skipped:
            self.stdout.write(f'Skipped:   {stats.skipped} (already migrated mid-run)')
        if stats.failed:
            self.stdout.write(self.style.ERROR(f'Failed:    {stats.failed}'))
            self.stdout.write('First 20 failures:')
            for row in stats.errors[:20]:
                m, pk, f, u, reason = row
                self.stdout.write(f'  - {m}#{pk}.{f}: {reason}')
                self.stdout.write(f'      url: {u}')
            if stats.failed > 20:
                self.stdout.write(f'  ... and {stats.failed - 20} more')

        # Non-zero exit on failure so CI / deploy hooks can catch it.
        if stats.failed and not stats.migrated:
            sys.exit(1)
