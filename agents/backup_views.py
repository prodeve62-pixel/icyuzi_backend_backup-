"""
Admin Database Backup — export every table to CSV, and load it back.

Endpoints
---------
GET  /api/admin/backup/tables/      — every backup-eligible table + row counts
GET  /api/admin/backup/export/      — one table as a streamed CSV download
GET  /api/admin/backup/export-all/  — all (or selected) tables as one zip
POST /api/admin/backup/import/      — restore a CSV or a zip produced above
                                      (background=true → 202 + job id)
GET  /api/admin/backup/import/<id>/ — progress of a background restore

Why this exists
---------------
The platform's data lives on a managed database that belongs to the hosting
provider. A CSV set is a portable, provider-independent copy: it can be stored
anywhere, opened without Django, and loaded into a fresh database when the
server or the host changes.

Access
------
Superusers only — an export is a copy of the entire database, so the bar is the
highest one the platform has, not merely the ADMIN role. Secret columns are
redacted unless explicitly requested, and every request is logged with the
caller's identity.

Timeouts
--------
Single-table exports stream row by row and are safe for any table size. A
whole-database zip is assembled in one request, which is fine at the platform's
current scale but is not the right tool for a very large database — the
``backup_to_csv`` management command writes the same files from the Railway
console with no request timeout at all.
"""

import datetime
import io
import json
import logging
import os
import tempfile
import zipfile

from django.http import FileResponse, StreamingHttpResponse
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from . import backup_core as core
from . import backup_jobs as jobs

logger = logging.getLogger('agents.backup')

# A restore payload is a text file, not a media library. Anything larger is a
# job for the management command.
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


class IsSuperuser(BasePermission):
    """Full-database access is superuser-only, above the ADMIN role."""

    message = 'Database backup is restricted to superusers.'

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_superuser)


def _truthy(value):
    return str(value if value is not None else '').strip().lower() in ('1', 'true', 'yes', 'on')


def _wants_secrets(request):
    return _truthy(request.query_params.get('include_secrets', ''))


def _expose_filename(response):
    """Let the browser read the download's real name.

    The dashboard fetches these endpoints with an Authorization header and
    saves the blob itself, and the site and the API sit on different origins.
    Without this header the browser hides Content-Disposition from the script,
    so every download would land as the client's generic fallback name instead
    of the server's dated one.
    """
    response['Access-Control-Expose-Headers'] = 'Content-Disposition, X-Backup-Table'
    return response


def _audit(request, action, **detail):
    logger.warning(
        'backup: %s by %s (id=%s) %s',
        action,
        getattr(request.user, 'email', None) or request.user,
        getattr(request.user, 'id', None),
        detail,
    )


class BackupTablesView(APIView):
    """GET — the table picker: what can be exported, and how big it is."""

    permission_classes = [IsSuperuser]

    def get(self, request):
        models = core.backup_models()
        tables = [core.table_summary(m) for m in models]
        total_rows = sum(t['rows'] or 0 for t in tables)
        return Response({
            'tables': tables,
            'table_count': len(tables),
            'total_rows': total_rows,
            'null_marker': core.NULL,
            'redacted_marker': core.REDACTED,
            'modes': list(core.MODES),
            'excluded_apps': sorted(core.EXCLUDED_APPS),
        })


