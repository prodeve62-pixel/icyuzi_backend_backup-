"""
Database CSV backup — the serialisation core.

One CSV file per database table, so a full backup is a folder (or a zip) of
plain-text files that can be opened in a spreadsheet, stored anywhere, and
imported back into an empty database when the server or the hosting provider
changes.

Both the admin API (``agents/backup_views.py``) and the management commands
(``backup_to_csv`` / ``restore_from_csv``) call into this module, so export and
import can never drift apart in format.

Format contract
---------------
* Header row = the table's real column names. Foreign keys appear as their
  column name (``vendor_id``), not as a nested object.
* ``\\N`` means SQL NULL. An empty cell means the empty string. Without this
  distinction a nullable text column could not survive a round trip.
* Datetimes are ISO-8601, decimals are plain strings, JSON columns are
  json-encoded, booleans are ``true`` / ``false``.
* Secret columns (passwords, TOTP seeds, API keys, signatures) export as
  ``***REDACTED***`` unless the caller explicitly asks for them. On import that
  marker is skipped rather than written, so restoring a redacted backup leaves
  the existing secret intact instead of overwriting it with the marker.

What a CSV backup does NOT carry
--------------------------------
* Uploaded files. Image and document columns hold the storage key
  (``products/abc.jpg``); the bytes live in R2 and are backed up by R2 itself.
  Restoring a CSV restores the reference, not the picture.
* Schema. Run ``migrate`` on the target database first — this restores rows
  into tables that already exist.
"""

import contextlib
import csv
import datetime
import decimal
import io
import json
import logging

from django.apps import apps
from django.db import models, transaction

import contextvars

logger = logging.getLogger('agents.backup')

# True while a restore is writing rows. Signal handlers that would create
# rows of their own for a "new" object (a default shop template, say) check
# it: during a restore that row is in the backup too, and creating it here
# would collide with it.
_RESTORING = contextvars.ContextVar('icyuzi_restoring', default=False)


def restore_in_progress():
    return _RESTORING.get()

# NULL vs empty string. Chosen to match the MySQL/PostgreSQL COPY convention
# so the files stay readable by other tooling.
NULL = r'\N'
REDACTED = '***REDACTED***'

# Django-managed plumbing. Sessions and blacklisted tokens are throwaway state,
# content types and permissions are rebuilt by `migrate`, and the admin log is
# not business data. Restoring any of them into a fresh database causes primary
# key collisions rather than helping.
EXCLUDED_APPS = {
    'contenttypes',
    'sessions',
    'admin',
    'auth',
    'token_blacklist',
}

# Columns never written to a shared file unless explicitly requested. Matched
# case-insensitively: exact name first, then the substring rules below.
SECRET_FIELD_NAMES = {
    'password',
    'totp_secret',
    'api_key',
    'signature_data',
    'national_id',
}
SECRET_FIELD_SUBSTRINGS = ('secret', 'api_key', 'password')


def is_secret_field(field):
    """True when a column holds a credential rather than business data."""
    name = field.name.lower()
    if name in SECRET_FIELD_NAMES:
        return True
    return any(part in name for part in SECRET_FIELD_SUBSTRINGS)


# ---------------------------------------------------------------------------
# Table discovery
# ---------------------------------------------------------------------------

def backup_models():
    """Every model eligible for backup, ordered so parents precede children.

    Ordering matters on import: a row cannot reference a foreign key target
    that has not been inserted yet, and MySQL enforces that at write time.
    """
    found = [
        m for m in apps.get_models()
        if m._meta.app_label not in EXCLUDED_APPS and m._meta.managed
    ]
    return topological_order(found)


def topological_order(model_list):
    """Sort models so that every FK target comes before the models using it.

    Cycles (two models pointing at each other) cannot be ordered, so anything
    still unresolved after a full pass is appended as-is — those rows may need
    a second import run, which is reported rather than silently swallowed.
    """
    remaining = list(model_list)
    in_scope = set(remaining)
    ordered, placed = [], set()

    while remaining:
        progressed = False
        for model in list(remaining):
            deps = {
                f.related_model for f in model._meta.concrete_fields
                if f.is_relation and f.related_model in in_scope
                and f.related_model is not model  # self-FKs resolve by pk order
            }
            if deps <= placed:
                ordered.append(model)
                placed.add(model)
                remaining.remove(model)
                progressed = True
        if not progressed:
            # Circular dependency — emit the rest in a stable order.
            ordered.extend(remaining)
            break

    return ordered


def model_label(model):
    return f'{model._meta.app_label}.{model._meta.object_name}'


def resolve_model(label):
    """Look up a model by ``app_label.ModelName``, or None when out of scope."""
    if not label or '.' not in label:
        return None
    app_label, _, model_name = label.partition('.')
    try:
        model = apps.get_model(app_label, model_name)
    except (LookupError, ValueError):
        return None
    if model._meta.app_label in EXCLUDED_APPS or not model._meta.managed:
        return None
    return model


