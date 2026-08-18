"""
Write every database table to a CSV file.

The console counterpart of ``GET /api/admin/backup/export-all/``. Same format,
same file names — but with no HTTP request in the way, so it stays usable when
the database grows past what a single web request can serve.

    python manage.py backup_to_csv --out backups/2026-08-18
    python manage.py backup_to_csv --out backups/nightly --zip
    python manage.py backup_to_csv --out restore-set --include-secrets

``--include-secrets`` writes password hashes, TOTP seeds and API keys in clear
text. Only use it for a backup you intend to restore from, and treat the output
as credential material.
"""

import json
import os
import zipfile

from django.core.management.base import BaseCommand, CommandError

from agents import backup_core as core


class Command(BaseCommand):
    help = 'Export every database table to CSV files (one file per table).'

    def add_arguments(self, parser):
        parser.add_argument('--out', required=True,
                            help='Directory to write into. Created if missing.')
        parser.add_argument('--tables', default='',
                            help='Comma-separated app.Model list. Default: every table.')
        parser.add_argument('--zip', action='store_true',
                            help='Write one .zip instead of loose CSV files.')
        parser.add_argument('--include-secrets', action='store_true',
                            help='Include password hashes, TOTP seeds and API keys.')

    def handle(self, *args, **options):
        out = options['out']
        include_secrets = options['include_secrets']
        models = core.backup_models()

        if options['tables']:
            wanted = {t.strip() for t in options['tables'].split(',') if t.strip()}
            unknown = [t for t in wanted if core.resolve_model(t) is None]
            if unknown:
                raise CommandError(f'Unknown or excluded tables: {", ".join(sorted(unknown))}')
            models = [m for m in models if core.model_label(m) in wanted]

        if include_secrets:
            self.stdout.write(self.style.WARNING(
                'Including secret columns — treat the output as credential material.'
            ))

        if options['zip']:
            self._write_zip(out, models, include_secrets)
        else:
            self._write_dir(out, models, include_secrets)

    def _write_dir(self, out, models, include_secrets):
        os.makedirs(out, exist_ok=True)
        total = 0
        for model in models:
            path = os.path.join(out, core.csv_filename(model))
            rows = model.objects.count()
            with open(path, 'w', encoding='utf-8', newline='') as handle:
                for line in core.iter_csv_rows(model, include_secrets=include_secrets):
                    handle.write(line)
            total += rows
            self.stdout.write(f'  {core.model_label(model):<45} {rows:>8,} rows')

        with open(os.path.join(out, 'manifest.json'), 'w', encoding='utf-8') as handle:
            json.dump(core.manifest(models, include_secrets), handle, indent=2)

        self.stdout.write(self.style.SUCCESS(
            f'\n{len(models)} tables, {total:,} rows → {out}'
        ))

    def _write_zip(self, out, models, include_secrets):
        if not out.lower().endswith('.zip'):
            out = f'{out}.zip'
        parent = os.path.dirname(out)
        if parent:
            os.makedirs(parent, exist_ok=True)

        total = 0
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('manifest.json',
                             json.dumps(core.manifest(models, include_secrets), indent=2))
            for model in models:
                rows = model.objects.count()
                archive.writestr(
                    core.csv_filename(model),
                    core.export_to_string(model, include_secrets=include_secrets),
                )
                total += rows
                self.stdout.write(f'  {core.model_label(model):<45} {rows:>8,} rows')

        size_mb = os.path.getsize(out) / (1024 * 1024)
        self.stdout.write(self.style.SUCCESS(
            f'\n{len(models)} tables, {total:,} rows → {out} ({size_mb:.1f} MB)'
        ))
