"""
Load a CSV backup back into the database.

The console counterpart of ``POST /api/admin/backup/import/``. Point it at a
directory or a zip produced by ``backup_to_csv`` (or by the admin dashboard):

    python manage.py restore_from_csv --in backups/2026-08-18 --dry-run
    python manage.py restore_from_csv --in backups/2026-08-18
    python manage.py restore_from_csv --in backup.zip --mode skip_existing

Run migrations on the target database first — this restores rows into tables
that already exist, it does not create them.

``--dry-run`` is the default posture for a reason: it does the entire import
inside a transaction, reports exactly what would happen including foreign keys
that would fail, then rolls everything back. Pass ``--commit`` to write.
"""

import os
import zipfile

from django.core.management.base import BaseCommand, CommandError

from agents import backup_core as core


class Command(BaseCommand):
    help = 'Restore database tables from a CSV backup directory or zip.'

    def add_arguments(self, parser):
        parser.add_argument('--in', dest='source', required=True,
                            help='Backup directory or .zip file to read.')
        parser.add_argument('--commit', action='store_true',
                            help='Actually write. Without it the run is a dry run.')
        parser.add_argument('--mode', default=core.MODE_UPSERT, choices=list(core.MODES),
                            help='upsert overwrites existing rows; skip_existing only adds missing ones.')
        parser.add_argument('--tables', default='',
                            help='Comma-separated app.Model list. Default: everything in the backup.')

    def handle(self, *args, **options):
        source = options['source']
        dry_run = not options['commit']
        mode = options['mode']

        wanted = {t.strip() for t in options['tables'].split(',') if t.strip()} or None

        if os.path.isdir(source):
            files = self._read_dir(source)
        elif zipfile.is_zipfile(source):
            files = self._read_zip(source)
        else:
            raise CommandError(f'{source} is neither a directory nor a zip file.')

        if not files:
            raise CommandError(f'No CSV files found in {source}.')

        # Parents before children, so foreign keys resolve on the way in.
        ordered = [m for m in core.backup_models() if core.csv_filename(m) in files]
        if wanted:
            ordered = [m for m in ordered if core.model_label(m) in wanted]

        if not ordered:
            raise CommandError('No CSV file in the backup matches a known table.')

        if dry_run:
            self.stdout.write(self.style.WARNING(
                'DRY RUN — nothing will be written. Re-run with --commit to apply.\n'
            ))

        totals = {'created': 0, 'updated': 0, 'skipped': 0, 'failed': 0}
        # A dry run holds every table in one transaction, rolled back at the
        # end, so children are checked against the parents this run creates.
        with core.batch_dry_run(dry_run) as per_table_dry_run:
            self._restore(ordered, files, mode, per_table_dry_run, totals)

        summary = (f'\n{len(ordered)} tables — created {totals["created"]:,}, '
                   f'updated {totals["updated"]:,}, skipped {totals["skipped"]:,}, '
                   f'failed {totals["failed"]:,}')
        style = self.style.ERROR if totals['failed'] else self.style.SUCCESS
        self.stdout.write(style(summary))

        if dry_run:
            self.stdout.write(self.style.WARNING('Dry run — no changes were written.'))

    def _restore(self, ordered, files, mode, dry_run, totals):
        for model in ordered:
            result = core.import_csv(
                model, files[core.csv_filename(model)], mode=mode, dry_run=dry_run,
            )
            for key in totals:
                totals[key] += result[key]

            line = (f'  {result["table"]:<45} '
                    f'+{result["created"]:<6} ~{result["updated"]:<6} '
                    f'skip {result["skipped"]:<6} fail {result["failed"]}')
            self.stdout.write(self.style.ERROR(line) if result['failed'] else line)

            for err in result['errors'][:5]:
                self.stdout.write(self.style.ERROR(f'      row {err["row"]}: {err["error"]}'))
            if result['unknown_columns']:
                self.stdout.write(self.style.WARNING(
                    f'      ignored columns: {", ".join(result["unknown_columns"])}'
                ))

    def _read_dir(self, source):
        return {
            name: open(os.path.join(source, name), encoding='utf-8-sig').read()
            for name in os.listdir(source)
            if name.lower().endswith('.csv')
        }

    def _read_zip(self, source):
        files = {}
        with zipfile.ZipFile(source) as archive:
            for name in archive.namelist():
                if name.lower().endswith('.csv'):
                    files[os.path.basename(name)] = archive.read(name).decode('utf-8-sig')
        return files