def export_columns(model):
    """The concrete columns of a table, in a stable order, primary key first."""
    return list(model._meta.concrete_fields)


def csv_filename(model):
    return f'{model._meta.app_label}.{model._meta.object_name}.csv'


def table_summary(model):
    """Row count and column metadata for the admin table picker."""
    fields = export_columns(model)
    secrets = [f.name for f in fields if is_secret_field(f)]
    try:
        rows = model.objects.count()
    except Exception as exc:  # unmigrated table on a stale database
        logger.warning('backup: cannot count %s — %s', model_label(model), exc)
        rows = None
    return {
        'label': model_label(model),
        'app_label': model._meta.app_label,
        'model': model._meta.object_name,
        'verbose_name': str(model._meta.verbose_name_plural).title(),
        'rows': rows,
        'columns': len(fields),
        'secret_columns': secrets,
        'filename': csv_filename(model),
    }


# ---------------------------------------------------------------------------
# Value serialisation
# ---------------------------------------------------------------------------

def serialise(field, value, include_secrets):
    """One Python value → one CSV cell."""
    if value is None:
        return NULL
    if is_secret_field(field) and not include_secrets:
        return REDACTED
    if isinstance(field, models.JSONField):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (bytes, memoryview)):
        return bytes(value).hex()
    return str(value)


class _Skip:
    """Marker for a cell that must not be written (a redacted secret)."""


SKIP = _Skip()


def deserialise(field, raw):
    """One CSV cell → one Python value, or SKIP to leave the column untouched."""
    if raw is None:
        return None
    if raw == NULL:
        return None
    if raw == REDACTED:
        return SKIP
    if isinstance(field, models.JSONField):
        if raw == '':
            return None
        return json.loads(raw)
    if isinstance(field, models.BooleanField):
        return raw.strip().lower() in ('true', '1', 'yes', 't')
    if isinstance(field, models.BinaryField):
        return bytes.fromhex(raw) if raw else b''
    return field.to_python(raw)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

class _LineBuffer:
    """csv.writer sink that returns each row instead of accumulating a file."""

    def write(self, value):
        return value


def iter_csv_rows(model, include_secrets=False, chunk_size=2000):
    """Yield the CSV text of a table one line at a time.

    Streamed rather than built in memory so a large table cannot exhaust the
    web worker or trip the platform's request timeout.
    """
    fields = export_columns(model)
    columns = [f.attname for f in fields]
    writer = csv.writer(_LineBuffer())

    yield writer.writerow(columns)

    queryset = model.objects.order_by('pk').values_list(*columns)
    for values in queryset.iterator(chunk_size=chunk_size):
        yield writer.writerow([
            serialise(field, value, include_secrets)
            for field, value in zip(fields, values)
        ])


def export_to_string(model, include_secrets=False):
    """Whole-table CSV as one string. Used by the zip writer and the tests."""
    return ''.join(iter_csv_rows(model, include_secrets=include_secrets))


def manifest(models_exported, include_secrets):
    """Written into every zip so an import knows what it is looking at."""
    return {
        'format': 'icyuzi-csv-backup',
        'version': 1,
        'created_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'includes_secrets': bool(include_secrets),
        'null_marker': NULL,
        'redacted_marker': REDACTED,
        'tables': [
            {
                'label': model_label(m),
                'filename': csv_filename(m),
                'rows': m.objects.count(),
            }
            for m in models_exported
        ],
        'notes': [
            'Import order follows the table order in this manifest.',
            'Uploaded files are not included — image columns hold storage keys only.',
            'Run migrations on the target database before importing.',
        ],
    }


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

MODE_UPSERT = 'upsert'
MODE_SKIP_EXISTING = 'skip_existing'
MODES = (MODE_UPSERT, MODE_SKIP_EXISTING)