class BackupExportView(APIView):
    """GET ?table=app.Model — stream one table as a CSV download."""

    permission_classes = [IsSuperuser]

    def get(self, request):
        label = request.query_params.get('table', '')
        model = core.resolve_model(label)
        if model is None:
            return Response(
                {'error': f'Unknown or excluded table: {label or "(none given)"}'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        include_secrets = _wants_secrets(request)
        _audit(request, 'export table', table=label, secrets=include_secrets)

        response = StreamingHttpResponse(
            core.iter_csv_rows(model, include_secrets=include_secrets),
            content_type='text/csv; charset=utf-8',
        )
        response['Content-Disposition'] = f'attachment; filename="{core.csv_filename(model)}"'
        response['X-Backup-Table'] = label
        _expose_filename(response)
        return response


class BackupExportAllView(APIView):
    """GET [?tables=a,b] — every table as one zip, plus a manifest."""

    permission_classes = [IsSuperuser]

    def get(self, request):
        requested = request.query_params.get('tables', '').strip()
        all_models = core.backup_models()

        if requested:
            wanted = {t.strip() for t in requested.split(',') if t.strip()}
            unknown = [t for t in wanted if core.resolve_model(t) is None]
            if unknown:
                return Response(
                    {'error': f'Unknown or excluded tables: {", ".join(sorted(unknown))}'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            # Keep dependency order rather than the order the caller listed.
            models = [m for m in all_models if core.model_label(m) in wanted]
        else:
            models = all_models

        include_secrets = _wants_secrets(request)
        _audit(request, 'export all', tables=len(models), secrets=include_secrets)

        # An unnamed temp file: the archive never has to fit in memory, and the
        # OS reclaims it as soon as Django closes the response.
        spool = tempfile.TemporaryFile(suffix='.zip')
        with zipfile.ZipFile(spool, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                'manifest.json',
                json.dumps(core.manifest(models, include_secrets), indent=2),
            )
            for model in models:
                archive.writestr(
                    core.csv_filename(model),
                    core.export_to_string(model, include_secrets=include_secrets),
                )
        spool.seek(0)

        stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M')
        response = FileResponse(
            spool,
            content_type='application/zip',
            as_attachment=True,
            filename=f'icyuzi-backup-{stamp}.zip',
        )
        _expose_filename(response)
        return response


class BackupImportView(APIView):
    """POST — restore a single-table CSV or a full backup zip."""

    permission_classes = [IsSuperuser]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        upload = request.FILES.get('file')
        if upload is None:
            return Response({'error': 'No file uploaded (field name: "file").'},
                            status=status.HTTP_400_BAD_REQUEST)

        if upload.size and upload.size > MAX_UPLOAD_BYTES:
            return Response(
                {'error': f'File is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB. '
                          f'Use the restore_from_csv management command instead.'},
                status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )

        mode = str(request.data.get('mode', core.MODE_UPSERT)).strip()
        if mode not in core.MODES:
            return Response({'error': f'Unknown mode "{mode}". Use one of: {", ".join(core.MODES)}.'},
                            status=status.HTTP_400_BAD_REQUEST)

        dry_run = _truthy(request.data.get('dry_run', 'true'))
        payload = upload.read()

        if _truthy(request.data.get('background')):
            return self._start_background(request, upload, payload, mode, dry_run)

        if zipfile.is_zipfile(io.BytesIO(payload)):
            results = self._import_zip(payload, mode, dry_run)
        else:
            single = self._import_single(request, payload, mode, dry_run)
            if isinstance(single, Response):
                return single
            results = [single]

        totals = {
            key: sum(r.get(key, 0) for r in results)
            for key in ('created', 'updated', 'skipped', 'failed')
        }
        _audit(request, 'import', mode=mode, dry_run=dry_run,
               tables=len(results), totals=totals)

        return Response({
            'dry_run': dry_run,
            'mode': mode,
            'totals': totals,
            'results': results,
        })

    # -- helpers ----------------------------------------------------------

    def _start_background(self, request, upload, payload, mode, dry_run):
        """Hand the restore to a detached process; the dashboard polls for it."""
        table = None
        if not zipfile.is_zipfile(io.BytesIO(payload)):
            table = str(request.data.get('table', '')).strip()
            if core.resolve_model(table) is None:
                return Response(
                    {'error': 'A single CSV needs a "table" field naming its model, '
                              'for example "products.Product". Upload a backup zip to '
                              'restore every table at once.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        running = jobs.active_job()
        if running:
            return Response(
                {'error': 'Another restore is still running. Wait for it to finish.',
                 'job_id': running, 'job': jobs.read_status(running)},
                status=status.HTTP_409_CONFLICT,
            )

        job_id = jobs.start_job(
            payload,
            filename=getattr(upload, 'name', '') or '',
            mode=mode,
            dry_run=dry_run,
            table=table,
            requested_by=getattr(request.user, 'email', None) or str(request.user),
        )
        _audit(request, 'import (background)', job_id=job_id, mode=mode,
               dry_run=dry_run, table=table)
        return Response({'job_id': job_id, 'job': jobs.read_status(job_id)},
                        status=status.HTTP_202_ACCEPTED)

    def _import_single(self, request, payload, mode, dry_run):
        label = str(request.data.get('table', '')).strip()
        model = core.resolve_model(label)
        if model is None:
            return Response(
                {'error': 'A single CSV needs a "table" field naming its model, '
                          'for example "products.Product". Upload a backup zip to '
                          'restore every table at once.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return core.import_csv(model, _decode(payload), mode=mode, dry_run=dry_run)

    def _import_zip(self, payload, mode, dry_run):
        """Restore every CSV in a zip, parents before children."""
        results = []
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = {
                os.path.basename(n): n for n in archive.namelist()
                if n.lower().endswith('.csv')
            }

            ordered = [
                m for m in core.backup_models()
                if core.csv_filename(m) in names
            ]
            handled = {core.csv_filename(m) for m in ordered}

            # One transaction for a whole dry run, so later tables are checked
            # against the parents this same run creates.
            with core.batch_dry_run(dry_run) as per_table_dry_run:
                for model in ordered:
                    text = _decode(archive.read(names[core.csv_filename(model)]))
                    results.append(core.import_csv(model, text, mode=mode,
                                                   dry_run=per_table_dry_run))
            core.mark_dry_run(results, dry_run)

            for leftover in sorted(set(names) - handled):
                results.append({
                    'table': leftover,
                    'created': 0, 'updated': 0, 'skipped': 0, 'failed': 0,
                    'errors': [{'row': 0, 'error': 'No matching model — file ignored.'}],
                    'unknown_columns': [],
                    'dry_run': dry_run,
                })

        return results


class BackupImportStatusView(APIView):
    """GET — progress of a background restore started by BackupImportView."""

    permission_classes = [IsSuperuser]

    def get(self, request, job_id):
        job = jobs.read_status(job_id)
        if job is None:
            return Response({'error': 'No such restore job.'},
                            status=status.HTTP_404_NOT_FOUND)
        return Response(job)


def _decode(raw):
    """Bytes → text, tolerating the BOM Excel writes when it saves a CSV."""
    if isinstance(raw, str):
        return raw
    return raw.decode('utf-8-sig', errors='replace')
