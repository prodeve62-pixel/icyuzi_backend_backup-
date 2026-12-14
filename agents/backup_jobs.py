"""
Background database restore jobs.

``POST /api/admin/backup/import/`` with ``background=true`` hands the upload to
a separate ``manage.py run_restore_job`` process and returns at once; the
dashboard then polls ``GET /api/admin/backup/import/<job_id>/``. A large
restore used to run inside the HTTP request and the browser gave up after
three minutes.

Why a JSON file per job, not a database row
-------------------------------------------
``import_csv`` runs each table inside one transaction, and a dry run rolls it
back. Progress written to the database from inside the job would be invisible
to the polling request until commit, and erased entirely by a dry run. A file
in the temp directory is seen by every process on the container at once.

Why a detached process, not a thread
------------------------------------
Gunicorn kills a worker whose request runs past its timeout and recycles
workers after a number of requests. ``start_new_session=True`` puts the
restore in its own session, so neither takes the restore down with it.

The files live on the container's temp disk: a redeploy wipes them, and with
them any job still running. ``read_status`` reports such a job as ``stalled``
rather than ``running`` forever — Overwrite is safe to run again.
"""

import csv
import datetime
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
import zipfile

from django.conf import settings
from django.db import connection

from . import backup_core as core

JOB_DIR = os.path.join(tempfile.gettempdir(), 'icyuzi-restore-jobs')

JOB_ID_RE = re.compile(r'^[0-9a-f]{32}$')

ACTIVE_STATES = ('queued', 'running')

# No heartbeat for this long means the process is gone. import_csv beats every
# 100 rows, so even a slow table is far inside it.
STALL_SECONDS = 10 * 60

# Finished jobs are kept this long so a reloaded dashboard can still show them.
KEEP_SECONDS = 2 * 24 * 60 * 60

STALLED_ERROR = (
    'The restore stopped without finishing (the server restarted or the process '
    'was killed). Run it again — Overwrite is safe to repeat.'
)


# -- files ------------------------------------------------------------------

def valid_job_id(job_id):
    return isinstance(job_id, str) and bool(JOB_ID_RE.match(job_id))


def _path(job_id, ext):
    if not valid_job_id(job_id):
        raise ValueError(f'Invalid job id: {job_id!r}')
    return os.path.join(JOB_DIR, f'{job_id}.{ext}')


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _write_status(job_id, status):
    """Replace the status file atomically: a poll never reads half a file."""
    os.makedirs(JOB_DIR, exist_ok=True)
    status['updated_at'] = _now()
    status['updated_ts'] = time.time()
    fd, tmp = tempfile.mkstemp(dir=JOB_DIR, prefix=f'.{job_id}.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w') as fh:
            json.dump(status, fh)
        os.replace(tmp, _path(job_id, 'json'))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_raw(job_id):
    try:
        with open(_path(job_id, 'json')) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def cleanup_old_jobs():
    """Delete every job file older than KEEP_SECONDS."""
    try:
        names = os.listdir(JOB_DIR)
    except OSError:
        return
    cutoff = time.time() - KEEP_SECONDS
    for name in names:
        path = os.path.join(JOB_DIR, name)
        try:
            if os.path.getmtime(path) < cutoff:
                os.unlink(path)
        except OSError:
            pass


# -- liveness ---------------------------------------------------------------

def _pid_alive(pid):
    """False when the process is gone or a zombie.

    The Gunicorn worker that started the job never waits on it, so a finished
    or killed restore lingers as a zombie: still in /proc, state ``Z``.
    """
    if not pid:
        return True  # not started yet — only the heartbeat timeout applies
    if not os.path.isdir('/proc'):
        return True  # no way to tell on this platform
    try:
        with open(f'/proc/{int(pid)}/stat') as fh:
            stat = fh.read()
    except (OSError, ValueError):
        return False
    # "pid (comm) S ..." — comm may contain spaces or parentheses.
    after = stat.rsplit(')', 1)[-1].split()
    return not (after and after[0] in ('Z', 'X'))


# -- public API -------------------------------------------------------------

def read_status(job_id):
    """The job's status for the dashboard, or None if there is no such job."""
    if not valid_job_id(job_id):
        return None
    status = _read_raw(job_id)
    if status is None:
        return None

    state = status.get('state')
    if state in ACTIVE_STATES:
        silent = time.time() - float(status.get('updated_ts') or 0) > STALL_SECONDS
        dead = state == 'running' and not _pid_alive(status.get('pid'))
        if silent or dead:
            status['state'] = 'stalled'
            status['error'] = STALLED_ERROR

    status['job_id'] = job_id
    status.pop('updated_ts', None)
    return status


def active_job():
    """The id of a queued or running job, if any. Also prunes old jobs."""
    cleanup_old_jobs()
    try:
        names = sorted(os.listdir(JOB_DIR))
    except OSError:
        return None
    for name in names:
        job_id, ext = os.path.splitext(name)
        if ext != '.json' or not valid_job_id(job_id):
            continue
        status = read_status(job_id)
        if status and status['state'] in ACTIVE_STATES:
            return job_id
    return None