def import_csv(model, text, mode=MODE_UPSERT, dry_run=False, max_errors=50,
               progress=None, progress_every=100):
    """Load one CSV back into its table.

    ``upsert`` overwrites rows that already exist; ``skip_existing`` only fills
    in what is missing, which is the safe choice when merging a backup into a
    database that has moved on.

    Everything runs inside one transaction. A dry run rolls that transaction
    back at the end, so the caller gets the real per-row outcome — including
    foreign keys that would fail — without touching the data.

    ``progress``, when given, is called with the number of data rows reached
    every ``progress_every`` rows. The background restore uses it as a
    heartbeat: the transaction hides the rows themselves until commit.
    """
    fields_by_column = {f.attname: f for f in export_columns(model)}
    pk_attname = model._meta.pk.attname

    stats = {
        'table': model_label(model),
        'created': 0,
        'updated': 0,
        'skipped': 0,
        'failed': 0,
        'errors': [],
        'unknown_columns': [],
        'dry_run': bool(dry_run),
    }

    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        stats['errors'].append({'row': 0, 'error': 'File is empty — no header row.'})
        stats['failed'] = 1
        return stats

    header = [h.strip().lstrip('﻿') for h in header]
    unknown = [h for h in header if h not in fields_by_column]
    if unknown:
        stats['unknown_columns'] = unknown

    if pk_attname not in header:
        stats['errors'].append({
            'row': 0,
            'error': f'Missing the "{pk_attname}" column — rows cannot be matched without it.',
        })
        stats['failed'] = 1
        return stats

    # auto_now / auto_now_add columns are rewritten by Django on save, so the
    # original timestamps are restored with a follow-up UPDATE that bypasses
    # the field's pre_save hook.
    auto_time_columns = [
        f.attname for f in export_columns(model)
        if getattr(f, 'auto_now', False) or getattr(f, 'auto_now_add', False)
    ]

    # Verified foreign key targets, so a table with 5,000 rows pointing at the
    # same vendor costs one query, not 5,000. Only hits are cached — a miss is
    # re-checked because an earlier row in this same import may have created it.
    fk_columns = {
        f.attname: f for f in export_columns(model)
        if f.is_relation and f.related_model is not None
    }
    fk_cache = {column: set() for column in fk_columns}

    class _Rollback(Exception):
        pass

    try:
        with transaction.atomic():
            for line_no, row in enumerate(reader, start=2):
                if progress is not None and (line_no - 1) % progress_every == 0:
                    progress(line_no - 1)
                if not any(cell.strip() for cell in row):
                    continue
                try:
                    # A savepoint per row. Without it the first integrity error
                    # would poison the outer transaction and every later row
                    # would fail with TransactionManagementError instead of
                    # being written.
                    with transaction.atomic():
                        _apply_row(
                            model, header, row, fields_by_column, pk_attname,
                            auto_time_columns, mode, stats, fk_columns, fk_cache,
                        )
                except Exception as exc:
                    stats['failed'] += 1
                    if len(stats['errors']) < max_errors:
                        stats['errors'].append({
                            'row': line_no,
                            'error': f'{type(exc).__name__}: {exc}',
                        })

            if dry_run:
                raise _Rollback()
    except _Rollback:
        pass

    return stats


class _BatchRollback(Exception):
    pass


@contextlib.contextmanager
def batch_dry_run(dry_run):
    """One transaction around a multi-table dry run, rolled back at the end.

    Yields the ``dry_run`` flag to pass to each ``import_csv`` call. A dry run
    of a whole backup must not roll each table back as it finishes: the next
    table's foreign key checks would then look for parents that were just
    erased, and every child row of a restore into an empty database would be
    reported as failed. Inside this block each table really writes (as a
    savepoint), later tables see earlier ones, and the single rollback on exit
    leaves the database untouched. Results then say ``dry_run: True`` via
    ``mark_dry_run``.
    """
    if not dry_run:
        yield False
        return
    try:
        with transaction.atomic():
            yield False
            raise _BatchRollback()
    except _BatchRollback:
        pass


def mark_dry_run(results, dry_run):
    for result in results:
        result['dry_run'] = bool(dry_run)
    return results


def _check_foreign_keys(values, fk_columns, fk_cache):
    """Reject a row whose parent is missing, before the database sees it.

    SQLite defers foreign key enforcement to commit time and MySQL raises a
    bare IntegrityError, so neither backend on its own gives the caller a
    usable per-row message. Checking here makes the outcome — and the error
    text — identical everywhere.
    """
    for column, field in fk_columns.items():
        value = values.get(column)
        if value is None or value in fk_cache[column]:
            continue
        target = field.related_model
        if not target.objects.filter(pk=value).exists():
            raise ValueError(
                f'{column}={value} points at a {model_label(target)} row that '
                f'does not exist — restore that table first.'
            )
        fk_cache[column].add(value)


def _apply_row(model, header, row, fields_by_column, pk_attname,
               auto_time_columns, mode, stats, fk_columns, fk_cache):
    """Insert or update a single CSV line. Raises on anything unusable."""
    values = {}
    for column, cell in zip(header, row):
        field = fields_by_column.get(column)
        if field is None:
            continue
        parsed = deserialise(field, cell)
        if parsed is SKIP:      # redacted secret — never overwrite the real one
            continue
        values[column] = parsed

    pk = values.pop(pk_attname, None)
    if pk is None:
        raise ValueError(f'Blank {pk_attname} — the row cannot be identified.')

    exists = model.objects.filter(pk=pk).exists()

    if exists and mode == MODE_SKIP_EXISTING:
        stats['skipped'] += 1
        return

    _check_foreign_keys(values, fk_columns, fk_cache)

    if exists:
        # A plain UPDATE, so auto_now columns keep their backed-up values.
        model.objects.filter(pk=pk).update(**values)
        stats['updated'] += 1
        return

    instance = model(**{pk_attname: pk, **values})
    token = _RESTORING.set(True)
    try:
        instance.save(force_insert=True)
    finally:
        _RESTORING.reset(token)

    restore = {c: values[c] for c in auto_time_columns if c in values}
    if restore:
        model.objects.filter(pk=pk).update(**restore)
    stats['created'] += 1
