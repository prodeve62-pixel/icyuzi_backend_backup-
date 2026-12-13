"""
Run one background database restore.

Started by ``POST /api/admin/backup/import/`` with ``background=true`` — not
meant to be run by hand. To restore from the console, use ``restore_from_csv``.
"""

from django.core.management.base import BaseCommand, CommandError

from agents import backup_jobs


class Command(BaseCommand):
    help = 'Run a queued background restore job (started by the admin dashboard).'

    def add_arguments(self, parser):
        parser.add_argument('job_id')

    def handle(self, *args, **options):
        job_id = options['job_id']
        if not backup_jobs.valid_job_id(job_id):
            raise CommandError(f'Invalid job id: {job_id!r}')
        try:
            status = backup_jobs.run_job(job_id)
        except ValueError as exc:
            raise CommandError(str(exc))
        self.stdout.write(f'restore job {job_id}: {status["state"]}')
        if status['state'] != 'done':
            raise CommandError(status.get('error') or 'restore failed')