def start_job(payload, filename, mode, dry_run, table=None, requested_by=None):
    """Save the upload, record the job, and start restoring it. Returns the id."""
    cleanup_old_jobs()
    os.makedirs(JOB_DIR, exist_ok=True)
    job_id = uuid.uuid4().hex

    with open(_path(job_id, 'upload'), 'wb') as fh:
        fh.write(payload)

    _write_status(job_id, {
        'state': 'queued',
        'filename': filename,
        'mode': mode,
        'dry_run': bool(dry_run),
        'table': table,
        'requested_by': requested_by,
        'created_at': _now(),
        'started_at': None,
        'finished_at': None,
        'tables_total': 0,
        'tables_done': 0,
        'current_table': None,
        'current_rows': 0,
        'current_rows_total': 0,
        'results': [],
        'totals': None,
        'error': None,
        'pid': None,
    })

    if getattr(settings, 'BACKUP_JOBS_INLINE', False):
        # Tests: same process, same (in-memory) database connection.
        run_job(job_id, close_connection=False)
        return job_id

    try:
        with open(_path(job_id, 'log'), 'ab') as log:
            subprocess.Popen(
                [sys.executable, 'manage.py', 'run_restore_job', job_id],
                cwd=str(settings.BASE_DIR),
                env=os.environ.copy(),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except Exception as exc:
        status = _read_raw(job_id) or {}
        status.update(state='failed', finished_at=_now(),
                      error=f'Could not start the restore: {type(exc).__name__}: {exc}')
        _write_status(job_id, status)
        _remove(_path(job_id, 'upload'))
    return job_id


def _count_rows(text):
    return max(sum(1 for _ in csv.reader(io.StringIO(text))) - 1, 0)


def _decode(raw):
    return raw.decode('utf-8-sig', errors='replace')


def run_job(job_id, close_connection=True):
    """Restore the job's upload, keeping its status file current."""
    status = _read_raw(job_id)
    if status is None:
        raise ValueError(f'No such restore job: {job_id}')

    upload_path = _path(job_id, 'upload')
    mode = status.get('mode') or core.MODE_UPSERT
    dry_run = bool(status.get('dry_run'))

    status.update(state='running', pid=os.getpid(), started_at=_now(), error=None)
    _write_status(job_id, status)

    def restore(model, text, table_dry_run=None):
        status.update(current_table=core.model_label(model), current_rows=0,
                      current_rows_total=_count_rows(text))
        _write_status(job_id, status)

        def beat(rows):
            status['current_rows'] = rows
            _write_status(job_id, status)

        if table_dry_run is None:
            table_dry_run = dry_run
        result = core.import_csv(model, text, mode=mode, dry_run=table_dry_run,
                                 progress=beat)
        status['current_rows'] = status['current_rows_total']
        status['results'].append(result)
        status['tables_done'] += 1
        _write_status(job_id, status)

    try:
        if zipfile.is_zipfile(upload_path):
            with zipfile.ZipFile(upload_path) as archive:
                names = {
                    os.path.basename(n): n for n in archive.namelist()
                    if n.lower().endswith('.csv')
                }
                ordered = [m for m in core.backup_models() if core.csv_filename(m) in names]
                handled = {core.csv_filename(m) for m in ordered}
                leftovers = sorted(set(names) - handled)

                status['tables_total'] = len(ordered) + len(leftovers)
                _write_status(job_id, status)

                # A dry run keeps every table in one transaction so later
                # tables see the parents earlier ones created (see core).
                with core.batch_dry_run(dry_run) as per_table_dry_run:
                    for model in ordered:
                        restore(model, _decode(archive.read(names[core.csv_filename(model)])),
                                per_table_dry_run)
                core.mark_dry_run(status['results'], dry_run)

                for leftover in leftovers:
                    status['results'].append({
                        'table': leftover,
                        'created': 0, 'updated': 0, 'skipped': 0, 'failed': 0,
                        'errors': [{'row': 0, 'error': 'No matching model — file ignored.'}],
                        'unknown_columns': [],
                        'dry_run': dry_run,
                    })
                    status['tables_done'] += 1
        else:
            model = core.resolve_model(status.get('table') or '')
            if model is None:
                raise ValueError(f'Unknown or excluded table: {status.get("table")!r}')
            status['tables_total'] = 1
            with open(upload_path, 'rb') as fh:
                restore(model, _decode(fh.read()))

        status['totals'] = {
            key: sum(r.get(key, 0) for r in status['results'])
            for key in ('created', 'updated', 'skipped', 'failed')
        }
        status.update(state='done', current_table=None, finished_at=_now())
        _write_status(job_id, status)
    except Exception as exc:
        traceback.print_exc()
        status.update(state='failed', finished_at=_now(),
                      error=f'{type(exc).__name__}: {exc}')
        _write_status(job_id, status)
    finally:
        _remove(upload_path)
        if close_connection:
            connection.close()

    return status
